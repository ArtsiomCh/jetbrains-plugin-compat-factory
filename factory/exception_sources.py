"""Production and test paths shared by private triage and the publish guard."""

import re
import subprocess

from .gradle_bound import _script_at, kotlin_tokens


def _source_sets(repo, base):
    script = _script_at(repo, base)
    tokens = [token[0] for token in kotlin_tokens(script)]
    scopes = []
    roots = {}
    resources = set()
    for index, token in enumerate(tokens):
        if token == "{":
            owner = tokens[index - 1] if index else ""
            if owner in {"sourceSets", "main", "test"} and index > 1 and tokens[index - 2] in {".", ")", "else"}:
                owner = ""
            scopes.append(owner)
        elif token == "}" and scopes:
            scopes.pop()
        elif (scopes == ["sourceSets", "main"] and token == "resources" and tokens[index - 1] != "."
              and tokens[index + 1:index + 6] == [".", "setSrcDirs", "(", "listOf", "("]):
            pos = index + 6
            while pos < len(tokens) and re.fullmatch(r'"[^"$\\]+"', tokens[pos]):
                root = tokens[pos][1:-1].removeprefix("./").rstrip("/")
                if tokens[pos + 1:pos + 2] not in ([","], [")"]):
                    break
                if root:
                    resources.add(root + "/")
                if tokens[pos + 1] != ",":
                    break
                pos += 2
        elif (len(scopes) == 2 and scopes[0] == "sourceSets" and scopes[1] in {"main", "test"}
              and token == "java"):
            direct = (tokens[index - 1] in {"{", ";"}
                      and tokens[index + 1:index + 6] == [".", "setSrcDirs", "(", "listOf", "("]
                      and tokens[index + 7:index + 9] == [")", ")"]
                      and tokens[index + 9:index + 10] in (["}"], [";"], ["resources"]))
            roots.setdefault(scopes[1], []).append(tokens[index + 6] if direct else None)
    setters = [i for i, t in enumerate(tokens) if t in {"setSrcDirs", "srcDirs", "srcDir"}
               and tokens[i - 2:i] != ["resources", "."]]
    return roots, len(setters), tuple(sorted(resources))


def resource_roots(repo, base):
    return _source_sets(repo, base)[2]


def test_root(repo, base):
    """Recognize the fixed Java source-set pair on the pinned base only."""
    roots, setters, _ = _source_sets(repo, base)
    if roots == {"main": ['"src"'], "test": ['"tests"']} and setters == 2:
        return "tests"
    # An unrecognized declaration does not make src/test safe inside a production package tree.
    if '"src"' in roots.get("main", []) or any(source_kind(p) == "flat" for p, _ in source_packages(repo, base)):
        return None
    return "src/test"


_IDENT = r"[A-Za-z_$][\w$]*"
FLAT_TEST = re.compile(rf"tests/((?:{_IDENT}/)*{_IDENT})\.java", re.ASCII)
STANDARD_TEST = re.compile(rf"src/test/(?:java|kotlin)/((?:{_IDENT}/)*{_IDENT})\.(?:java|kt)")


def source_kind(path, resources=()):
    if path.startswith(resources):
        return None
    directories = path.split("/")[:-1]
    match = re.fullmatch(r"((?:[^/]+/)*?)src/(main|test)/(?:java|kotlin)/.+\.(?:kt|java)", path)
    if match:
        excluded = {"buildSrc", "build-logic", "gradle", "build", "out", "testData", "tests", "test"}
        if excluded.intersection(match[1].split("/")) or re.search(r"(?:^|/)src/[^/]+/resources/", match[1]):
            return None
        return match[2]
    # Legacy projects put the qualified package directly below the root src directory.
    if (re.fullmatch(r"src/(?:[A-Za-z_]\w*/){2,}[\w$]+\.(?:kt|java)", path, re.ASCII)
            and directories[1] not in {"main", "test", "testFixtures", "integrationTest", "resources"}):
        return "flat"


def production_source(path, package, resources=()):
    kind = source_kind(path, resources)
    return kind == "main" or (kind == "flat" and path.rsplit("/", 1)[0] == "src/" + package.replace(".", "/"))


def source_packages(repo, commit="HEAD"):
    resources = resource_roots(repo, commit)
    # -z separates even newline-containing paths from the matching source line.
    grep = subprocess.run(["git", "grep", "-I", "-z", "-E", "^package[[:space:]]+", commit, "--",
                           "src/*.java", "src/*.kt", "*/src/main/*.java", "*/src/main/*.kt"],
                          cwd=repo, capture_output=True, timeout=120)
    if grep.returncode not in (0, 1):
        raise ValueError
    data = grep.stdout.decode(errors="replace")
    start = 0
    while start < len(data):
        end = data.index("\0", start)
        path = data[start:end].removeprefix(commit + ":")
        start = data.index("\n", end) + 1
        match = re.fullmatch(r"package\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+);?\s*", data[end + 1:start], re.ASCII)
        if match and production_source(path, match[1], resources):
            yield path, match[1]
