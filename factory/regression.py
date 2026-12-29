"""Run only in the isolated, unprivileged job. Gradle executes repository code."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import xml.etree.ElementTree as ET

from .exception_sources import FLAT_TEST, STANDARD_TEST, test_root
from .marketplace import root_trace, valid_evidence


def _snapshot(repo, sha, root):
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "archive", "--format=tar", sha], cwd=repo, stdout=archive,
                       stderr=subprocess.DEVNULL, check=True, timeout=120)
        archive.seek(0)
        with tarfile.open(fileobj=archive, mode="r:") as tree:
            for item in tree:
                if not (item.isfile() or item.isdir()):
                    raise ValueError("unsupported archive entry")
                tree.extract(item, root, filter="data")


def _run(root, selector):
    reports = root / "build/test-results/test"
    if reports.exists():
        raise ValueError("preexisting reports")
    home = root.parent / (root.name + "-home")
    home.mkdir()
    env = {k: os.environ[k] for k in ("PATH", "JAVA_HOME", "SystemRoot", "ComSpec", "PATHEXT")
           if k in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), GRADLE_USER_HOME=str(home / ".gradle"),
               TMP=str(home), TEMP=str(home), TMPDIR=str(home))
    launcher = [str(root / "gradlew.bat")] if os.name == "nt" else ["sh", "./gradlew"]
    result = subprocess.run([*launcher, "--no-daemon", "--no-build-cache", "--rerun-tasks",
                             "test", "--tests", selector], cwd=root, env=env, timeout=1200,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    report, = reports.glob("TEST-*.xml")
    if report.is_symlink() or report.resolve() != report or report.stat().st_size > 8_000_000:
        raise ValueError("invalid report")
    suite = ET.fromstring(report.read_bytes().decode("utf-8"))
    case, = suite.iter("testcase")
    if (suite.tag != "testsuite" or suite.get("tests") != "1" or suite.get("skipped", "0") != "0"
            or case.get("classname") != selector or not case.get("name", "").strip()
            or any(child.tag not in ("failure", "error", "system-out", "system-err") for child in case)):
        raise ValueError("invalid test case")
    for tag in ("failure", "error"):
        if suite.get(tag + "s", "0") != str(len(case.findall(tag))):
            raise ValueError("inconsistent report")
    return result.returncode, case


def _matches(failure, cause, frames, missing):
    try:
        outer, root, absent, methods = root_trace(failure.text or "")
    except ValueError:
        return False
    return (failure.get("type") == outer and root == cause and absent == missing
            and bool(set(methods).intersection(frames)))


def check(repo: Path, base: str, head: str, evidence: dict) -> bool:
    try:
        cause, frames, missing = evidence["cause"], evidence["frames"], evidence["missing"]
        if not valid_evidence(cause, missing, frames):
            return False
        root = test_root(repo, base)
        if not root:
            return False
        pattern = FLAT_TEST if root == "tests" else STANDARD_TEST
        paths = subprocess.check_output(
            ["git", "diff", "--no-renames", "--diff-filter=A", "--name-only", "-z", base, head, "--",
             "src/test", "tests"], cwd=repo, stderr=subprocess.DEVNULL, timeout=60).decode().split("\0")
        if any(path and not path.startswith(root + "/") for path in paths):
            return False
        match, = (m for path in paths if (m := pattern.fullmatch(path)))
        selector = match[1].replace("/", ".")
        with tempfile.TemporaryDirectory() as tmp:
            before, after = (Path(tmp).resolve() / name for name in ("base", "head"))
            _snapshot(repo, base, before)
            _snapshot(repo, head, after)
            target = before / match[0]
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as dest, (after / match[0]).open("rb") as source:
                shutil.copyfileobj(source, dest)
            code, failed = _run(before, selector)
            failure, = failed.findall("failure") + failed.findall("error")
            if code != 1 or not _matches(failure, cause, frames, missing):
                return False
            code, passed = _run(after, selector)
            return (code == 0 and passed.get("name") == failed.get("name")
                    and passed.find("failure") is None and passed.find("error") is None)
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError, tarfile.TarError,
            ET.ParseError, LookupError):
        return False


def main():
    from . import prep, publish

    parser = argparse.ArgumentParser()
    for arg in ("intent", "prep", "bundle", "repo"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    try:
        if prep._sha256(args.prep / prep.RECORD) != os.environ["PREP_SHA"]:
            raise ValueError
        record = prep.read(args.prep)
        evidence = record["state"]["exception"]
        repo = args.repo.resolve()
        prep.materialize(record, args.prep, repo, None)
        out, _ = publish.candidate(publish.load(args.intent), record, repo, args.bundle)
        receipt = publish.regression_receipt(record, out.sha)
        if check(repo, record["base_sha"], out.sha, evidence):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                print("receipt=" + receipt, file=output)
        else:
            print("Matching regression not confirmed.")
    except Exception:
        raise SystemExit("Regression inputs failed validation.") from None


if __name__ == "__main__":
    main()
