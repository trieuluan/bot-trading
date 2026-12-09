from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.db import (
    ExnessExecutionState,
    ForexGapAudit,
    MarketCandle,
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
    assert all(item['value'] is None and item['status'] == 'unavailable' for item in runner.values())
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
