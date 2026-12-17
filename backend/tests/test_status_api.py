from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.db import (
    ExnessExecutionState,
    ForexGapAudit,
    MarketCandle,
    PaperWallet,
    RunnerPosition,
    Session,
    Workspace,
    WorkspaceCandle,
)
from backend.app.status_api import router


def client():
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_missing_components_are_not_halted_or_healthy():
    api = client()
    risk = api.get('/api/risk/status').json()
    assert all(item['value'] is None and item['status'] == 'unavailable' for item in risk.values())
    runner = api.get('/api/system/runner').json()
    assert runner['stop_alerts'] == []
    assert all(item['value'] is None and item['status'] == 'unavailable' for key, item in runner.items() if key != 'stop_alerts')
    demo = api.get('/api/system/demo-health').json()
    assert demo['stop_management_available']['value'] is None
    assert demo['intent_cancellation_rate']['value'] is None
    assert demo['entry_authorized'] is False
    assert api.post('/api/risk/status').status_code == 405


def test_existing_password_middleware_protects_routes(monkeypatch):
    from backend.app.main import password_gate

    monkeypatch.setenv('APP_PASSWORD', 'test-password')
    app = FastAPI()
    app.middleware('http')(password_gate)
    app.include_router(router)
    api = TestClient(app)
    for path in ('/api/risk/status', '/api/data/coverage', '/api/system/runner', '/api/system/demo-health'):
        assert api.get(path).status_code == 401


def test_coverage_counts_sources_and_audits():
    with Session.begin() as session:
        session.add(Workspace(id='coverage', name='coverage', venue='coverage', symbol='EURUSD'))
        for stamp in (100, 200):
            session.add(MarketCandle(source='mexc', symbol='BTC', timeframe='4h', time=stamp,
                                     open=1, high=1, low=1, close=1, volume=1))
        session.add(WorkspaceCandle(workspace_id='coverage', symbol='EURUSD', timeframe='1h',
                                    price_type='bid', time=300, open=1, high=1, low=1, close=1))
        session.add(ForexGapAudit(workspace_id='coverage', symbol='EURUSD', after=100, before=200,
                                  checked_at=300, retry_at=400, snapshot={}))
    result = client().get('/api/data/coverage').json()
    market = next(row for row in result['candles'] if row['provenance'] == 'market_candles')
    assert (market['min_time'], market['max_time'], market['count']) == (100, 200, 2)
    assert any(row.get('price_type') == 'bid' and row['count'] == 1 for row in result['candles'])
    assert result['gaps']['audits'][0]['count'] == 1
    assert all(result[key]['value'] is None for key in ('funding', 'spread', 'swap'))


def test_demo_snapshot_never_uses_live_or_claims_current_health():
    with Session.begin() as session:
        session.add(ExnessExecutionState(account='live', enabled=True, started_at=1,
                    snapshot={'account_mode': 'real', 'stop_management_available': True, 'verified_at': 10}))
        session.add(ExnessExecutionState(account='demo', enabled=False, started_at=1,
                    snapshot={'account_mode': 'demo', 'demo_verified': True,
                              'stop_management_available': False, 'verified_at': 20}))
    result = client().get('/api/system/demo-health').json()
    assert result['stop_management_available']['value'] is False
    assert result['stop_management_available']['as_of'] == 20
    assert result['entry_authorized'] is False
    assert result['intent_cancellation_rate']['value'] is None


def test_risk_environments_isolates_venues_and_currency_legs(monkeypatch):
    monkeypatch.setenv('EXNESS_DEMO_ACCOUNT_ID', '30000149831')
    monkeypatch.setenv('EXNESS_LIVE_ACCOUNT_ID', '28000110257')
    with Session.begin() as session:
        wallet = session.get(PaperWallet, 1)
        if wallet is None:
            session.add(PaperWallet(id=1, initial_balance=10000.0, balance=10000.0, funding_cursor=0))
        else:
            wallet.initial_balance = 10000.0
            wallet.balance = 10000.0
        session.add(
            RunnerPosition(
                id='pos-mexc-1',
                venue='mexc',
                account='mexc_paper',
                symbol='ETH_USDT',
                strategy='donchian_ts_momentum',
                side='short',
                status='open',
                size=1.0,
                entry=2000.0,
                stop=2100.0,
                risk=50.0,
                notional=1000.0,
                order_id='ord-1',
            )
        )
        session.add(
            RunnerPosition(
                id='pos-fx-1',
                venue='exness',
                account='30000149831',
                symbol='EURUSD',
                strategy='ema_pullback',
                side='long',
                status='open',
                size=0.1,
                entry=1.1,
                stop=1.09,
                risk=50.0,
                notional=11000.0,
                stop_on_broker=True,
                order_id='ord-2',
            )
        )
        session.add(
            ExnessExecutionState(
                account='30000149831',
                enabled=True,
                started_at=100,
                snapshot={
                    'account_mode': 'demo',
                    'demo_verified': True,
                    'stop_management_available': True,
                    'broker': {
                        'account_state': {
                            'currency': 'USD',
                            'balance': 10000.0,
                            'equity': 10000.0,
                        },
                        'positions': [],
                    },
                },
            )
        )

    res = client().get('/api/risk/environments')
    assert res.status_code == 200
    envs = res.json()['environments']

    paper = envs['futures_paper']
    assert paper['open_count'] == 1
    assert paper['risk_used_pct'] == 0.5
    assert paper['notional_ratio'] == 0.1
    assert paper['caps']['gross_max'] == 2.0
    assert paper['cluster']['kind'] == 'btc_beta'
    assert paper['cluster']['beta_short'] == 1

    demo = envs['forex_demo']
    assert demo['open_count'] == 1
    assert demo['risk_used_pct'] == 0.5
    assert demo['notional_ratio'] == 1.1
    assert demo['caps']['gross_max'] == 6.0
    assert demo['cluster']['kind'] == 'currency'
    assert {'currency': 'EUR', 'direction': 'Long', 'count': 1, 'cap': 3} in demo['cluster']['currency_legs']
    assert {'currency': 'USD', 'direction': 'Short', 'count': 1, 'cap': 3} in demo['cluster']['currency_legs']
    assert demo['c6']['stop_management_available'] is True
    assert demo['c6']['sl_covered_count'] == 1

    live = envs['forex_live']
    assert live['open_count'] == 0
    assert live['caps']['gross_max'] == 4.0
    assert live['caps']['daily_loss_mode'] == 'halt'


def test_current_baseline_is_scoped_to_venue_and_account(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from backend.app.db import EquitySnapshot

    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo-test")
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "live-test")
    now = datetime.now(timezone.utc)
    today, yesterday = now.date().isoformat(), (now.date() - timedelta(days=1)).isoformat()
    with Session.begin() as s:
        for venue, account, day, marker in (
            ("mexc", "mexc_paper", today, "paper-today"),
            ("exness", "demo-test", today, "demo-today"),
            ("exness", "live-test", yesterday, "live-yesterday"),
            ("__legacy__", "__legacy__", today, "legacy-today"),
        ):
            s.add(EquitySnapshot(venue=venue, account=account, utc_day=day, equity="10000",
                                 as_of=int(now.timestamp()), source=marker))
    api = client()
    status = api.get("/api/risk/status")
    assert status.status_code == 200 and status.json()["daily_loss"]["source"] == "paper-today"
    environments = api.get("/api/risk/environments")
    assert environments.status_code == 200
    result = str(environments.json())
    assert "paper-today" in result and "demo-today" in result
    assert "live-yesterday" not in result and "legacy-today" not in result
