# ADR-099 One-shot broker Demo verification

**Status** Accepted
**Date** 2026-12-16

## Context

A disposable local run can verify a checkout, migration and cleanup. It cannot establish that a broker accepted a stop change. Retrying a lost response could duplicate an order.

## Decision

Keep ADR-098 local scopes unchanged. A dedicated `broker_demo` assignment requires a direct Owner turn, an independent reading of its complete text and a matching current local receipt. The Owner must authorize the temporary database rearm after flat reconciliation and the complete isolated Exness Demo lifecycle. A plan approval, scheduler tick or child cannot supply that authority.

The host verifies a Demo USD account, flat positions and orders, instrument conditions and fresh ticks. It signs requests itself. The isolated runner has only loopback, temporary PostgreSQL and a credentialless relay. The host permits one minimum XAUUSD buy with a protective stop, one tightening PATCH and a close restricted to that position. An operation key, confirmed opening interval, unique order and linked deal establish ownership. A comment alone is insufficient.

Persist phase claims before writes and operation IDs after acknowledgement. On restart or revocation, reconcile by reads and allow only the protective close of a proven owned position if no close was submitted. An ambiguous outcome stays blocked. Reconciliation is bounded to three automatic attempts. Docker cleanup remains independently scheduled.

A verified receipt requires observed settlement, confirmed close, flat snapshot and cleanup. The matching parent Crew can resolve only its pinned setup finding using a current receipt and version. A review notice carries evidence across restarts. Normal verification and child completion checks still gate Done.

## Consequences

No generic broker command, reusable trading grant or manually registered test endpoint is exposed. An unknown opening without a durable operation ID requires reconciliation outside automatic execution. A stale checkout, conflicting activity, another position, or ambiguous history can prevent acceptance. The relay tests the pinned client's stop change and settlement path. It does not run a production trading loop.
