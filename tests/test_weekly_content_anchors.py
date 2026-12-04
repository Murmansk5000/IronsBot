# SPDX-License-Identifier: GPL-3.0-or-later
from dataclasses import replace

from ironsbot.weekly_content.anchors import MenuAnchor, MenuAnchors
from ironsbot.weekly_content.index import NewContentSnapshot
from ironsbot.weekly_content.menu import NewContentMenuLayout


def test_anchor_is_scoped_and_replaced_without_affecting_other_bots() -> None:
    store = MenuAnchors()
    anchor = MenuAnchor(
        1,
        2,
        3,
        "owner",
        1,
        15,
        NewContentSnapshot(
            baseline_established=True,
            config_version="version",
            weekly_cycle="week",
            items=(),
        ),
        NewContentMenuLayout(("pet",)),
    )
    other = replace(anchor, bot_id=4)
    store.replace(anchor, now=1)
    store.replace(other, now=1)
    assert store.get(1, 9, 3, now=1) is None
    assert store.get(*anchor.key, now=2) is anchor
    focused = replace(anchor, message_id=5, expires_at=20)
    store.replace(focused, now=3)
    assert store.get(*anchor.key, now=3) is None
    assert store.get(*other.key, now=3) is other
    assert store.get(*focused.key, now=20) is None
