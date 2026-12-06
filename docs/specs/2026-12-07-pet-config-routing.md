# Pet configuration reply routing

## Baseline and scope

Keep one portable command and the existing image permission `pet_config`.
When the same syntax is used in a group, the opt-in `deny_pet_config`
feature can return a configurable message. Only an explicit effective
group grant enables it, including for superusers. Private chats, blacklists,
reserved image commands and the existing local image lookup are unchanged.

TOML controls route order and notice text. The default order is image then
notice; unpublished or absent image bytes do not change the chosen route.
The notice uses only the existing resolver's exact name, alias and ID
phase. Menus opened by the image route recheck that route's permission before
accessing the image. There is no new identity mapping or stored state.

## Verification and release

Test both platforms, explicit group grants and bypass, route order, exact
recognition, missing images, reserved commands and menu permission changes.
Roll out only to the declared `xitalun` group after the exact image builds.
Keep the original configuration available for supervised rollback.
