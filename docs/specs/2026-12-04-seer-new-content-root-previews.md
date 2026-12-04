# 周更新主菜单预览

Status: `completed`

Contract: `target`

Owner: `ironsbot.services.seer.new_content` and the weekly menu planner

## Scope

- The root pet category previews additions only. Keep the category accessible
  when it has only corrections, and retain all rows in the focused menu.
- Preview skills by default on the root when they are new and have a published
  link to at least one existing pet. Do not guess from names or incomplete pet
  comparisons. Keep explicit expansion for other categories and the preview cap.
- Image and text views use the same preview rows and selection keys. Invalidate
  the older root render cache. Keep the data release, commands and permissions.

## Verification

- Exercise modified-only pets, linked skills, mixed new/existing owners,
  unavailable pet comparison, disabled permissions, and the preview cap.
- Replay the December 4 release: one added pet and five qualifying new skills.
  Focused menus retain all six pet rows and twelve skill rows.
- Run menu, renderer and service regressions and static checks.

## Evidence And Rollback

- On 2026-12-04, 237 new-content tests passed. Ruff (lint and formatting),
  BasedPyright, compileall and the Git diff whitespace check passed on the patch.
- Read-only replay of published version `20261204165006` used the pet preview
  setting without adding skill to it. The preview contained 师澜, 混影伏行,
  支离赝我, 四辰不陨, 众像迭敛 and 泯邪渡世锋. The image row model matched
  the text/selection keys; focused menus retained six and twelve rows.
- A missing comparable pet category or missing published owner IDs suppresses
  the skill preview, not access to the full skill menu. Roll back by reverting
  this change; no configuration or database migration needs to be reversed.
