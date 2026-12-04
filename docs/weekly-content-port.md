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

The extracted index and menu can read v5 version `20261204165006`;
the root replay produced one pet and five skills, and the focused
menus held six pet rows and twelve skill rows.
