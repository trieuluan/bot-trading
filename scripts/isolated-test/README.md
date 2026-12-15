# Isolated acceptance checks

This directory contains the project-specific test payloads extracted from HiveDeck.
Run `python3 scripts/isolated-test/test_runner.py` for local archive validation. It needs no credentials or external network.

The disposable PostgreSQL runner expects a verified source archive and a fresh, isolated database. Never point it at an existing stack. The Demo payload requires a separate signing host and explicit authorization. The Rust source snapshots document the retired host protocol and depend on the previous HiveDeck journal. They are reference material, not a standalone service. Nothing here starts automatically. Keep the trading controls and reconciliation requirements in the project.
