"""Supply the factory target to Kotlin builds with an explicit IDEA verifier list."""
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .gradle_bound import kotlin_tokens


# IntelliJ Platform Gradle Plugin 2.10.5 and 2.11: VerifyPluginTask resolves the
# dependencies separately. IU selects unified IDEA for versions from 2025.3 onward.
_INIT = """\
if (gradle.parent == null) {
    gradle.rootProject { project ->
        project.pluginManager.withPlugin("org.jetbrains.intellij.platform") {
            project.afterEvaluate {
                def target = project.providers.gradleProperty("compatFactoryTargetIde").get()
                project.extensions.getByName("intellijPlatform").pluginVerification.ides.create("IU", target)
            }
        }
    }
}
"""

_PACKAGE = "org . jetbrains . intellij . platform . gradle .".split()
_IDEA_TYPES = {"IntellijIdea", "IntellijIdeaCommunity", "IntellijIdeaUltimate"}


def _needs_target(build):
    tokens = [token[0] for token in kotlin_tokens(build)]
    if any("compatFactoryTargetIde" in value for value in tokens):
        return False
    scopes = []
    for index, value in enumerate(tokens):
        if value == "{":
            scopes.append(tokens[index - 1] if index else "")
        elif value == "}" and scopes:
            scopes.pop()
        elif value == "create" and scopes == ["intellijPlatform", "pluginVerification", "ides"]:
            if tokens[index + 1:index + 2] != ["("]:
                continue
            start = index + 2
            if tokens[start:start + len(_PACKAGE)] == _PACKAGE:
                start += len(_PACKAGE)
            arg = tokens[start:start + 4]
            if len(arg) == 4 and arg[:2] == ["IntelliJPlatformType", "."] and arg[2] in _IDEA_TYPES and arg[3] == ",":
                return True
    return False


@contextmanager
def verification_args(wt: Path, state):
    script = wt / "build.gradle.kts"
    if state.get("verify_cmd") or state.get("product_code", "IIU") != "IIU" or not script.is_file():
        yield []
        return
    build = script.read_text(encoding="utf-8", errors="replace")
    if not _needs_target(build):
        yield []
        return
    with tempfile.TemporaryDirectory(prefix="compat-factory-") as directory:
        init = Path(directory) / "target.gradle"
        init.write_text(_INIT, encoding="utf-8")
        yield ["--init-script", str(init)]
