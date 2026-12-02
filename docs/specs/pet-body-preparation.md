# Pet Body Preparation

Status: `verified locally`
Contract: `baseline`
Owner: Seer pet-info rendering adapter
Related architecture: [ARCHITECTURE.md](../../ARCHITECTURE.md#change-design-gate)

## Problem And Goal

Preparing the mirrored pet body repeats PNG encoding even when source assets
are already warm. On UHD 730 host CPU, this took about 466 ms for pet 4950.
Keep the same pixels and the existing litehtml and fallback contracts.

## Design

- Use lossless PNG compression level 1 for the mirrored image.
- Share successful transformed bytes within the application, keyed by source
  digest and transform version. Use a 32 MiB byte-bounded LRU and at most two
  active transforms, with no disk cache or configuration changes.
- Retain the existing source validation, deadlines, diagnostics, and final
  cache admission. Placeholders and failed transforms do not enter the LRU.
- No template, database, other renderers, or backend changes.

## Acceptance

- Test same-content reuse, different content, duplicate and cancelled waiters,
  capacity, corrupt input, and placeholder handling.
- On the same Unraid host and offline snapshot, compare 30 warmed runs each
  of baseline, transformed-cache miss and hit, with final-image cache disabled.
- Verify pixels and require the heavy sample to improve by at least 20% on
  misses and 30% on hits. For the other samples allow up to the larger of
  5% or 10 ms of regression at the median and P95.
- Do not land a candidate failing acceptance; no rollout or data migration.

## Evidence (2026-12-02)

Unraid i3-12300T, offline, current main (`1d7399481c`) versus the candidate,
30 measured runs per cell after warmup. Final-image cache was disabled.

| Pet | Baseline median / P95 | Miss | Hit |
| --- | ---: | ---: | ---: |
| 7 | 151.6 / 155.5 ms | 150.8 / 153.5 ms | 148.2 / 161.2 ms |
| 70 | 364.6 / 383.8 ms | 359.6 / 383.3 ms | 345.3 / 369.2 ms |
| 4950 | 1043.9 / 1108.1 ms | 796.0 / 815.6 ms | 583.2 / 597.3 ms |

For pet 4950, preparation medians were 584.4, 335.5, and 121.0 ms.
The three outputs for each pet matched in dimensions and decoded RGBA; the
warm cache retained 3,134,204 bytes across the three samples. Python 3.11:
92 focused tests passed; Ruff, BasedPyright, compileall, and diff checks passed.
