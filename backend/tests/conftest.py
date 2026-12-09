import os
import tempfile
from pathlib import Path

import pytest

# Isolated database: never touches user's development data.
_test_dir = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = "sqlite:///" + str(Path(_test_dir.name) / "test.db")
os.environ["TRADING_MODE"] = "paper"


@pytest.fixture(autouse=True)
def database(monkeypatch):
    monkeypatch.delenv("EXNESS_SYMBOLS", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("EXNESS_COMMISSION_PER_LOT_USD", raising=False)
    monkeypatch.setenv("EXNESS_DEMO_EXECUTION_ENABLED", "false")
    monkeypatch.setenv("EXNESS_DEMO_ORDERS_ENABLED", "false")
    from alembic import command
    from alembic.config import Config

    from backend.app.db import (
        BotState,
        EquitySnapshot,
        EvaluationTrace,
        Event,
        ExnessDeal,
        ExnessExecutionState,
        ForexGapAudit,
        ForexInstrumentState,
        MarketCandle,
        MarketState,
        PaperCommand,
        PaperFunding,
        PaperNotification,
        PaperTrade,
        PaperWallet,
        RunnerEvaluation,
        RunnerHeartbeat,
        RunnerPosition,
        Session,
        WorkspaceCandle,
        WorkspaceFeedState,
    )

    command.upgrade(Config("alembic.ini"), "head")
    with Session.begin() as session:
        for model in (
            EvaluationTrace,
            RunnerEvaluation,
            RunnerPosition,
            EquitySnapshot,
            RunnerHeartbeat,
            ExnessExecutionState,
            ExnessDeal,
            ForexGapAudit,
            ForexInstrumentState,
            WorkspaceCandle,
            PaperFunding,
            PaperCommand,
            PaperNotification,
            PaperTrade,
            Event,
            MarketCandle,
        ):
            session.query(model).delete()
        # Migration seeds HALT=true (fail closed); tests start rearmed and restore a singleton row deleted by risk tests.
        from backend.app.db import RiskHaltChallenge, RiskHaltState, utcnow
        session.query(RiskHaltChallenge).delete()
        halt = session.get(RiskHaltState, 1)
        if halt is None:
            session.add(RiskHaltState(id=1, halted=False, reason=None, updated_at=utcnow(), version=0))
        else:
            halt.halted, halt.reason, halt.version = False, None, 0
        # Migration seeds every switch OFF; the suite starts with entries open (new tests turn them off).
        from backend.app.db import RuntimeControl
        for control in session.query(RuntimeControl).all():
            control.enabled, control.mode = True, "open"
        from backend.app.db import Workspace
        session.query(Workspace).filter(Workspace.id == "coverage").delete()  # leaked by test_status_api
        state = session.get(BotState, 1)
        state.enabled = False
        state.last_bar = 60
        state.heartbeat = None
        market = session.get(MarketState, 1)
        market.source = "synthetic"
        market.last_processed = None
        market.last_sync = None
        market.error = None
        market.retry_at = None

        for feed in session.query(WorkspaceFeedState).all():
            feed.started_at = feed.checked_until = feed.last_sync = feed.worker_heartbeat = None
            feed.error = feed.retry_at = None
            feed.enabled = False

        wallet = session.get(PaperWallet, 1)
        wallet.initial_balance = wallet.balance = 10000
        wallet.fee_bps = 8
        wallet.slippage_bps = 2
        wallet.quote = wallet.contract = None
        wallet.error = wallet.retry_at = wallet.funding_error = None
        wallet.funding_cursor = 0
        wallet.funding_synced_at = 0
