"""Resolve model roles before the hub touches logins and before local runs touch the plugin."""
from __future__ import annotations

import json
import os
from collections.abc import Mapping

from . import selfeval
from .agents import ci_reviewer_specs, parse_spec, role_vendors
from .repo_ops import run, untrusted_env

AGENT = "FACTORY_AGENT"
ORCHESTRATOR = "FACTORY_ORCHESTRATOR"
REVIEWER = "FACTORY_REVIEWER"
SECOND = "FACTORY_REVIEWER_SECOND"
RETRY = "FACTORY_AGENT_RETRY"
FALLBACK = "FACTORY_AGENT_FALLBACK"
REVIEW_FALLBACK = "FACTORY_REVIEWER_FALLBACK"
ROLES = (AGENT, REVIEWER, SECOND, RETRY, FALLBACK, REVIEW_FALLBACK)


def orchestrator(env: Mapping[str, str], roles: Mapping[str, str]) -> str:
    spec = env.get(ORCHESTRATOR) or ("" if env.get("FACTORY_AGENT_CMD") else roles[AGENT])
    if not spec:
        raise ValueError(f"{ORCHESTRATOR} is required with FACTORY_AGENT_CMD")
    try:
        parse_spec(spec)
    except ValueError as error:
        raise ValueError(f"{ORCHESTRATOR}: {error}") from error
    return spec


def claude_available() -> bool:
    if (flag := os.environ.get("FACTORY_CLAUDE_AVAILABLE")) in ("true", "false"):
        return flag == "true"
    rc, _, _ = run(["claude", "auth", "status"], timeout=5, env=untrusted_env(keep_ai_login="claude"))
    return rc == 0


def require_orchestrator_login(spec: str) -> None:
    if spec.partition(":")[0] == "codex":
        if not selfeval.codex_available():
            raise ValueError(f"{ORCHESTRATOR} requires a Codex login. Run 'codex login'.")
    elif not claude_available():
        raise ValueError(f"{ORCHESTRATOR} requires a Claude login. Run 'claude auth login'.")


def restore_roles(state: dict) -> None:
    """Recover from the checkpoint without inheriting another run's coordinator or command."""
    saved = state["agent_roles"]
    if not isinstance(saved, dict) or not all(isinstance(saved.get(key), str) for key in ROLES):
        raise ValueError("Incomplete saved agent roles. Start a new run.")
    if not state.get("custom_coder"):
        os.environ.pop("FACTORY_AGENT_CMD", None)
    elif not os.environ.get("FACTORY_AGENT_CMD"):
        raise ValueError("resume requires the original FACTORY_AGENT_CMD")
    spec = orchestrator({ORCHESTRATOR: state.get("orchestrator", ""),
                         "FACTORY_AGENT_CMD": os.environ.get("FACTORY_AGENT_CMD", "")}, saved)
    state["orchestrator"] = spec
    os.environ.update({key: saved[key] for key in ROLES})
    os.environ[ORCHESTRATOR] = spec


def overrides(env: Mapping[str, str], choices: Mapping[str, str]) -> dict[str, str]:
    result = dict(env)
    result.update(choices)
    for key, main in ((RETRY, AGENT), (FALLBACK, AGENT), (REVIEW_FALLBACK, REVIEWER)):
        if main in choices and key not in choices and env.get(key):
            if env[key].partition(":")[0] != choices[main].partition(":")[0]:
                print(f"Ignoring inherited {key} for this run because {main} changed vendor.", flush=True)
                result[key] = ""
    return result


def local_reviewer(env: Mapping[str, str]) -> str:
    if env.get(AGENT, "").partition(":")[0] == "codex":
        return "claude" if claude_available() else "codex"
    return "codex" if selfeval.codex_available() else "claude"


def _requested(env: Mapping[str, str]) -> dict[str, str]:
    roles = {key: env.get(key, "") for key in ROLES}
    if roles[REVIEWER] == "none":
        roles[SECOND], roles[REVIEW_FALLBACK] = "none", ""
    return roles


def resolve(env: Mapping[str, str], codex: bool | None = None, *, planning: bool = False,
            claude: bool = True) -> dict[str, str]:
    """None means local. On CI only the login-dependent defaults wait for codex-login."""
    roles = _requested(env)
    custom = env.get("FACTORY_AGENT_CMD")
    implicit = not roles[REVIEWER]
    inherited = roles[REVIEW_FALLBACK] if implicit else ""
    if inherited:
        try:
            fallback_vendor = parse_spec(inherited)[0]
        except ValueError as error:
            raise ValueError(f"{REVIEW_FALLBACK}: {error}") from error
        roles[REVIEW_FALLBACK] = ""
    if codex is not None:
        if not roles[AGENT]:
            roles[AGENT] = "claude:opus:medium"
            roles[RETRY] = roles[RETRY] or "claude:opus:high"
            roles[FALLBACK] = roles[FALLBACK] or "claude:sonnet:high"
        else:
            roles[SECOND] = roles[SECOND] or "none"
        prefer_codex = codex and (roles[AGENT].partition(":")[0] != "codex" or not claude)
        roles.update(ci_reviewer_specs(prefer_codex, roles))
    else:
        roles[AGENT] = roles[AGENT] or "claude"
        roles[REVIEWER] = roles[REVIEWER] or local_reviewer(env)
        roles[SECOND] = roles[SECOND] or "none"
    if inherited:
        if fallback_vendor == roles[REVIEWER].partition(":")[0]:
            roles[REVIEW_FALLBACK] = inherited
        elif not planning:
            print(f"Ignoring inherited {REVIEW_FALLBACK} because the default {REVIEWER} uses another CLI.",
                  flush=True)
    if custom:
        roles[RETRY] = roles[FALLBACK] = ""
    vendors = {}
    for key, spec in roles.items():
        if not spec or (key in (REVIEWER, SECOND) and spec == "none") or (custom and key == AGENT):
            continue
        try:
            vendor = parse_spec(spec)[0]
        except ValueError as error:
            raise ValueError(f"{key}: {error}") from error
        if vendor == "codex" and codex is False:
            raise ValueError(f"{key} requires Codex on CI. Set CODEX_AUTH_JSON or change {key}.")
        if vendor == "claude" and not claude:
            raise ValueError(f"{key} requires Claude on CI. Set CLAUDE_CODE_OAUTH_TOKEN or change {key}.")
        vendors[key] = vendor
    for key, main in ((RETRY, AGENT), (FALLBACK, AGENT), (REVIEW_FALLBACK, REVIEWER)):
        if key in vendors and main in vendors and vendors[key] != vendors[main]:
            raise ValueError(f"{key} must name the same CLI as {main}")
    return roles


def hub(env: Mapping[str, str]) -> dict:
    # The hub has no access to environment secrets. Leave the unconfigured reviewer undecided
    # until compute knows if the optional Codex login exists.
    env = overrides(env, {key: env["INPUT_" + key] for key in (AGENT, REVIEWER, SECOND, ORCHESTRATOR)
                          if env.get("INPUT_" + key)})
    roles = resolve(env, True, planning=True)
    coordinator = orchestrator(env, roles)
    selected = role_vendors(roles) | {coordinator.partition(":")[0]}
    value = selfeval.for_roles(env.get(selfeval.SETTING) or "auto", roles)
    if value != "off":
        selected.update(("claude", "codex") if value == "auto" else [value.partition(":")[0]])
    # Pass only the requested specs. Compute resolves defaults against the actual login.
    roles = _requested(env)
    # A fallback for an undecided reviewer must never force that reviewer's login.
    required = role_vendors(roles if roles[REVIEWER] else {**roles, REVIEW_FALLBACK: ""})
    required.add(coordinator.partition(":")[0])
    require_claude = (not roles[AGENT] or "claude" in required or value.startswith("claude:"))
    return {"roles": roles, "orchestrator": coordinator,
            "claude": "claude" in selected, "require_claude": require_claude,
            "codex": "codex" in selected,
            "require_codex": "codex" in required or value.startswith("codex:"), "evaluation": value}


if __name__ == "__main__":
    try:
        config = hub(os.environ) if os.environ.get("VERIFY_ONLY") != "true" else {
            "roles": {}, "claude": False, "codex": False, "require_codex": False, "evaluation": "off"}
    except ValueError as error:
        message = str(error).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::error::{message}")
        raise SystemExit(1)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print("agents=" + json.dumps(config, separators=(",", ":")), file=output)
