import hashlib
import io
import json
import re

import pytest

from factory import exceptions, marketplace


REPORT = "9123456789012345678"
ROW = {"id": REPORT, "appBuild": "IU-263.1234.5", "pluginVersion": "1.2-beta",
       "timestamp": 1780000000000, "comment": "private"}
TRACE = """java.lang.RuntimeException: private
    at org.plugin.Wrap.run(Wrap.java:1)
Caused by: java.lang.NoClassDefFoundError: org/example/Absent
    at org.plugins.Other.run(Unknown Source)
    at org.plugin.Main$1.load(Main.kt:42)
    at org.plugin.Controller.start(Controller.kt:6)
"""
URL = "https://bucket.s3.eu-west-1.amazonaws.com/key?X-Amz-Signature=private"
EMPTY = '{"statusCode":404,"message":"No plugin exceptions found"}'


def group(*rows, title="private title"):
    return {"title": title, "reportCount": len(rows), "reports": list(rows)}


class Response(io.BytesIO):
    def __init__(self, body="", location=None, status=200):
        super().__init__(body.encode() if isinstance(body, str) else body)
        self.status = status
        self.location = location

    def getheader(self, name):
        assert name == "Location"
        return self.location


@pytest.fixture
def network(monkeypatch):
    calls, responses = [], []

    class Connection:
        def __init__(self, host, timeout):
            self.host = host

        def request(self, method, path, headers):
            calls.append((self.host, method, path, headers))

        def getresponse(self):
            return responses.pop(0)

        def close(self):
            pass

    monkeypatch.setattr(marketplace, "HTTPSConnection", Connection)
    responses.extend([Response(json.dumps([group(ROW)])), Response("[]")])
    return calls, responses


def test_redirect_and_resolved(network):
    calls, responses = network
    groups = [group(dict(ROW, id="2"), title="Private title"), group(ROW, ROW)]
    responses[:] = [Response(location=URL, status=301), Response(json.dumps(groups)),
                    Response('["Private title"]'), Response(location=URL, status=301), Response(TRACE)]
    result, = marketplace.collect(31300, "secret", ("org.plugin",))
    base = "/api/plugins/31300/exceptions"
    auth = {"Authorization": "Bearer secret"}
    s3 = ("bucket.s3.eu-west-1.amazonaws.com", "GET", "/key?X-Amz-Signature=private", {})
    assert calls == [("plugins.jetbrains.com", "GET", base, auth), s3,
                     ("plugins.jetbrains.com", "GET", base + "/resolved", auth),
                     ("plugins.jetbrains.com", "GET", base + f"/{REPORT}/stacktrace", auth), s3]
    assert result.pop("report") == hashlib.sha256(REPORT.encode()).hexdigest()
    assert re.fullmatch("[0-9a-f]{64}", result.pop("fingerprint"))
    assert result == dict(build=ROW["appBuild"], version=ROW["pluginVersion"],
                          cause="java.lang.NoClassDefFoundError", missing="org.example.Absent",
                          frames=["org.plugin.Main$1.load", "org.plugin.Controller.start"])


def test_grouping_preserves_distinct_reports(network):
    _, responses = network
    responses[0] = Response(json.dumps([group(*(dict(ROW, id=str(i)) for i in range(1, 4)))]))
    responses.extend([Response(TRACE), Response(TRACE.replace("$1", "$9").replace("42", "7")),
                      Response(TRACE.replace("Absent", "Different"))])
    a, b, c = marketplace.collect(1, "secret", ("org.plugin.",))
    assert a["report"] != b["report"]
    assert a["fingerprint"] == b["fingerprint"] != c["fingerprint"]


@pytest.mark.parametrize("trace", [
    "user.example.com: private\n    at org.plugin.Controller.run(Controller.kt:42)",
    TRACE + "\nCaused by: https://private.example.org",
])
def test_non_class_headers_cannot_pass_as_causes(network, trace):
    network[1].append(Response(trace))
    with pytest.raises(RuntimeError):
        marketplace.collect(1, "secret", ("org.plugin",))


def test_elided_nested_cause_inherits_two_enclosing_frames(network):
    network[1].append(Response(TRACE + "\nCaused by: java.lang.AssertionError: private\n    ... 2 more"))
    sample, = marketplace.collect(1, "secret", ("org.plugin",))
    assert sample["cause"] == "java.lang.AssertionError"
    assert sample["frames"] == ["org.plugin.Main$1.load", "org.plugin.Controller.start"]
    assert sample["missing"] == ""


@pytest.mark.parametrize("prefixes", [(), ("org.plugin",)])
def test_diagnosis_only(network, prefixes):
    network[1].append(Response(TRACE.replace("org.plugin.Main", "org.other.Main") if prefixes else TRACE))
    result, = marketplace.collect(1, "secret", prefixes)
    assert result["frames"] == (["org.plugin.Controller.start"] if prefixes else [])


@pytest.mark.parametrize("url", [
    URL.replace("https", "http"), URL.replace(".com", ".com.evil.test"),
    URL.replace("bucket", "user@bucket"), URL.split("?")[0], "https://example.org/private",
])
@pytest.mark.parametrize("endpoint", [0, 2])
def test_reject_redirect(network, url, endpoint):
    calls, responses = network
    responses.insert(endpoint, Response(location=url, status=307))
    with pytest.raises(RuntimeError):
        marketplace.collect(1, "secret", ())
    assert len(calls) == endpoint + 1


@pytest.mark.parametrize("body", [
    "private", "{}", "null", "false", "0", '""', "[true]", json.dumps([ROW]),
    json.dumps([group(ROW), dict(group(ROW), title=None)]),
    json.dumps([dict(group(ROW), reportCount=True)]),
    json.dumps([dict(group(ROW, ROW), reportCount=1)]),
    json.dumps([dict(group(ROW), reports={})]),
    json.dumps([dict(group(ROW), reports=[])]),
    json.dumps([group()] * 1001),
    json.dumps([group(*([ROW] * 500)), group(*([ROW] * 501))]),
])
def test_bad_listing(network, body):
    calls, responses = network
    responses[0] = Response(body)
    with pytest.raises(RuntimeError) as error:
        marketplace.collect(1, "secret", ())
    assert len(calls) <= 2
    assert error.value.__context__ is None
    assert "private" not in str(error.value)


@pytest.mark.parametrize("response", [
    Response("private", status=403), Response("<html>private</html>"), Response("private.example"),
    Response(TRACE + "x" * marketplace._LIMIT), Response(location=URL, status=302),
])
def test_bad_trace(network, response):
    calls, responses = network
    responses.extend([Response(location=URL, status=302), response])
    with pytest.raises(RuntimeError):
        marketplace.collect(1, "secret", ())
    assert len(calls) == 4


@pytest.mark.parametrize("status", [204, 401, 403, 404, 503])
def test_empty_index_requires_success(network, status):
    calls, responses = network
    responses[0] = Response("[]", status=status)
    with pytest.raises(RuntimeError, match="Marketplace exception collection failed"):
        marketplace.collect(1, "secret", ())
    assert len(calls) == 1


@pytest.mark.parametrize("body", [
    "", "private", "null", "[" + EMPTY + "]", EMPTY + " private", EMPTY.encode("utf-16"),
    EMPTY.encode() + b"\xff", EMPTY + " " * marketplace._LIMIT,
    EMPTY.replace("404", "404.0"), EMPTY.replace("404", '"404"'), EMPTY.replace("404", "403"),
    EMPTY.replace("found", "found."), EMPTY.replace("found", "Found"),
    '{"statusCode":404}', EMPTY.replace("{", '{"extra":1,'),
    EMPTY.replace("{", '{"statusCode":403,'), EMPTY.replace("{", '{"message":"private",'),
], ids=lambda body: "oversized" if len(body) > marketplace._LIMIT else None)
def test_reject_other_index_404(network, body):
    calls, responses = network
    responses[:] = [Response(body, status=404)]
    with pytest.raises(marketplace.CollectionError) as error:
        marketplace.collect(26998, "secret", ())
    assert str(error.value) == "Marketplace exception collection failed for plugin 26998: index: invalid response (HTTP 404)"
    assert error.value.__context__ is None
    assert len(calls) == 1


def test_incomplete_index_404(network):
    _, responses = network
    responses[0] = Response(EMPTY, status=404)
    responses[0].length = 1  # Unread byte from the declared Content-Length.
    with pytest.raises(marketplace.CollectionError, match="index: invalid response"):
        marketplace.collect(26998, "secret", ())


@pytest.mark.parametrize("endpoint,status", [
    ("index", 200), ("index", 403), ("index", 503), ("index S3", 404),
    ("resolved", 404), ("trace", 404), ("trace S3", 404),
])
def test_empty_marker_only_on_direct_index_404(network, endpoint, status):
    calls, responses = network
    operation = endpoint.split()[0]
    del responses[["index", "resolved", "trace"].index(operation):]
    if endpoint.endswith("S3"):
        responses.append(Response(location=URL, status=302))
    responses.append(Response(EMPTY, status=status))
    with pytest.raises(marketplace.CollectionError) as error:
        marketplace.collect(10828, "secret", ())
    assert f"plugin 10828: {operation}:" in str(error.value)
    assert str(error.value).endswith(f"(HTTP {status})")
    assert error.value.__context__ is None
    assert calls and not responses


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("body,status", [("[]", 200), (EMPTY, 404),
                                         (' { "message":"No plugin exceptions found", "statusCode":404 } ', 404)])
def test_empty_index_reconciles_only_existing_tracker(network, monkeypatch, existing, capsys, body, status):
    calls, responses = network
    responses[:] = [Response(body, status=status)]
    for key, value in dict(GITHUB_REPOSITORY="private/hub", PLUGIN_REPO="org/plugin", MARKETPLACE_ID="1",
                           MARKETPLACE_TOKEN="secret", PACKAGES="[]", HANDLED="[]", VERSIONS="[]").items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    outputs = {}
    monkeypatch.setattr(exceptions, "output", outputs.__setitem__)
    monkeypatch.setattr(exceptions.sys, "argv", ["exceptions", "collect"])
    exceptions.main()
    assert [call[2] for call in calls] == ["/api/plugins/1/exceptions"]
    assert outputs == {"skipped": 0, "groups": {}}
    assert not capsys.readouterr().out

    writes = []

    def api(endpoint, *, method="GET", payload=None, **kwargs):
        if method == "GET":
            return [dict(title="Marketplace exception tracker for org/plugin (1)", number=42,
                         body=json.dumps({"a" * 64: {"status": "attempted"}}))] if existing else []
        writes.append((method, endpoint, payload))

    monkeypatch.setattr(exceptions, "github", api)
    monkeypatch.setenv("GROUPS_JSON", json.dumps(outputs["groups"]))
    monkeypatch.setenv("SKIPPED", str(outputs["skipped"]))
    exceptions.track()
    assert "exception" not in outputs
    assert writes == ([("PATCH", "repos/private/hub/issues/42", {"body": "{}"})] if existing else [])


@pytest.mark.parametrize("groups,resolved", [
    ([group(ROW)], ["private title"]), ([dict(group(ROW), reportCount=4)], ["private title"]),
])
def test_no_unresolved_reports(network, groups, resolved, capsys):
    calls, responses = network
    responses[:] = [Response(json.dumps(groups)), Response(json.dumps(resolved))]
    assert marketplace.collect(1, "secret", (), on_skipped=pytest.fail) == []
    assert len(calls) == 2
    assert not capsys.readouterr().out


def test_truncated_listing_signals_partial_without_misclassifying_missing_reports(network, capsys):
    _, responses = network
    responses[0] = Response(json.dumps([dict(group(ROW), reportCount=4)]))
    responses.append(Response(TRACE))
    skipped = []
    assert len(marketplace.collect(1, "secret", ("org.plugin",), on_skipped=skipped.append)) == 1
    assert skipped == [3]
    assert capsys.readouterr().out == "::warning::Marketplace exception index omitted 3 reports\n"


@pytest.mark.parametrize("resolved", ["{}", "[1]", '[{"title":"private"}]', '[""]'])
def test_reject_non_title_resolution(network, resolved):
    calls, responses = network
    responses[1] = Response(resolved)
    with pytest.raises(RuntimeError):
        marketplace.collect(1, "secret", ())
    assert len(calls) == 2


@pytest.mark.parametrize("bad", [
    None, {}, dict(ROW, id="../private"), dict(ROW, id=int(REPORT)), dict(ROW, id=str(2**63)),
    dict(ROW, timestamp=False), dict(ROW, pluginVersion="1\nprivate"), dict(ROW, appBuild=None),
    dict(ROW, appBuild="263.1234.5"),
])
def test_all_invalid_reports_fail_without_trace_fetch(network, bad):
    calls, responses = network
    responses[0] = Response(json.dumps([group(bad)]))
    with pytest.raises(RuntimeError):
        marketplace.collect(1, "secret", (), on_skipped=pytest.fail)
    assert len(calls) == 2


@pytest.mark.parametrize("bad_trace", ["private", b"\xff", "x" * (marketplace._LIMIT + 1)],
                         ids=["invalid", "encoding", "oversized"])
def test_partial_poll_only_warns_with_count(network, capsys, bad_trace):
    calls, responses = network
    responses[0] = Response(json.dumps([group(None, dict(ROW, id="7")), group(ROW, title="other")]))
    responses.extend([Response(bad_trace), Response(TRACE)])
    skipped = []
    sample, = marketplace.collect(1, "secret", ("org.plugin",), on_skipped=skipped.append)
    assert skipped == [2]
    assert len(calls) == 4
    assert sample["report"] == hashlib.sha256(REPORT.encode()).hexdigest()
    assert "private" not in str(sample) and REPORT not in str(sample)
    assert capsys.readouterr() == ("::warning::Skipped 2 malformed Marketplace exception reports\n", "")


@pytest.mark.parametrize("failure", [
    Response("private", status=401), Response("private", status=503),
    Response(location="https://private.invalid", status=301),
])
def test_transport_failure_after_success_is_fatal(network, capsys, failure):
    _, responses = network
    responses[0] = Response(json.dumps([group(ROW, dict(ROW, id="2"))]))
    responses.extend([Response(TRACE), failure])
    with pytest.raises(RuntimeError) as error:
        marketplace.collect(1, "secret", (), on_skipped=pytest.fail)
    assert error.value.__context__ is None
    reason = "invalid redirect" if failure.status == 301 else "unexpected status"
    assert str(error.value) == f"Marketplace exception collection failed for plugin 1: trace: {reason} (HTTP {failure.status})"
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("mode", ["status", "transport", "configuration", "invalid_id"])
def test_cli_exposes_only_safe_collection_diagnostics(network, monkeypatch, capsys, mode):
    _, responses = network
    monkeypatch.setattr(exceptions.sys, "argv", ["exceptions", "collect"])
    monkeypatch.setenv("MARKETPLACE_ID", "26998")
    monkeypatch.setenv("MARKETPLACE_TOKEN", "secret")
    monkeypatch.setenv("PACKAGES", "[]")
    prefix = "Marketplace exception collection failed for plugin 26998: index: "
    if mode == "status":
        responses[:] = [Response("private", status=401)]
        expected = prefix + "unexpected status (HTTP 401)"
    elif mode == "transport":
        def fail(*args, **kwargs):
            raise OSError(f"secret {URL} {REPORT}\n::warning::private")

        monkeypatch.setattr(marketplace, "HTTPSConnection", fail)
        expected = prefix + "transport error"
    elif mode == "invalid_id":
        monkeypatch.setenv("MARKETPLACE_ID", str(2**31))
        expected = "Marketplace exception collection failed: configuration: invalid input"
    else:
        monkeypatch.setenv("PACKAGES", "private")
        expected = "Private exception triage failed. Check inventory, access and response format."
    with pytest.raises(SystemExit) as error:
        exceptions._cli()
    assert error.value.code == expected
    assert error.value.__context__ is None
    assert capsys.readouterr() == ("", "")
