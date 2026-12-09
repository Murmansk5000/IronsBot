# Published portrait mappings

> **Superseded on 2026-12-09.** Corrected portraits now ship as final PNG bytes in
> the pinned `pet_body` asset snapshot (`Murmansk-Seer/seer-unity-assets`,
> `portrait-corrected*` ref). IronsBot keeps only generic pinned-asset fetching:
> multi-source download, shared downloads, strict Git-blob byte verification,
> success caching and the bounded 32 s pet-info preparation fallback. The
> mapping/rule/donor design below was removed from the code and is kept here as
> historical context only.

IronsBot reads `pet_portrait_mapping(display_id, rule_json)` and
`portrait_mapping_sha256` from the validated SeerAPI SQLite publication.
No legacy portrait image BLOB, Release patch PNG, or patch index is read.
An explicit pet selection supplies its display ID. Resource-only requests use
the same qualified mappings if the resource is unambiguous; a skin selection
does not inherit an unrelated pet's mapping. Non-portrait assets are unchanged.

The shared resolver obtains the target and desktop donor through the existing
raw image store, with its fixed Git snapshots and fallbacks. It accepts only the
published historical H5 URL for an H5 donor. Donor reads bypass the resolver,
so reciprocal swaps have no recursion. A correction requires the target's
original pixels, its official package reference, and official model dependencies
to match the rule. The rule's display-to-model alias is published evidence;
do not infer a different model from an ID or image. Historical H5 donors must
match both the published file and pixel hashes. Desktop donors must match the
published package evidence and decoded pixel hash. If the desktop file hash
differs, IronsBot writes a metadata-free PNG with those exact pixels: the
reference export and runtime can use different zlib encoders.

Load listeners schedule background prewarming, with two warmup workers and
shared in-flight resolution for interactive requests. Only missing portraits
with transient failures are retried, at approximately 30 and 120 seconds after
the first round. After these rounds or the eight-minute batch deadline, later
requests still resolve portraits on demand. Missing images and conflicting
evidence are not retried by warmup; a snapshot change cancels its pending rounds.
A current correction is reused on disk after a restart, including offline,
only if its per-rule and
source identity and output checksum still match. The byte checksum of a
locally encoded desktop PNG guards the cache file, and the published pixel
hash guards the image; H5 cache entries retain the published file checksum.
Writes are atomic and check
the current identity again. A withdrawn or changed mapping cannot be served
from an old cache. A target already matching the expected output is left alone.
Unverified or failed substitution can show the raw original with an explicit
uncorrected result; it does not populate the corrected asset or complete render
cache. The final render identity includes the mapping publication digest.

Local acceptance used the verified release SQLite and live original sources:
823/824 and 1289/1290 matched all four published PNG digests; the official H5
donor for 15829 matched both its file and pixel digests. The official
ConfigPackage monsters record independently identified `15829.real_id=70`.
The shared image port produced the 15829 material without creating a missing
pet row in IronsBot. The two normal pet queries and real native detail renders
used the same corrected images, and a restart with the network disabled reused
all five locally verified results.

On Unraid, Linux zlib 1.2.13 did not reproduce the reference PNG bytes for
1289 and 1290. Verification against the unchanged release accepted the same
published pixels, warmed all 31 entries in an isolated cache, and rendered both
the direct portraits and native pet detail cards.

The retry follow-up ran two isolated Unraid jobs using the published SQLite
copy. The offline fault fixture observed attempts at 0.00, 30.03 and 120.09
seconds, skipped completed and unverified entries, and resolved the exhausted
item on demand after recovery. The independent online job checked the direct
and native detail images for 1289 and 1290 against published RGBA. Neither job
mounted production state or restarted the running bot.
