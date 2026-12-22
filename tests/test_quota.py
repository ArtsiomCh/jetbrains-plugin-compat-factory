"""Quota readings and the model switch they drive."""
import json
import sys

import pytest

from factory import quota
from factory.quota import Quota
from factory.quota import claude_quota as real_claude_quota
from factory.quota import codex_quota as real_codex_quota  # before conftest's no_quota_probes patch

# claude 2.1.332, `-p --output-format stream-json --verbose` (2026-11-29).
CLAUDE_EVENT = {"type": "rate_limit_event", "rate_limit_info": {
    "status": "allowed", "resetsAt": 1795952400, "rateLimitType": "five_hour", "overageStatus": "rejected",
    "unifiedWindows": {"five_hour": {"utilization": 0.07, "resetsAt": 1795952400, "status": "allowed"},
                       "seven_day": {"utilization": 0.23, "resetsAt": 1796058000, "status": "allowed"}}}}
# codex-cli 0.166 app-server, account/rateLimits/read (2026-11-29).
CODEX_RESULT = {"ordinaryUsageAllowed": True, "rateLimits": {
    "limitId": "codex", "primary": {"usedPercent": 15, "windowDurationMins": 300, "resetsAt": 1795969535},
    "secondary": {"usedPercent": 47, "windowDurationMins": 10080, "resetsAt": 1796322095},
    "rateLimitReachedType": None}}


def test_claude_probe_reads_both_windows():
    out = "\n".join(['{"type":"system"}', json.dumps(CLAUDE_EVENT), "not json", '{"type":"result"}'])
    reading = quota.parse_claude_probe(out)
    assert (reading.used, reading.limited, reading.text) == (23.0, False, "5h 7%, 7d 23%")
    assert [(name, round(w.used), w.resets_at) for name, w in reading.windows] == [("5h", 7, 1795952400),
                                                                                    ("7d", 23, 1796058000)]
    rejected = json.loads(json.dumps(CLAUDE_EVENT))
    rejected["rate_limit_info"]["unifiedWindows"]["five_hour"].update(utilization=1.0, status="rejected")
    assert quota.parse_claude_probe(json.dumps(rejected)).limited
    assert quota.parse_claude_probe('{"type":"result"}') == Quota()  # no event: unknown
    odd = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": [1, 2]}})
    assert quota.parse_claude_probe(odd) == Quota()  # a changed schema is unknown, not a crash


def test_a_failing_probe_is_unknown(monkeypatch):
    monkeypatch.setattr(quota, "codex_quota", lambda: 1 / 0)
    assert quota.read("codex:gpt-6.2-astra:high") == Quota()


def test_codex_limits_read_both_windows():
    reading = quota.parse_codex_limits(CODEX_RESULT)
    assert (reading.used, reading.limited, reading.text) == (47.0, False, "5h 15%, 7d 47%")
    assert [(name, w.used, w.resets_at) for name, w in reading.windows] == [("5h", 15.0, 1795969535),
                                                                             ("7d", 47.0, 1796322095)]
    reached = {**CODEX_RESULT, "rateLimits": {**CODEX_RESULT["rateLimits"], "rateLimitReachedType": "primary"}}
    assert quota.parse_codex_limits(reached).limited
    assert quota.parse_codex_limits({**CODEX_RESULT, "ordinaryUsageAllowed": False}).limited
    assert quota.parse_codex_limits({}) == Quota()


@pytest.mark.parametrize("reading, fallback, threshold, expected", [
    (Quota(76, False, "5h 76%"), "codex:sol", None, "codex:sol"),
    (Quota(74, False, "5h 74%"), "codex:sol", None, "codex:astra"),
    (Quota(75, False, "5h 75%"), "codex:sol", "70", "codex:sol"),
    (Quota(91, False, "5h 91%"), None, None, "codex:astra"),  # no fallback set
    (Quota(), "codex:sol", None, "codex:astra"),               # unknown
    (Quota(100, True, "5h 100%"), "codex:sol", None, "codex:astra"),  # at the limit the caller doesn't call
])
def test_choose_switches_at_the_threshold(monkeypatch, reading, fallback, threshold, expected):
    if threshold:
        monkeypatch.setenv("FACTORY_QUOTA_THRESHOLD", threshold)
    spec, note = quota.choose("codex:astra", fallback, reading)
    assert spec == expected and (expected in note)


NOW = 1_800_000_000


def _reading(**used: float) -> Quota:
    windows = tuple((name, quota._Window(u, NOW, u >= 100)) for name, u in used.items())
    return Quota(max(used.values()), any(w.at_limit for _, w in windows), "test", windows=windows)


@pytest.mark.parametrize("used, tier", [
    ({"h5": 94, "d7": 90}, "main"),
    ({"h5": 95, "d7": 10}, "fallback"),
    ({"h5": 10, "d7": 96}, "fallback"),
])
def test_the_required_reviewer_falls_back_near_a_limit(used, tier):
    assert quota.reviewer_tier(_reading(**used))[0] == tier


def test_reviewer_tier_falls_back_on_any_window_near_its_limit_even_of_unknown_length():
    odd = Quota(96, False, "x", windows=(("x", quota._Window(96, None, False)),))
    assert quota.reviewer_tier(odd) == ("fallback", "x at 96%")
    assert quota.reviewer_tier(Quota()) == ("main", "limits unknown")


@pytest.mark.parametrize("used, skipped", [
    ({"5h": 50, "7d": 12}, ""),
    ({"5h": 51, "7d": 12}, "5h 51% used, over 50%"),
    ({"5h": 3, "7d": 70}, "7d 70% used, over 50%"),
])
def test_the_second_reviewer_needs_half_of_each_window(used, skipped):
    assert quota.second_room(_reading(**used)) == skipped


def test_the_second_reviewer_runs_on_an_unknown_reading_and_not_at_a_limit():
    assert quota.second_room(Quota()) == ""
    assert quota.second_room(_reading(**{"5h": 100})).startswith("at its usage limit")


def test_codex_limits_prefer_the_codex_bucket():
    window = lambda used: {"usedPercent": used, "windowDurationMins": 300, "resetsAt": NOW}
    result = {"rateLimits": {"primary": window(10)}, "rateLimitsByLimitId": {"codex": {"primary": window(97)}}}
    assert quota.parse_codex_limits(result).used == 97


def test_claude_probe_login(monkeypatch):
    monkeypatch.setenv("CODEX_HOME", "private")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "claude-test")

    def probe(cmd, *, env, **kwargs):
        assert "CODEX_HOME" not in env and "CLAUDE_CODE_OAUTH_TOKEN" in env
        return 0, "", ""

    monkeypatch.setattr(quota, "run", probe)
    real_claude_quota()


FAKE_APP_SERVER = """
import json, os, sys
assert "CLAUDE_CODE_OAUTH_TOKEN" not in os.environ and "CODEX_HOME" in os.environ
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("id") == 1:
        print(json.dumps({"id": 1, "result": {}}), flush=True)
        print(json.dumps({"method": "account/updated", "params": {}}), flush=True)
    elif msg.get("id") == 2:
        print(json.dumps({"id": 2, "result": RESULT}), flush=True)
"""


def test_codex_quota_asks_the_app_server(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", "private")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "claude-test")
    server = tmp_path / "server.py"
    server.write_text(FAKE_APP_SERVER.replace("RESULT", repr(CODEX_RESULT)))
    assert real_codex_quota((sys.executable, str(server))) == quota.parse_codex_limits(CODEX_RESULT)
    exits = tmp_path / "exits.py"
    exits.write_text("import sys; sys.exit(3)")
    assert real_codex_quota((sys.executable, str(exits))) == Quota()  # no answer: unknown
    assert real_codex_quota((str(tmp_path / "missing"),)) == Quota()
