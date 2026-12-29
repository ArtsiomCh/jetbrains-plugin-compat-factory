"""Trusted jobs for private Marketplace triage. Never execute the plugin here."""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys

from . import marketplace
from .jetbrains import release_version


def output(key, value):
    data = json.dumps(value, separators=(",", ":"))
    if len(data) > 100_000:  # downstream step environment, including Linux's per-string limit
        raise ValueError("Exception inventory exceeds the job output limit")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
        print(f"{key}={data}", file=file)


def summary(text):
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as file:
            print(text, file=file)


def github(endpoint, *, method="GET", payload=None, pages=False):
    args = ["gh", "api", endpoint, "--method", method]
    if pages:
        args += ["--paginate", "--slurp"]
    if payload:
        args += ["--input", "-"]
    result = subprocess.run(args, input=json.dumps(payload) if payload else None, text=True,
                            capture_output=True, timeout=180, check=True)
    data = json.loads(result.stdout)
    return [row for page in data for row in page] if pages else data


_VERSION = r"[0-9][A-Za-z0-9._+-]{0,63}"


def _code(text):
    """Keep offsets and line numbers. Kotlin block comments can nest."""
    tokens = re.compile(r'''//[^\n]*|/\*|""".*?"""|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|["']''', re.S)
    result = []
    end = 0
    while token := tokens.search(text, end):
        result.append(text[end:token.start()])
        end = token.end()
        if token[0] == "/*":
            depth = 1
            for delimiter in re.compile(r"/\*|\*/").finditer(text, end):
                depth += 1 if delimiter[0] == "/*" else -1
                if not depth:
                    end = delimiter.end()
                    break
            else:
                return ""
        elif len(token[0]) == 1:
            return ""
        result.append(re.sub(r"[^\n]", " " if token[0].startswith("/") else "#", text[token.start():end]))
    return "".join(result) + text[end:]


def _root_version(text):
    lines = text.split("\n")
    stack = []
    version = None
    code = _code(text)
    # A newline can continue a qualified assignment or an else body without braces.
    if re.search(r"(?:\.|\belse)\s*\n\s*version\s*=", code):
        return None
    condition_parens = {match.end() - 1 for match in re.finditer(r"\b(?:if|while|for)\s*\(", code)}
    following_assignment = re.compile(r"\s*version\s*=(?!=)")
    outer_paren = None
    line_start = 0
    for number, line in enumerate(code.split("\n")):
        for token in re.finditer(r"[{}()\[\]]|\bversion\s*=(?!=)", line):
            if token[0] in "{([":
                if not stack and token[0] == "(":
                    outer_paren = line_start + token.start()
                stack.append(token[0])
            elif token[0] in "})]":
                if not stack or stack.pop() != {"}": "{", ")": "(", "]": "["}[token[0]]:
                    return None
                if not stack and token[0] == ")" and outer_paren in condition_parens:
                    if following_assignment.match(code, line_start + token.end()):
                        return None
            elif not stack:
                match = re.fullmatch(rf'version[ \t]*=[ \t]*"({_VERSION})"\s*', lines[number])
                if version or not match:
                    return None
                version = match[1]
        line_start += len(line) + 1
    return version if not stack else None


def _build_versions(repo, commits):
    requests = "".join(f"{sha}:build.gradle.kts\n" for sha in commits)
    blobs = io.BytesIO(subprocess.check_output(["git", "cat-file", "--batch"], cwd=repo,
                                               input=requests.encode(), timeout=120))
    versions = {}
    for sha in commits:
        header = blobs.readline().split()
        if header[-1] == b"missing":
            continue
        data = blobs.read(int(header[2]))
        if blobs.read(1) != b"\n":
            raise ValueError
        if header[1] == b"blob" and (version := _root_version(data.decode(errors="replace"))):
            versions[sha] = version
    return versions


def releases(repo, base="HEAD"):
    """Map versions to (commit, inferred). Even an unusable exact tag blocks inference."""
    refs = subprocess.check_output(["git", "for-each-ref", "--format=%(refname)", "refs/tags"],
                                   cwd=repo, timeout=30).decode(errors="replace").splitlines()
    tags = {ref: m[1] for ref in refs if (m := re.fullmatch(rf"refs/tags/v?({_VERSION})", ref))}
    resolved = {}
    if tags:
        requests = "".join(f"{ref}^{{commit}}\n" for ref in tags)
        rows = subprocess.check_output(["git", "cat-file", "--batch-check"], cwd=repo,
                                       input=requests.encode(), timeout=60).decode().splitlines()
        for version, row in zip(tags.values(), rows, strict=True):
            sha, kind, *_ = row.split()
            resolved.setdefault(version, set()).add(sha if kind == "commit" else None)
    result = {v: (next(iter(ids)), False) for v, ids in resolved.items() if len(ids) == 1 and None not in ids}
    # A shallow boundary can hide a competing release.
    if subprocess.check_output(["git", "rev-parse", "--is-shallow-repository"], cwd=repo, timeout=30).strip() != b"false":
        return result
    log = subprocess.check_output(["git", "log", "--first-parent", "--grep=^Release ", "-z",
                                   "--format=%H%x00%P%x00%s", base, "--"], cwd=repo, timeout=120)
    fields = iter(log.decode(errors="replace").split("\0")[:-1])
    candidates = []
    for sha, parents, subject in zip(fields, fields, fields, strict=True):
        match = re.match(rf"Release ({_VERSION}):", subject)
        if parents and match and match[1] not in resolved:
            candidates.append((match[1], sha, parents.split()[0]))
    if candidates:
        versions = _build_versions(repo, sorted({c for _, sha, parent in candidates for c in (sha, parent)}))
        inferred = {}
        for version, sha, parent in candidates:
            if versions.get(sha) == version and parent in versions and versions[parent] != version:
                inferred.setdefault(version, []).append(sha)
        result.update({v: (ids[0], True) for v, ids in inferred.items() if len(ids) == 1})
    return result


def inventory():
    repo = os.environ["PLUGIN_REPO"]
    # Read committed blobs, not a checkout's symlinks or build configuration.
    grep = subprocess.run(["git", "grep", "-h", "-E", "^package[[:space:]]+", "HEAD", "--",
                           ":(glob)**/src/main/**/*.kt", ":(glob)**/src/main/**/*.java"],
                          cwd="plugin", capture_output=True, timeout=120)
    if grep.returncode not in (0, 1):
        raise ValueError
    packages = set()
    for line in grep.stdout.decode(errors="replace").splitlines():
        match = re.fullmatch(r"package\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+);?\s*", line, re.ASCII)
        if match:
            packages.add(match[1])
    prs = github(f"repos/{repo}/pulls?state=all&per_page=100", pages=True)
    handled = [p["head"]["ref"].split("/")[1] for p in prs
               if re.fullmatch(r"exception/[a-f0-9]{64}", p["head"]["ref"])
               and (p["head"].get("repo") or {}).get("full_name", "").lower() == repo.lower()]
    output("versions", sorted(releases("plugin")))
    output("packages", sorted(packages))
    output("handled", sorted(set(handled)))


def clusters(rows):
    out = {}
    for row in rows:
        fp = row["fingerprint"]
        item = out.setdefault(fp, {"samples": []})
        sample = {k: row[k] for k in ("build", "version", "cause", "frames", "missing")}
        match = next((entry for entry in item["samples"] if entry["sample"] == sample), None)
        if match is None:
            match = {"sample": sample, "reports": []}
            item["samples"].append(match)
        match["reports"].append(row["report"])
    return out


def eligible(sample, versions):
    return (marketplace.valid_evidence(sample["cause"], sample["missing"], sample["frames"])
            and sample["version"] in versions and "." in sample["build"]
            and sample["build"].startswith("IU-"))


def select(groups, ledger, handled, versions, *, retry=False, complete=True):
    candidates = []
    if complete:
        for fp in ledger.keys() - groups.keys():
            del ledger[fp]
    for item in ledger.values():
        if item.get("status") == "selected":
            item["status"] = "attempted"
    for fp, group in groups.items():
        reports = {r for entry in group["samples"] for r in entry["reports"]}
        item = ledger.setdefault(fp, {})
        if complete and "attempted" in item:
            item["attempted"] = sorted(reports.intersection(item["attempted"]))
        item.update(count=len(reports))
        if fp in handled:
            item["status"] = "PR"
            continue
        samples = [s for s in group["samples"] if eligible(s["sample"], versions)]
        attempted = set(item.get("attempted", []))
        unseen = next((s for s in samples if not attempted.issuperset(s["reports"])), None)
        if not samples:
            item["status"] = "insufficient evidence"
        elif unseen or retry:
            candidates.append((item.get("turn", 0), fp, unseen or samples[0]))
            item["status"] = "waiting"
        else:
            item["status"] = "attempted"
    if candidates:
        _, fp, entry = min(candidates)
        seen = set(ledger[fp].get("attempted", [])) | set(entry["reports"])
        ledger[fp].update(attempted=sorted(seen), status="selected",
                          turn=1 + max(item.get("turn", 0) for item in ledger.values()))
        return dict(fingerprint=fp, **entry["sample"])


def track():
    repo, plugin = os.environ["GITHUB_REPOSITORY"], os.environ["PLUGIN_REPO"]
    endpoint = f"repos/{repo}/issues"
    title = f"Marketplace exception tracker for {plugin} ({os.environ['MARKETPLACE_ID']})"
    issues = [i for i in github(endpoint + "?state=all&creator=github-actions%5Bbot%5D&per_page=100", pages=True)
              if i["title"] == title and "pull_request" not in i]
    if len(issues) > 1:
        raise ValueError
    previous = issues[0]["body"] if issues else "{}"
    ledger = json.loads(previous)
    groups = json.loads(os.environ["GROUPS_JSON"])
    skipped = int(os.environ["SKIPPED"])
    selected = select(groups, ledger, set(json.loads(os.environ["HANDLED"])), set(json.loads(os.environ["VERSIONS"])),
                      retry=os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch", complete=skipped == 0)
    body = json.dumps(ledger, sort_keys=True, indent=2)
    if len(body) > 65000:
        raise ValueError
    if body != previous:
        if issues:
            github(f"{endpoint}/{issues[0]['number']}", method="PATCH", payload={"body": body})
        else:
            github(endpoint, method="POST", payload={"title": title, "body": body})
    summary(f"### {plugin} — {len(groups)} unresolved exception groups")
    if skipped:
        summary(f"Partial poll. {skipped} reports missing or malformed. Kept prior tracker history.")
    for fp, group in groups.items():
        sample = selected if selected and selected["fingerprint"] == fp else group["samples"][0]["sample"]
        detail = " · ".join(f"`{value}`" for value in
                            [sample["cause"], sample["missing"], *sample["frames"][:2]] if value)
        summary(f"- `{fp[:12]}` × {ledger[fp]['count']} — {ledger[fp]['status']} · "
                f"{detail} · plugin {sample['version']} · IDE {sample['build']}")
    if selected:
        output("exception", selected)


def _declaration_pattern(owner, method, kotlin_file):
    name = re.escape(owner.rsplit(".", 1)[-1].rsplit("$", 1)[-1])
    if method == "<init>":
        pattern = (rf"\bclass\s+{name}\b|\bconstructor\s*\(" if kotlin_file else
                   rf"(?:^|[;{{}}])\s*(?:(?:public|private|protected)\s+)?{name}\s*\(")
    elif method == "<clinit>":
        pattern = r"\bstatic\s*\{|\bcompanion\s+object\b"
    else:
        if method in ("invoke", "invokeSuspend") and (match := re.search(r"\$(\w+?)\$\d+$", owner)):
            method = match[1]
        method = re.sub(r"^(?:access|lambda)\$|(?:\$(?:default|lambda\$\d+|\d+))+$", "", method)
        ident = rf"(?<![\w$]){re.escape(method)}(?![\w$])\s*\("
        kotlin = rf"\bfun\s+(?:<[^>]+>\s*)?(?:[\w.<>?]+\.)?{ident}"
        java = (rf"(?:^|[;{{}}])\s*(?!(?:return|throw|new|yield|else|do|assert|case)\b)"
                rf"[\w@][\w.$<>,?@\[\] \t]*\s{ident}")
        pattern = kotlin if kotlin_file else java
    return re.compile(pattern)


def _declaration(lines, owner, method, kotlin_file):
    declaration = _declaration_pattern(owner, method, kotlin_file)
    return next((i for i, line in enumerate(lines)
                 if not line.lstrip().startswith(("//", "*", "/*", "import ")) and declaration.search(line)), None)


def _owned_declaration(text, owner, method, path):
    """Only a unique direct member of a recognizable owner can support a lone frame."""
    package, name = owner.rsplit(".", 1)
    code = _code(text)
    if re.findall(r"(?m)^package\s+([\w.]+);?\s*$", code) != [package]:
        return None
    kotlin = path.endswith(".kt")
    wanted = name.split("$")
    if kotlin and name.endswith("Kt") and path.split("/")[-1] == name[:-2] + ".kt":
        if "@file:" in code or method in ("<init>", "<clinit>"):
            return None
        wanted = []
    declaration = _declaration_pattern(owner, method, kotlin)
    scopes, matches = [], []
    header = re.compile(r"\b(?:class|interface|object|record)\s+(\w+)\b")
    for number, line in enumerate(code.split("\n")):
        start = 0
        for boundary in re.finditer(r"[{};]|$", line):
            part = line[start:boundary.start()]
            start = boundary.end()
            names = header.findall(part)
            if len(names) > 1:
                return None
            named = names[0] if names else None
            if kotlin and method == "<init>":
                if named and scopes + [named] == wanted and re.search(r"\bclass\s+\w+\s*(?:constructor\s*)?\(", part):
                    matches.append(number)
                elif not named and scopes == wanted and re.search(r"\bconstructor\s*\(", part):
                    matches.append(number)
            elif method == "<clinit>" and scopes == wanted:
                pattern = r"\bcompanion\s+object\b" if kotlin else r"^\s*static\s*$"
                if boundary[0] == "{" and re.search(pattern, part):
                    matches.append(number)
            elif scopes == wanted and not named and declaration.search(part):
                matches.append(number)
            if boundary[0] == "{":
                scopes.append(named)
            elif boundary[0] == "}":
                if not scopes:
                    return None
                scopes.pop()
    return matches[0] if not scopes and len(matches) == 1 else None


def excerpts(repo, commit, frames, *, require_declaration=False):
    """Both agent sandboxes can read prompts. Neither needs permission to run Git."""
    sources = {}
    paths = subprocess.check_output(["git", "ls-tree", "-rz", "--name-only", commit], cwd=repo,
                                    timeout=60).decode(errors="replace").split("\0")
    for frame in frames:
        owner, method = frame.rsplit(".", 1)
        package, name = owner.split("$", 1)[0].rsplit(".", 1)
        filenames = {name + ".java", name + ".kt", name.removesuffix("Kt") + ".kt"}
        candidates = [p for p in paths if "/src/main/" in "/" + p and p.split("/")[-1] in filenames]
        if require_declaration and len(candidates) > 4:
            continue
        for path in candidates[:4]:
            blob = subprocess.check_output(["git", "show", f"{commit}:{path}"], cwd=repo, timeout=30)
            text = blob.decode(errors="replace")
            if not re.search(r"(?m)^package\s+" + re.escape(package) + r";?\s*$", text):
                continue
            lines = text.splitlines()
            target = (_owned_declaration(text, owner, method, path) if require_declaration
                      else _declaration(lines, owner, method, path.endswith(".kt")))
            if target is None:
                if require_declaration:
                    continue
                sources.setdefault(frame, "Unanchored file excerpt (declaration not found):\n" +
                                   "\n".join(lines[:30])[:2400])
                continue
            if require_declaration and frame in sources:
                del sources[frame]
                break
            before = "\n".join(lines[max(0, target - 10):target])[-800:]
            sources[frame] = (before + "\n" + "\n".join(lines[target:target + 30]))[:2500]
            if not require_declaration:
                break
    return sources


def stopped(reason, *, worktree=None):
    summary(reason)
    # Detection routes already_handled to done. Preparation has its own diagnosis edge.
    if worktree is None:
        return {"status": "already_handled", "history": [reason]}
    return {"status": "diagnosis", "worktree": str(worktree), "history": [reason]}


def detect(evidence, repo):
    from .repo_ops import SetupError, branch_prs

    fp = evidence["fingerprint"]
    build, version = evidence["build"], evidence["version"]
    if (set(evidence) != {"fingerprint", "build", "version", "frames", "cause", "missing"}
            or not re.fullmatch(r"[a-f0-9]{64}", fp)
            or not re.fullmatch(r"IU-[0-9]{3}(?:\.[0-9]{1,9}){1,4}", build)
            or not re.fullmatch(_VERSION, version)
            or not eligible(evidence, {version}) or not marketplace.valid_sample(evidence)):
        raise SetupError("Invalid exception evidence")
    branch = "exception/" + fp
    release = releases(repo).get(version)
    if not release:
        return stopped("Missing or ambiguous release. Diagnosis only.")
    if branch_prs(branch, repo):
        return stopped("No investigation. A PR already exists.")
    affected, inferred = release
    if inferred:
        summary(f"Inferred release candidate `{affected}` from history. Artifact provenance is unconfirmed.")
    sources = excerpts(repo, affected, evidence["frames"], require_declaration=len(evidence["frames"]) == 1)
    if not sources:
        return stopped("No matching plugin source found in the affected release. Diagnosis only.")
    build = build.split("-")[-1]
    target = release_version("IIU", build) or "build " + build
    return {"status": "running", "branch": branch, "attempts": 0, "target_build": build,
            "target_version": target, "exception": dict(evidence, affected_sha=affected, inferred=inferred, sources=sources),
            "history": ["Selected one private exception group"]}


def main():
    if sys.argv[1] == "inventory":
        inventory()
    elif sys.argv[1] == "collect":
        skipped = []
        rows = marketplace.collect(int(os.environ["MARKETPLACE_ID"]), os.environ["MARKETPLACE_TOKEN"],
                                   tuple(json.loads(os.environ["PACKAGES"])), on_skipped=skipped.append)
        output("skipped", sum(skipped))
        output("groups", clusters(rows))
    elif sys.argv[1] == "track":
        track()
    else:
        raise ValueError


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("Private exception triage failed. Check inventory, access and response format.")
