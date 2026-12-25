import os
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import text

# Isolated database: never touches user's development data.
_test_dir = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = "sqlite:///" + str(Path(_test_dir.name) / "test.db")
os.environ["TRADING_MODE"] = "paper"


@pytest.fixture(autouse=True)
def database(monkeypatch):
    for var in (
        "EXNESS_SYMBOLS",
        "APP_PASSWORD",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "EXNESS_COMMISSION_PER_LOT_USD",
        "EXNESS_ENVIRONMENT",
        "EXNESS_ACCOUNT_ID",
        "EXNESS_DEMO_ACCOUNT_ID",
        "EXNESS_LIVE_ACCOUNT_ID",
        "EXNESS_API_KEY",
        "EXNESS_LIVE_API_KEY",
        "EXNESS_PRIVATE_KEY",
        "EXNESS_LIVE_PRIVATE_KEY",
        "EXNESS_DEMO_EXECUTION_ENABLED",
        "EXNESS_DEMO_ORDERS_ENABLED",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("EXNESS_DATA_ENABLED", "false")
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
    # Epochs are append-only (0035 triggers block UPDATE/DELETE). Drop triggers, delete test-made rows
    # (keep migration seeds `migration-*`), restore the exact trigger SQL, all in one transaction.
    from backend.app.db import engine
    with engine.begin() as c:
        triggers = c.execute(text(
            "SELECT name, sql FROM sqlite_master WHERE type='trigger' "
            "AND tbl_name IN ('risk_cap_epochs', 'risk_cap_epoch_runtime')")).all()
        for name, _ in triggers:
            c.execute(text(f'DROP TRIGGER "{name}"'))
        c.execute(text("DELETE FROM risk_cap_epoch_runtime"))
        c.execute(text("DELETE FROM risk_cap_epochs WHERE idempotency_key NOT LIKE 'migration-%'"))
        for _, sql in triggers:
            c.execute(text(sql))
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
        # Migration seeds every switch OFF; tests start futures_paper and forex_demo open, forex_live manage_only (mutually exclusive).
        from backend.app.db import RuntimeControl
        for control in session.query(RuntimeControl).all():
            control.changed_by, control.changed_at, control.reason = "migration", utcnow(), None
            if control.environment == "forex_live":
                control.enabled, control.mode = False, "manage_only"
            else:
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
