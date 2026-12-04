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
