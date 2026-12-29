"""The root Kotlin DSL's finite ideaVersion bound, independent of verifier IDE selection."""
import re

from .repo_ops import SetupError, branch_of, sh_stdout

SCRIPT = "build.gradle.kts"
_SCOPE = ["intellijPlatform", "pluginConfiguration", "ideaVersion"]
_TOKEN = re.compile(
    r'//[^\r\n]*|/\*|\*/|"""[\s\S]*?"""|"(?:\\.|[^"\\\r\n])*"|'
    r"'(?:\\.|[^'\\\r\n])*'|\x60[^\x60\r\n]*\x60|\w+|\S"
)
_LITERAL = re.compile(r'untilBuild[ \t]*(?:=|(?P<setter>\.set\())[ \t]*"(?P<branch>[0-9]{3})\.\*"'
                      r'(?(setter)[ \t]*\))')
_COMMENT = re.compile(r"/\*|\*/")


def kotlin_tokens(text):
    pos = 0
    while token := _TOKEN.search(text, pos):
        value, pos = token[0], token.end()
        if value.startswith("//"):
            continue
        if value == "/*":
            depth = 1
            for delimiter in _COMMENT.finditer(text, pos):
                depth += 1 if delimiter[0] == "/*" else -1
                if not depth:
                    pos = delimiter.end()
                    break
            else:
                raise SetupError(f"Unclosed comment in {SCRIPT}")
            continue
        yield token


def _numeric_expression(text, tokens, index):
    """Scan the setter expression, including nested providers and call arguments."""
    while index + 1 < len(tokens) and tokens[index + 1][0] == ")":
        index += 1
    previous = tokens[index]
    depth = 0
    condition = after_condition = False
    for token in tokens[index + 1:]:
        value = token[0]
        if not depth:
            if value in (";", "}", ")", "]", ","):
                break
            if ("\n" in text[previous.end():token.start()] and not after_condition
                    and previous[0] not in ("=", ".", "+", ":", "else")
                    and value not in (".", "?", "+", "{", "(", "else")):
                break
            condition = previous[0] == "if" and value == "("
        after_condition = False
        if value in ("(", "{", "["):
            depth += 1
        elif value in (")", "}", "]"):
            depth -= 1
            after_condition = condition and not depth
        elif re.match(r'(?:"{1,3})?[0-9]', value):
            return True
        previous = token
    return False


def literal_bound(text: str) -> re.Match | None:
    """Recognize only a single direct assignment. A second setter can override the first."""
    if "untilBuild" not in text:
        return None
    scopes, setters = [], []
    previous = ""
    conditional = False
    tokens = list(kotlin_tokens(text))
    for index, token in enumerate(tokens):
        value = token[0]
        if value == "{":
            scopes.append(previous)
        elif scopes == _SCOPE and value in ("if", "else", "when"):
            conditional = True
        elif value == "}" and scopes:
            scopes.pop()
        elif value.strip("\x60") == "untilBuild":
            prefix = text[text.rfind("\n", 0, token.start()) + 1:token.start()]
            direct = scopes == _SCOPE and not conditional and (not prefix.strip() or previous in ("{", ";"))
            match = _LITERAL.match(text, token.start()) if direct else None
            if match:
                # A newline (even with comments) does not end a Kotlin call chain.
                next_token = next((t for t in tokens[index + 1:] if t.start() >= match.end()), None)
                if next_token and next_token[0] not in (";", "}") and (
                        "\n" not in text[match.end():next_token.start()] or not next_token[0].isidentifier()):
                    match = None
            setters.append(match)
            if not match and _numeric_expression(text, tokens, index):
                raise SetupError(f"Unsupported finite untilBuild in {SCRIPT}")
        previous = value
    if any(setters) and len(setters) > 1:
        raise SetupError(f"Ambiguous untilBuild in {SCRIPT}")
    return setters[0] if setters else None


def bump_script(text: str, target: int) -> tuple[str, list[str]]:
    bound = literal_bound(text)
    if not bound or int(bound["branch"]) >= target:
        return text, []
    return (text[:bound.start("branch")] + str(target) + text[bound.end("branch"):],
            [f"untilBuild {bound['branch']}.* -> {target}.*"])


def _script_at(repo, ref):
    entry = sh_stdout(["git", "ls-tree", ref, "--", SCRIPT], cwd=repo)
    if not entry:
        return ""
    if not entry.startswith("100"):
        raise SetupError(f"Expected a regular {SCRIPT}")
    return sh_stdout(["git", "cat-file", "blob", f"{ref}:{SCRIPT}"], cwd=repo)


def check_bound(repo, base, sha, build) -> int | None:
    """Check committed content even for drafts and tags. Return the base's literal branch."""
    before = literal_bound(_script_at(repo, base))
    actual = before if base == sha else literal_bound(_script_at(repo, sha))
    if not before:
        if actual:
            raise SetupError(f"Unexpected finite untilBuild in {SCRIPT}")
        return None
    original = int(before["branch"])
    expected = max(original, branch_of(build))
    if not actual or int(actual["branch"]) != expected:
        raise SetupError(f"Expected finite untilBuild {expected}.* in {SCRIPT}")
    return original
