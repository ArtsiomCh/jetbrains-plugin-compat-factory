"""Quota readings and the model switch they drive."""
import json
import sys

import pytest

from factory import quota
from factory.quota import Quota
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
    assert [(name, w.used, w.resets_at, w.minutes) for name, w in reading.long] == [("7d", 23.0, 1796058000, 10080)]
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
    assert [(name, w.used, w.resets_at, w.minutes) for name, w in reading.long] == [("7d", 47.0, 1796322095, 10080)]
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


WEEK = 7 * 24 * 60


NOW = 1_800_000_000


def _weekly(used: float, elapsed_pct: float, short: float | None = None, now: float = NOW) -> Quota:
    resets = now + (1 - elapsed_pct / 100) * WEEK * 60
    weekly = ("7d", quota._Window(used, resets, False, WEEK))
    windows = ((("5h", quota._Window(short, now + 3600, False, 300)),) if short is not None else ()) + (weekly,)
    return Quota(max(w.used for _, w in windows), False, "test", long=(weekly,), windows=windows)


@pytest.mark.parametrize("used, elapsed, short, slack, tier", [
    (20, 15, 10, None, "deep"),
    (26, 15, 10, None, "main"),       # 11 points ahead of an even spend
    (25, 15, 10, None, "deep"),       # within the default 10
    (40, 20, 10, "25", "deep"),
    (20, 15, 85, None, "main"),       # the 5-hour window at its cap for the deep model
    (20, 15, 84, None, "deep"),
    (90, 95, 10, None, "main"),       # weekly at its cap, even behind the week's pace
    (94, 99, 10, None, "main"),
    (95, 99, 10, None, "fallback"),   # near a limit
    (20, 15, 95, None, "fallback"),
    (20, 15, None, None, "deep"),     # no 5-hour window reported: the weekly one decides
])
def test_reviewer_tier_follows_the_consult_skills_limits(monkeypatch, used, elapsed, short, slack, tier):
    if slack:
        monkeypatch.setenv("FACTORY_QUOTA_PACE_SLACK", slack)
    assert quota.reviewer_tier(_weekly(used, elapsed, short), now=NOW)[0] == tier


def test_reviewer_tier_falls_back_on_any_window_near_its_limit_even_of_unknown_length():
    odd = Quota(96, False, "x", windows=(("x", quota._Window(96, None, False, None)),))
    assert quota.reviewer_tier(odd, now=NOW) == ("fallback", "x at 96%")


def test_codex_limits_prefer_the_codex_bucket():
    window = lambda used: {"usedPercent": used, "windowDurationMins": 300, "resetsAt": NOW}
    result = {"rateLimits": {"primary": window(10)}, "rateLimitsByLimitId": {"codex": {"primary": window(97)}}}
    assert quota.parse_codex_limits(result).used == 97


def test_reviewer_tier_without_a_readable_weekly_window_never_goes_deep():
    assert quota.reviewer_tier(Quota()) == ("main", "limits unknown")
    short_only = Quota(10, False, "5h 10%", windows=(("5h", quota._Window(10, NOW, False, 300)),))
    assert quota.reviewer_tier(short_only, now=NOW) == ("main", "weekly limit unknown")
    no_reset = Quota(10, False, "7d 10%", long=(("7d", w := quota._Window(10, None, False, WEEK)),),
                     windows=(("7d", w),))
    assert quota.reviewer_tier(no_reset, now=NOW) == ("main", "7d reset time unknown")


def test_the_coder_isnt_paced():
    assert quota.choose("claude:opus", "claude:sonnet", _weekly(60, 10, 10))[0] == "claude:opus"


def test_pace_needs_a_reset_time_and_a_long_window():
    no_reset = Quota(60, False, "7d 60%", long=(("7d", quota._Window(60, None, False, WEEK)),))
    assert quota.ahead_of_pace(no_reset) == ""
    # A 5-hour window isn't paced: it refills before the next nightly run.
    out = json.dumps({**CLAUDE_EVENT, "rate_limit_info": {"unifiedWindows": {
        "five_hour": {"utilization": 0.6, "resetsAt": 1_800_000_000 + 4 * 3600, "status": "allowed"}}}})
    assert quota.parse_claude_probe(out).long == ()


FAKE_APP_SERVER = """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("id") == 1:
        print(json.dumps({"id": 1, "result": {}}), flush=True)
        print(json.dumps({"method": "account/updated", "params": {}}), flush=True)
    elif msg.get("id") == 2:
        print(json.dumps({"id": 2, "result": RESULT}), flush=True)
"""


def test_codex_quota_asks_the_app_server(tmp_path):
    server = tmp_path / "server.py"
    server.write_text(FAKE_APP_SERVER.replace("RESULT", repr(CODEX_RESULT)))
    assert real_codex_quota((sys.executable, str(server))) == quota.parse_codex_limits(CODEX_RESULT)
    exits = tmp_path / "exits.py"
    exits.write_text("import sys; sys.exit(3)")
    assert real_codex_quota((sys.executable, str(exits))) == Quota()  # no answer: unknown
    assert real_codex_quota((str(tmp_path / "missing"),)) == Quota()
