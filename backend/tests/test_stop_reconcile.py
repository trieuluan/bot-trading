import logging

import pytest

import httpx

from backend.app import runner_stop, status_api
from backend.app.runner_stop import StopChanges
from backend.app.exness import ExnessError
from backend.tests.test_sl_confirmation import _position, _state, _exness


@pytest.mark.parametrize("response,reason", [
    (None, "no_json"),
    ({"status": "rejected"}, "status_not_accepted"),
    ({"status": "accepted", "client_request_id": "wrong"}, "key_mismatch"),
    ({"status": "accepted", "operation_id": "oops"}, "oid_invalid"),
    ({"status": "accepted", "operation_id": "1"}, "ok"),
])
def test_classify_ack(response, reason):
    assert runner_stop.classify_ack(response, "key") == reason


@pytest.mark.parametrize("error,reason,status", [
    (ExnessError("secret", status_code=202), "parse_error", 202),
    (ExnessError("secret", status_code=400), "http_non_202", 400),
    (ValueError("secret"), "mutate_error", None),
    (ExnessError("secret"), "transport_unknown", None),
])
def test_mutate_failure_recorded(monkeypatch, caplog, error, reason, status):
    _position()
    broker, transport = _exness({"p1": 90})
    def fail(method, key, **kw):
        kw["on_submit"]({"key": key})
        if reason == "transport_unknown":
            raise error from httpx.ConnectError("secret")
        raise error
    monkeypatch.setattr(transport, "mutate", fail)
    with caplog.at_level(logging.INFO):
        broker.update_stop("sl-test", "XAUUSD", "long", 95)
    attempt = _state()[1]["exness_stop_last_attempt"]["p1"]
    assert attempt["reason"] == reason and attempt["status_code"] == status
    assert "secret" not in str(attempt) and "secret" not in caplog.text


@pytest.mark.parametrize("response,expected", [
    (None, "no_json"),
    ({"status": "unknown-secret", "secret-key": "secret-value"}, "status_not_accepted"),
    ({"status": "accepted", "client_request_id": "wrong"}, "key_mismatch"),
    ({"status": "accepted", "operation_id": "invalid"}, "oid_invalid"),
])
def test_invalid_ack_recorded_without_secrets(monkeypatch, caplog, response, expected):
    _position()
    broker, transport = _exness({"p1": 90})
    def reply(method, key, **kw):
        kw["on_submit"]({"key": key})
        return response
    monkeypatch.setattr(transport, "mutate", reply)
    with caplog.at_level(logging.INFO):
        broker.update_stop("sl-test", "XAUUSD", "long", 95)
    attempt = _state()[1]["exness_stop_last_attempt"]["p1"]
    assert attempt["reason"] == expected
    assert "secret" not in str(attempt) and "secret" not in caplog.text


def test_ack_exception_after_202_recorded(monkeypatch):
    _position()
    broker, transport = _exness({"p1": 90})
    original = StopChanges.callbacks
    def callbacks(self, *args, **kwargs):
        claim, cancel, acknowledge = original(self, *args, **kwargs)
        def fail(response):
            raise ValueError("secret")
        return claim, cancel, fail
    monkeypatch.setattr(StopChanges, "callbacks", callbacks)
    broker.update_stop("sl-test", "XAUUSD", "long", 95)
    attempt = _state()[1]["exness_stop_last_attempt"]["p1"]
    assert attempt["reason"] == "ack_error" and attempt["status_code"] == 202
    assert "secret" not in str(attempt)


def test_status_alerts_are_additive_and_hide_secrets(monkeypatch):
    import hashlib
    token = "secret-token"
    digest = hashlib.sha256(token.encode()).hexdigest()
    _position(plan={"exness_stop_intents": {"p1": {"token": token, "key": "secret-key", "target": 95, "claimed_at": 1000}},
                    "exness_stop_alerts": {"p1": {"no_opid": {"at": 1900, "token_hash": digest}}}})
    monkeypatch.setattr(status_api, "_runner_accounts", lambda session: {"acc-ex"})
    monkeypatch.setattr(status_api.time, "time", lambda: 2000)
    result = status_api.runner_status()
    assert result["stop_alerts"] == [{"symbol": "XAUUSD", "pid": "p1", "kind": "no_opid", "age_s": 1000}]
    assert "secret" not in str(result) and "95" not in str(result["stop_alerts"])
