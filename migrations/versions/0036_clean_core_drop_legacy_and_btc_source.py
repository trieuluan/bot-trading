"""Clean-core: drop 15 legacy tables, switch BTC_USDT market_state source to mexc_futures."""
from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None

LEGACY = (  # child -> parent
    "auto_paper_decisions", "auto_paper_state", "futures_learning_state", "futures_open_interest",
    "paper_pending_orders", "mtf_observation_events", "mtf_observation_state", "mtf_research_samples",
    "forex_paper_trades", "forex_paper_accounts", "forex_observations", "exness_execution_trades",
    "exness_entry_intents", "backtest_runs", "signals",
)


def upgrade():
    for table in LEGACY:
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("UPDATE market_state SET source = 'mexc_futures' WHERE id = 1 AND source = 'synthetic'")


def downgrade():
    raise NotImplementedError("0036 drops legacy tables irreversibly; restore from backup")
