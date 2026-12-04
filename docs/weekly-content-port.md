# Weekly content port

Status: implementing locally; the PR destination is not yet confirmed.

## Contract

Port the weekly index and menu from Murmansk5000/IronsBot onto the verified
Nattsu39/IronsBot baseline `e42b71731f1f38516b280e1fcd28e06dd702741c`.
Keep the upstream OneBot/NoneBot adapter, permission checks, database sync,
and HTML renderer. Do not bring in the fork's application composition,
additional transports, or private extensions.

- The weekly feature owns release validation, category comparison and menu
  planning. It reads published facts without generating a baseline locally.
- Use the existing database session and permission model at the adapter.
  An incompatible database must produce an explicit unavailable message, not
  an empty successful week. No change to the normal SeerAPI source is implied.
- Feed the same category and item choices to image and text presentation.
  Keep root letters, item keys, focused numeric choices, stale-snapshot
  checks, and the distinction between exiting and returning to the root.
- Use published owner IDs for root skill previews; full category menus
  remain available. Preserve category filters, revisions and pool data.

## Gates

Verify the upstream default database separately from the compatible v5
release. Exercise representative root and focused menus, navigation,
permissions, image/text fallback and release changes on this branch.
Do not describe the port as merge-ready if a required data producer or
adapter remains unavailable. Rollback is removal of the isolated port;
no upstream branch or data is changed by preparing it.

## Data compatibility

The default upstream asset (`SeerAPI/api-data:latest`, SHA-256
`8735073210d02032a27cbe2f798a816bbb05ffb12c79df7f7f1c1e50b46ab1f2`)
passes SQLite quick check but contains none of `new_content_release`,
`new_content_item`, or `new_content_category_state`. An upstream release
containing the weekly contract or a separately configured v5 publication
is a prerequisite. Existing Seer queries must keep their existing source.
Set `WEEKLY_CONTENT_LOCAL_PATH` to a compatible published SQLite snapshot,
or leave it unset when the normal release provides the tables. A configured
weekly path is opened read-only; failures are reported without falling back
to a different publication.

The extracted index and menu can read v5 version `20261204165006`;
the root replay produced one pet and five skills, and the focused
menus held six pet rows and twelve skill rows.

## Local verification

- The target branch's locked requirements install without changing its lock.
  On 2026-12-04 all 72 tests and targeted Ruff, BasedPyright, compileall and
  whitespace checks passed.
- Loaded the upstream plugins locally and replayed the compatible release
  through HTMLKit (880 × 468 PNG, offline assets) and through the adapter's
  forced text fallback. Checked the root, child, return and item selection.
- The upstream port has its own category allowlist and uses the upstream
  prompt lifecycle. Weekly group replies recognize only the current menu's
  OneBot receipt, scoped to the receiving bot and group. Another member can
  quote that menu and select an entry, but cannot exit the owner's menu
  with `0`. This does not add another transport or copy the wider permission
  architecture. Selected details use verified release payloads and field diffs.
- Pet and pool selections reuse the upstream native pet card with data from
  the same weekly snapshot, bypassing the ordinary pet render cache. Produced
  a 1200 × 3812 PNG for pet 4973 from v5 using offline image fixtures, and
  verified that a stale snapshot was rejected.
- Skin, mintmark, suit, equipment and mount selections call existing upstream
  builders with ORM records from the weekly session. Skin 895 resolved to
  image resource 1400895 in a OneBot message with offline assets. The sample
  contains no weekly mintmark/equipment rows, so this smoke did not exercise
  those selections on live weekly data. Missing rows retain the published
  text detail.
- Menu thumbnails and pool portraits use the publication's Git commit and
  verify its SHA-256 or Git blob digest. If a manifest is present, missing,
  invalid or slow assets are omitted without retrying a mutable source.
  The previous upstream image path is used only for legacy publications
  without a manifest.
- Downloaded pet head 4973 and skin body 1400895 at the registered Git
  revision, verified both PNGs against the manifest with the candidate's
  HTTP code, and generated a real-avatar 880 × 490 root menu. The full
  upstream branch suite then passed 81 tests. This is a menu smoke; native
  detail-card renderers still follow their upstream asset policies.
- A framework-dispatch regression feeds OneBot events through the registered
  command and actual temporary matchers. With a local SQLite fixture and
  no transport calls, it checks the shared preview keys, focused numeric
  selection, return and exit, other-user isolation, group restrictions, and
  invalidation when the publication changes. The full suite passed 82 tests.
- Added shared-reply dispatch coverage for valid root and focused keys,
  non-owner `0`, stale pages, mismatched author and cross-group replies.
  The full suite passed 83 tests.
