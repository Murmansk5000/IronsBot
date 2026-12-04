# SPDX-License-Identifier: GPL-3.0-or-later
"""Short-lived, bot-and-group scoped references to published weekly menus."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .index import NewContentSnapshot
    from .menu import NewContentMenuLayout


@dataclass(frozen=True, slots=True)
class MenuAnchor:
    bot_id: int
    group_id: int
    message_id: int
    owner: str
    version: int
    expires_at: float
    snapshot: NewContentSnapshot
    layout: NewContentMenuLayout

    @property
    def key(self) -> tuple[int, int, int]:
        return self.bot_id, self.group_id, self.message_id


class MenuAnchors:
    def __init__(self) -> None:
        self._menus: dict[tuple[int, int, int], MenuAnchor] = {}

    def replace(self, anchor: MenuAnchor, *, now: float) -> None:
        self.discard(anchor.bot_id, anchor.owner, now=now)
        self._menus[anchor.key] = anchor

    def discard(self, bot_id: int, owner: str, *, now: float) -> None:
        keys = [
            key
            for key, value in self._menus.items()
            if value.expires_at <= now or (value.bot_id, value.owner) == (bot_id, owner)
        ]
        for key in keys:
            del self._menus[key]

    def get(
        self, bot_id: int, group_id: int, message_id: int, *, now: float
    ) -> MenuAnchor | None:
        key = (bot_id, group_id, message_id)
        anchor = self._menus.get(key)
        if anchor is not None and anchor.expires_at <= now:
            self._menus.pop(key, None)
            return None
        return anchor
