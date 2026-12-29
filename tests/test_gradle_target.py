from pathlib import Path

import pytest

from factory import nodes
from factory.gradle_target import verification_args
from factory.repo_ops import TARGET_IDE_ENV


FIXED = """
intellijPlatform {
    pluginVerification {
        // Check the ends of the supported range.
        ides {
            create(IntelliJPlatformType.IntellijIdeaCommunity, "2025.2")
            create(IntelliJPlatformType.IntellijIdeaUltimate, "263-EAP-SNAPSHOT") {
                useInstaller = false
            }
        }
    }
}
"""


PROVIDERS = """
// No compatFactoryTargetIde here.
intellijPlatform {
    pluginVerification {
        ides {
            create(
                org.jetbrains.intellij.platform.gradle.IntelliJPlatformType.IntellijIdea,
                providers.gradleProperty("pluginSinceBuild").map { it.substringBefore('.') },
            )
            create(
                org.jetbrains.intellij.platform.gradle.IntelliJPlatformType.IntellijIdea,
                ProductReleasesValueSource().map { entries -> entries.maxOrNull()!! },
            )
        }
    }
}
"""


@pytest.mark.parametrize("script_text", [FIXED, PROVIDERS])
@pytest.mark.parametrize("reported, expected", [
    ("263.7307.200", ["unverified"]),
    ("271.1", ["unverified"]),
    ("263.7307.353", []),
])
def test_explicit_verifier_appends_target_and_still_requires_report(tmp_path, monkeypatch, reported, expected, script_text):
    build = tmp_path / "build.gradle.kts"
    build.write_text(script_text)
    state = {"worktree": str(tmp_path), "target_build": "263.7307.353", "target_version": "2026.3.0.1"}
    scripts = []

    def gradle(cmd, cwd, timeout, env):
        assert cmd[:-2] == nodes.verify_command(tmp_path)
        assert cmd[-2] == "--init-script"
        init = Path(cmd[-1])
        scripts.append(init)
        assert not init.is_relative_to(tmp_path)
        assert env[TARGET_IDE_ENV] == "2026.3.0.1"
        script = init.read_text()
        assert 'gradleProperty("compatFactoryTargetIde")' in script
        assert 'pluginVerification.ides.create("IU", target)' in script
        assert "2026.3.0.1" not in script
        (cwd / "build/reports/pluginVerifier" / f"IU-{reported}").mkdir(parents=True)
        return 0, "BUILD SUCCESSFUL"

    monkeypatch.setattr(nodes, "sh", gradle)
    monkeypatch.setattr(nodes, "branch_guards", lambda *_: [])
    monkeypatch.setattr(nodes, "head_sha", lambda *_: "a" * 40)
    monkeypatch.setattr(nodes, "commits_ahead", lambda *_: 0)
    assert [p["kind"] for p in nodes.verify(state)["problems"]] == expected
    assert not scripts[0].exists()
    assert build.read_text() == script_text


@pytest.mark.parametrize("build, state", [
    (FIXED.replace('"263-EAP-SNAPSHOT"', 'providers.gradleProperty("compatFactoryTargetIde")'), {}),
    (PROVIDERS.replace('"pluginSinceBuild"', '"compatFactoryTargetIde"'), {}),
    ("/*" + FIXED + "*/", {}),
    ("\n".join("// " + line for line in FIXED.splitlines()), {}),
    ('val sample = """' + FIXED + '"""', {}),
    ("subprojects { " + PROVIDERS + " }", {}),
    (FIXED, {"verify_cmd": ["custom"]}),
    (FIXED, {"product_code": "CL"}),
    ("pluginVerification { ides { recommended() } }", {}),
    ("pluginVerification { ides { } }", {}),
])
def test_other_verification_setups_keep_original_command(tmp_path, build, state):
    (tmp_path / "build.gradle.kts").write_text(build)
    with verification_args(tmp_path, state) as args:
        assert args == []
