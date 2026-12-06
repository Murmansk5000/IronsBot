# Pet information asset deadlines

The 45-second render preparation deadline must not race the individual asset
fallback. Pet information starts one 32-second deadline for its parallel asset
requests, retaining completed results and substituting only unfinished assets.
Missing effect icons are omitted; skill and effect text remain intact. The
coordinator still owns the overall deadline and text fallback.

The portrait uses at most 10 seconds per upstream, in order: pinned GitHub Raw,
jsDelivr, then CNB when the existing version and blob checks allow it. The
complete CNB exchange, including any LFS requests, shares one upstream budget.
No source or checksum validation is relaxed. The bounded request does not join
an unbounded download, but both can use the same verified asset bytes. Ending a
render's wait does not cancel another render's shared download. A late valid
asset can populate the asset cache, never submit another reply.

For audited portrait repositories with an exact published Git blob, a slow
primary chain gets an independent GitHub Blob API attempt after two seconds.
It has a two-slot shared concurrency cap, a 25-second deadline including slot
wait, a 12 MiB size cap, and must return a decodable PNG matching the published
Git blob exactly. No token or redirect is used. The first valid result cancels
the other route and uses the existing asset caches and 32-second render wait.
When the Blob API supports range requests, large images can use at most eight
parallel ranges under that same source deadline. The adapter validates every
range, requires an exact contiguous assembly, and verifies and caches only the
complete original. Small images or servers returning a complete 200 response
do not require parallel ranges.
Fast primary responses do not start an API request. For portrait 4444 the CNB
file and published file decode to the same RGBA pixels but have different Git
blob IDs; the current publication metadata authenticates bytes, not pixels.
Both PNGs have the same chunk kinds; their compressed IDAT payload sizes are
2,387,618 (CNB) versus 2,416,331 bytes (published).

Different assets are already fetched concurrently through the existing shared
asset limit (four in production at the time of investigation). Identical
requests share one download. Bound both resource and recovery concurrency;
do not replace the queue with unbounded threads.

## Unraid release gate (2026-12-05, China Standard Time)

An eight-range diagnostic fetched 4444's exact 2,416,820-byte published PNG in
14.66 seconds. A 12-second full transfer had received only 234,420 bytes.
The actual candidate still failed repeated direct Blob API requests at TLS or
connection setup and did not qualify for deployment. CNB returned a verified
asset for 4048 (0.52 s) and 3827 (0.54 s); it returned a different Git blob
for both 4444 (0.93 s) and 4800 (0.80 s), so neither was accepted. Pixel
identity has only been established for 4444. No production change was made.

Asset diagnostics retain per-source timing and show whether a fallback source
or placeholder was used. Degraded renders are not cached as complete. No
production configuration or SeerAPI changes are required.

## Shared portrait policy and lineup diagnosis (2026-12-06)

The lucky skin window opts into the same bounded portrait policy as pet info.
All offers and payment icons share a single 32-second wait, including queue
time. A slow card does not discard completed cards or change their order. A
deadline or a substituted asset prevents a complete-render cache write, even
if the image session returned placeholder bytes instead of raising. Payment
icons retain their existing sources.

For portraits with a known published Git blob, the hedge can also try Fastly's
jsDelivr endpoint pinned to the same repository revision. It uses separate
two-slot admission and the same 25-second backup budget and range limits as
the Git Blob API. The original Raw, jsDelivr, and CNB chain retains its
10-second per-source limit. One connection failure per Fastly range can be
retried within the same backup deadline, without restarting completed ranges.
The additional endpoint must return a PNG with
the exact published Git blob; the existing CNB pixel evidence is not accepted
as evidence for this endpoint. Parallelism is bounded at both the shared
asset and the backup route levels.

The lineup incident on 2026-12-06 resolved to category 3 skin 840 and legacy
head resource 1400840. The publisher's skin resolution pass covers classic
category 0. The paired publication has no head mapping or verified head
entry for skin 840, and the pinned image URL returned 404. The missing asset
is not evidence of a general network timeout. Prefer a positive published
head mapping even if the legacy resource ID is missing, and do not retry an
explicitly unresolved published mapping as a legacy URL. The absence of a
mapping row is not a universal negative fact: the skin head inventory is
not exhaustive. Keep the existing placeholder where the actual head is
unavailable and never substitute another skin's art as the requested skin.
