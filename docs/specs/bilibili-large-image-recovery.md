# Bilibili Large Image Recovery

Status: `verified locally`
Contract: `baseline`
Owner: Bilibili delivery and QQ Official upload adapter

## Scope

Tencent returned HTTP 400 / 850027 during upload completion for a
20,947,549-byte PNG composed from 13,202,359 bytes of source images.
No failed image reached message submission. Handle proven pre-submit
upload timeouts without weakening uncertain-delivery protection.

## Design

- Retry 850027 only during controlled upload completion with evidence that
  message submission has not started. Use existing durable attempt budgets.
- When a Bilibili collage would grow its source group, freeze the originals
  in the existing order. Existing frozen units stay immutable.
- At 8 MiB of frozen media, admit at most four QQ Official image workers per
  dynamic. The first upload budget starts after admission; keep its durable
  deadline across retries, and hold capacity until the worker drains.
- Report provider upload timeouts, local budget exhaustion, and uncertain
  submissions separately. Do not change config or replay old deliveries.

## Acceptance

Use offline source bytes and simulated responses. Verify image sequence,
retry classification, durable deadlines, concurrency, and recovery.
Do not send production test messages or deploy.

## Evidence (2026-12-02)

- Replayed both frozen originals offline. The local collage was 21,039,962
  bytes; the new policy selected 5,849,535 and 7,352,824 source bytes unchanged.
- With simulated transport and a temporary ledger, six original targets
  admitted at most four large image sends. Queued units had no deadline yet;
  only the unit receiving 850027 was retried and its deadline stayed fixed.
- Scoped Ruff, BasedPyright, compileall and diff checks passed. The broader
  suite had 778 passes, 2 skips and one bootstrap failure on existing local
  SQLite state. Isolated bootstrap and focused delivery tests passed (41).
