from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.app import exness_execution as ee
from backend.app.db import ExnessDeal, ExnessExecutionState, RunnerPosition, Session
from backend.app.exness import ExnessError, load_private_key
from backend.app.exness_demo_client import PREPARE_TTL, ExnessDemoClient
from backend.app.forex_costs import account_tag
from backend.app.forex_symbols import SYMBOLS
from backend.app.main import app

NOW = 1791900000


def route(positions, orders, equity="1000"):
    def get(path, params=None):
        if path.endswith("/snapshot"):
            return {"positions": list(positions), "orders": list(orders), "account_state": {"equity": equity}}
        return {"items": [], "has_more": False}

    return get


def dummy_api(positions=(), orders=(), is_demo=True, account_id="31000117657", equity="1000"):
    key = load_private_key("00" * 32)
    return SimpleNamespace(
        account_id=account_id,
        api_key="k",
        key=key,
        base_url="https://api.exness.com",
        next_request=0,
        request_interval=0.01,
        rate_limit_until=0,
        available_instruments=list(SYMBOLS),
        account=lambda: {"account_id": account_id, "is_demo": is_demo, "settings": {"currency": "USD"}},
        snapshot=lambda: {"positions": list(positions), "orders": list(orders), "account_state": {"equity": equity}},
        condition=lambda sym: {
            "instrument": sym,
            "trade_mode": "enabled",
            "exec_mode": "market",
            "quote_currency": "USD",
            "volume_min": "0.01",
            "volume_max": "100.0",
            "volume_step": "0.01",
            "contract_size": "100",
            "point_digits": 3,
        },
        limits=lambda: {
            "limits": {
                "rest": {
                    "global_account_rate": {"limit": 100, "window_seconds": 1},
                    "methods": [
                        {"api_operation_id": op, "rate_limit": {"limit": 100, "window_seconds": 1}}
                        for op in (
                            "openPosition",
                            "closePosition",
                            "getTradingStateSnapshot",
                            "getAccountDetails",
                            "modifyOrder",
                        )
                    ],
                }
            }
        },
        get=route(positions, orders, equity),
        client=SimpleNamespace(
            request=MagicMock(return_value=SimpleNamespace(status_code=202, json=lambda: {"operation_id": "op-1"}))
        ),
    )


@pytest.fixture(autouse=True)
def setup_env(monkeypatch):
    monkeypatch.setenv("EXNESS_SYMBOL", "XAUUSD")
    monkeypatch.delenv("EXNESS_SYMBOLS", raising=False)
    monkeypatch.setenv("EXNESS_ACCOUNT_ID", "31000117657")
    monkeypatch.setenv("EXNESS_DEMO_MAX_POSITIONS", "1")
    monkeypatch.setenv("EXNESS_DEMO_MAX_LOT", "0.01")
    monkeypatch.setenv("EXNESS_DEMO_RISK_PER_TRADE_USD", "25")
    monkeypatch.setattr(ee, "live_quote", lambda *_: {"bid": 4000.0, "ask": 4000.25, "time": NOW, "received_at": NOW})
    monkeypatch.setattr(
        "backend.app.forex_costs.spec_summary",
        lambda *_: {
            "profile": {
                "observed_at": NOW,
                "account_currency": "USD",
                "quote_currency": "USD",
                "commission_per_unit": 0,
                "instrument": "XAUUSD",
                "account_tag": account_tag("31000117657"),
            }
        },
    )


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("EXNESS_ACCOUNT_ID", raising=False)
    api = dummy_api()
    assert ee.verify_and_sync_account(api, now=NOW) == "disabled"


def test_sync_deals_preserves_missing_and_reported_costs(monkeypatch):
    api = dummy_api(account_id="cost-provenance-test")
    deals = [
        {"deal_id": "open", "position_id": "position", "type": "open",
         "commission": {"amount": "-1"}},
        {"deal_id": "close", "position_id": "position", "type": "close",
         "commission": {"amount": "-2"}, "swap": {"amount": "-3"}},
        {"deal_id": "missing", "position_id": "position", "type": "close"},
    ]
    monkeypatch.setattr(ee, "history", lambda *args: iter({"event_time": NOW - 1, "deal": d} for d in deals))
    ee.sync_deals(api, now=NOW)
    with Session() as session:
        snapshots = [session.get(ExnessDeal, (api.account_id, d["deal_id"])).snapshot for d in deals]
    assert snapshots[0]["commission"]["amount"] == "-1"
    assert snapshots[1]["commission"]["amount"] == "-2"
    assert snapshots[1]["swap"]["amount"] == "-3"
    assert "swap" not in snapshots[0]
    assert "commission" not in snapshots[2] and "swap" not in snapshots[2]


def test_verify_and_sync_account_sets_c6_snapshot():
    api = dummy_api()
    assert ee.verify_and_sync_account(api, now=NOW) == "verified"
    with Session() as session:
        state = session.get(ExnessExecutionState, api.account_id)
        assert state.snapshot["account_mode"] == "demo"
        assert state.snapshot["demo_verified"] is True
        assert state.snapshot["stop_management_available"] is True
        assert state.snapshot["verified_at"] == NOW


def test_sync_deals_preserves_snapshot_updates_during_fetch(monkeypatch):
    api = dummy_api()
    ee.beat(api.account_id, NOW)

    def concurrent_history(*_args):
        ee.record_error(api.account_id, ValueError("sentinel"), now=NOW)
        return iter(())

    monkeypatch.setattr(ee, "history", concurrent_history)
    ee.sync_deals(api, now=NOW + 1)
    with Session() as session:
        snapshot = session.get(ExnessExecutionState, api.account_id).snapshot
    assert snapshot["error"] == "ValueError"
    assert snapshot["history_until"] == NOW


def test_sync_deals_uses_connection_mode_after_mode_change(monkeypatch):
    api = dummy_api(account_id="live-history")
    api._mode = "real"

    def changing_history(*_args):
        monkeypatch.setattr(ee, "live_mode", lambda: False)
        return iter(())

    monkeypatch.setattr(ee, "history", changing_history)
    ee.sync_deals(api, now=NOW)
    with Session() as session:
        assert session.get(ExnessExecutionState, api.account_id).enabled is False


def test_verification_discards_snapshot_after_mode_change(monkeypatch):
    api = dummy_api()
    original_get = api.get

    def changing_get(path, params=None):
        result = original_get(path, params)
        if path.endswith("/snapshot"):
            monkeypatch.setattr(ee, "active_mode", lambda session=None: "real")
        return result

    api.get = changing_get
    assert ee.verify_and_sync_account(api, now=NOW) == "mode_changed"
    with Session() as session:
        snapshot = session.get(ExnessExecutionState, api.account_id).snapshot
    assert "verified_at" not in snapshot


def test_live_control_rejects_snapshot_without_stop_verification(monkeypatch, live_config):
    monkeypatch.setattr(ee, "opening_configured", lambda: True)
    monkeypatch.setattr(ee.time, "time", lambda: NOW)
    with Session.begin() as session:
        session.add(ExnessExecutionState(account="100", enabled=False, started_at=NOW, snapshot={
            "account_mode": "real", "verified_at": NOW,
        }))
    with pytest.raises(HTTPException) as error:
        ee.control(ee.ExecutionControl(enabled=True), account="100")
    assert error.value.status_code == 409


def test_verify_and_sync_account_falls_back_when_first_symbol_in_break(monkeypatch):
    monkeypatch.setenv("EXNESS_SYMBOLS", "XAUUSD,EURUSD")
    api = dummy_api()
    orig_condition = api.condition

    def condition_with_metal_break(sym):
        row = orig_condition(sym)
        if sym == "XAUUSD":
            row["trade_mode"] = "disabled"
        return row

    api.condition = condition_with_metal_break
    assert ee.verify_and_sync_account(api, now=NOW) == "verified"
    with Session() as session:
        state = session.get(ExnessExecutionState, api.account_id)
        assert state.snapshot["stop_management_available"] is True


def test_demo_history_is_read_only_account_scoped_and_paginated(monkeypatch):
    monkeypatch.setenv("EXNESS_ENVIRONMENT", "real")
    monkeypatch.setenv("EXNESS_ACCOUNT_ID", "101")
    monkeypatch.setenv("EXNESS_PREVIOUS_DEMO_ACCOUNT_ID", "202")
    with Session.begin() as session:
        session.add(
            ExnessExecutionState(
                account="202",
                enabled=False,
                started_at=NOW - 500,
                snapshot={"demo_verified": True, "history_synced_at": NOW, "broker": {"positions": [], "orders": []}},
            )
        )
        for account, pid, symbol, close_time, profit in (
            ("202", "1", "XAUUSD", NOW - 300, "7"),
            ("202", "2", "XAUUSD", NOW - 20, "-2"),
            ("202", "3", "XAUUSD", None, None),
            ("202", "4", "EURUSD", NOW - 10, "123"),
            ("101", "1", "XAUUSD", NOW - 10, "999"),
        ):
            base = {"instrument": symbol, "direction": "buy", "volume": "0.01"}
            session.add(
                ExnessDeal(
                    account=account,
                    deal_id=f"{pid}-open",
                    position_id=pid,
                    event_time=NOW - 400,
                    snapshot={**base, "type": "open", "price": "3900", "event_time": NOW - 400},
                )
            )
            if close_time:
                session.add(
                    ExnessDeal(
                        account=account,
                        deal_id=f"{pid}-close",
                        position_id=pid,
                        event_time=close_time,
                        snapshot={
                            **base,
                            "type": "close",
                            "price": "3901",
                            "event_time": close_time,
                            "profit": {"amount": profit},
                        },
                    )
                )
    client = TestClient(app)
    path = "/api/workspaces/exness_forex/execution/history/demo"
    response = client.get(path, params={"limit": 1, "account": "101"})
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2 and data["broker_profit"] == 5 and data["has_more"]
    assert data["groups"][0]["legs"][0]["position_id"] == "2"
    assert "enabled" not in data and "account_state" not in data
    data = client.get(path, params={"limit": 1, "offset": 1}).json()
    assert data["groups"][0]["realized_pnl"] == 7 and not data["has_more"]
    assert client.patch(path, json={"enabled": True}).status_code == 405
    monkeypatch.setenv("EXNESS_PREVIOUS_DEMO_ACCOUNT_ID", "101")
    assert client.get(path).status_code == 404


@pytest.fixture
def live_config(monkeypatch):
    for name, value in {
        "EXNESS_ENVIRONMENT": "real",
        "EXNESS_ACCOUNT_ID": "100",
        "EXNESS_PREVIOUS_DEMO_ACCOUNT_ID": "200",
        "EXNESS_LIVE_RISK_PER_SETUP_PCT": "0.25",
        "EXNESS_LIVE_MAX_TOTAL_RISK_PCT": "0.5",
        "EXNESS_LIVE_MAX_DAILY_DRAWDOWN_PCT": "1",
        "APP_PASSWORD": "test-only",
    }.items():
        monkeypatch.setenv(name, value)


def test_live_client_rejects_demo_and_can_close_when_opening_is_off(live_config):
    api = dummy_api(account_id="100")
    with pytest.raises(ExnessError, match="broker-verified"):
        ee.execution_client(api).mutate("DELETE", "close", position_id="1")


def test_demo_env_never_overrides_broker_real_account():
    api = dummy_api(is_demo=False)
    with pytest.raises(ExnessError, match="demo account"):
        ee.verify_and_sync_account(api, now=NOW)
    api.client.request.assert_not_called()


def test_summary_pairs_deals_into_positions_including_commission_and_swap():
    with Session.begin() as s:
        s.add(
            RunnerPosition(
                id="rp-99",
                venue="exness",
                account="31000117657",
                symbol="XAUUSD",
                strategy="donchian_ts_momentum",
                side="long",
                status="closed",
                size=1.0,
                entry=4000.0,
                stop=3990.0,
                risk=10.0,
                notional=4000.0,
                order_id="k-99",
                broker_order_id="99",
                opened_at=NOW - 100,
                closed_at=NOW - 10,
                net_pnl=9.5,
            )
        )
        s.add(
            ExnessDeal(
                account="31000117657",
                deal_id="1",
                position_id="99",
                event_time=NOW - 100,
                snapshot={
                    "deal_id": "1",
                    "position_id": "99",
                    "instrument": "XAUUSD",
                    "type": "open",
                    "direction": "buy",
                    "volume": "0.01",
                    "price": "4000.0",
                    "commission": {"amount": "-0.3"},
                    "event_time": NOW - 100,
                },
            )
        )
        s.add(
            ExnessDeal(
                account="31000117657",
                deal_id="2",
                position_id="99",
                event_time=NOW - 10,
                snapshot={
                    "deal_id": "2",
                    "position_id": "99",
                    "instrument": "XAUUSD",
                    "type": "close",
                    "direction": "sell",
                    "volume": "0.01",
                    "price": "4010.0",
                    "profit": {"amount": "10.0"},
                    "swap": {"amount": "-0.2"},
                    "event_time": NOW - 10,
                },
            )
        )
    client = TestClient(app)
    res = client.get("/api/workspaces/exness_forex/execution")
    assert res.status_code == 200
    data = res.json()
    assert data["closed_count"] == 1
    assert data["broker_profit"] == 9.5
    pos = data["positions"][0]
    assert pos["position_id"] == "99"
    assert pos["status"] == "closed"
    assert pos["pnl"] == pytest.approx(9.5)
    assert pos["cost_complete"] is False
    assert pos["cost_missing"] == ["close.commission:missing", "open.swap:missing"]
    assert data["cost_incomplete_count"] == 1
    assert pos["ownership_verified"] is True
    assert pos["strategy"] == "donchian_ts_momentum"


def test_open_position_cost_none():
    with Session.begin() as session:
        session.add(ExnessExecutionState(
            account="31000117657", enabled=False, started_at=NOW,
            snapshot={"broker": {"positions": [{"instrument": "XAUUSD", "position_id": "open-1",
                "direction": "buy", "volume": "0.01", "open_price": "4000",
                "create_time": "2026-10-13T00:00:00Z"}], "orders": []}},
        ))
    data = TestClient(app).get("/api/workspaces/exness_forex/execution").json()
    position = data["positions"][0]
    assert position["status"] == "open"
    assert position["cost_complete"] is None
    assert position["cost_missing"] == []


@pytest.mark.parametrize("value", ["0", "-1", "invalid", ""])
def test_invalid_position_limit_fails_safe(monkeypatch, value):
    monkeypatch.setenv("EXNESS_DEMO_MAX_POSITIONS", value)
    assert ee.max_positions() == 1


def test_prepare_cached_across_clients():
    api = dummy_api()
    calls = []
    orig_cond = api.condition
    api.condition = lambda sym: (calls.append("condition"), orig_cond(sym))[1]
    orig_acc = api.account
    api.account = lambda: (calls.append("account"), orig_acc())[1]
    orig_lim = api.limits
    api.limits = lambda: (calls.append("limits"), orig_lim())[1]

    ExnessDemoClient(api).prepare(require_flat=False)
    assert calls == ["account", "limits", "condition"]
    calls.clear()
    ExnessDemoClient(api).prepare(require_flat=False)
    assert calls == []


def test_prepare_shares_account_checks_but_not_conditions_across_symbols(monkeypatch):
    api = dummy_api()
    api.account = MagicMock(wraps=api.account)
    api.limits = MagicMock(wraps=api.limits)
    original = api.condition("XAUUSD")
    api.condition = MagicMock(side_effect=lambda symbol: {**original, "instrument": symbol})
    clock = [1000.0]
    monkeypatch.setattr("backend.app.exness_demo_client.time.monotonic", lambda: clock[0])
    for symbol in SYMBOLS:
        assert ExnessDemoClient(api).prepare(symbol, require_flat=False)["instrument"] == symbol
    assert api.account.call_count == api.limits.call_count == 1
    assert api.condition.call_count == len(SYMBOLS)
    clock[0] += PREPARE_TTL
    ExnessDemoClient(api).prepare("EURJPY", require_flat=False)
    assert api.account.call_count == api.limits.call_count == 2
    assert api.condition.call_count == len(SYMBOLS) + 1


@pytest.mark.parametrize(
    "attribute,value",
    [("account_id", "456"), ("base_url", "https://other.exness.com"), ("api_key", "other")],
)
def test_prepare_account_cache_does_not_survive_identity_change(attribute, value):
    api = dummy_api()
    ExnessDemoClient(api).prepare(require_flat=False)
    setattr(api, attribute, value)
    api.account = MagicMock(return_value={"is_demo": False})
    with pytest.raises(ExnessError, match="demo account"):
        ExnessDemoClient(api).prepare(require_flat=False)
    api.account.assert_called_once()


def test_prepare_cache_expires_and_rejects_env_change(monkeypatch):
    api = dummy_api()
    clock = [1000.0]
    monkeypatch.setattr("backend.app.exness_demo_client.time.monotonic", lambda: clock[0])
    ExnessDemoClient(api).prepare(require_flat=False)
    monkeypatch.setenv("EXNESS_ENVIRONMENT", "real")
    with pytest.raises(ExnessError, match="Demo XAUUSD"):
        ExnessDemoClient(api).prepare(require_flat=False)
    monkeypatch.setenv("EXNESS_ENVIRONMENT", "demo")
    api.account = lambda: {"is_demo": False}
    clock[0] += PREPARE_TTL
    with pytest.raises(ExnessError, match="demo account"):
        ExnessDemoClient(api).prepare(require_flat=False)


def test_cached_prepare_still_requires_flat_and_returns_copy():
    api = dummy_api(positions=[{"position_id": "1"}])
    condition = ExnessDemoClient(api).prepare(require_flat=False)
    condition["volume_min"] = "99"
    assert ExnessDemoClient(api).prepare(require_flat=False)["volume_min"] == "0.01"
    with pytest.raises(ExnessError, match="empty demo account"):
        ExnessDemoClient(api).prepare(require_flat=True)


def test_close_signing_failure_proves_no_transport_call(monkeypatch):
    from backend.app import exness_demo_client
    api = dummy_api()
    client = ExnessDemoClient(api)
    events = []
    monkeypatch.setattr(exness_demo_client, "signed_mutation_headers", lambda *a: (_ for _ in ()).throw(ValueError("sign")))
    with pytest.raises(ValueError, match="sign"):
        client.mutate("DELETE", "key", position_id="1", on_submit=lambda _: events.append("intent"),
                      on_not_sent=lambda: events.append("not_sent"))
    assert events == ["intent", "not_sent"]
    api.client.request.assert_not_called()


def test_close_transport_timeout_never_claims_not_sent():
    import httpx
    api = dummy_api()
    api.client.request.side_effect = httpx.ConnectError("unknown")
    events = []
    with pytest.raises(ExnessError, match="outcome unknown"):
        ExnessDemoClient(api).mutate("DELETE", "key", position_id="1", on_submit=lambda _: events.append("intent"),
                                     on_not_sent=lambda: events.append("not_sent"))
    assert events == ["intent"]


@pytest.mark.parametrize("payload,expected", [({"code": 3001, "secret": "private"}, 3001),
                                              ({"code": "3001"}, None), ({"code": True}, None),
                                              ({"code": -1}, None), ([], None)])
def test_close_http_error_only_exposes_numeric_code(payload, expected):
    api = dummy_api()
    api.client.request.return_value = SimpleNamespace(status_code=400, json=lambda: payload)
    with pytest.raises(ExnessError) as caught:
        ExnessDemoClient(api).mutate("DELETE", "key", position_id="1")
    assert caught.value.status_code == 400
    assert caught.value.broker_code == expected
    assert "private" not in str(caught.value)
