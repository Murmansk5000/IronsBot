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

Asset diagnostics retain per-source timing and show whether a fallback source
or placeholder was used. Degraded renders are not cached as complete. No
production configuration or SeerAPI changes are required.
