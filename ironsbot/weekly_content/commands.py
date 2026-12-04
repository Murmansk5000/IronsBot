# SPDX-License-Identifier: GPL-3.0-or-later
"""Weekly command aliases and menu presentation shared by both output modes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .index import AUTOCARD_NEW_CONTENT_CATEGORIES, PEAK_POOL_NEW_CONTENT_CATEGORIES

if TYPE_CHECKING:
    from .index import NewContentCategory
    from .menu import NewContentChoice, NewContentMenu

_ROOT = (
    "新增内容",
    "新增",
    "每周",
    "内容",
    "本周更新",
    "每周更新",
    "更新内容",
    "内容更新",
)
_PREFIXES = ("新增", "每周", "本周", "更新")
_CATEGORIES: dict[str, tuple[NewContentCategory, ...]] = {
    "成就": ("achievement",),
    "精灵": ("pet",),
    "皮肤": ("pet_skin",),
    "技能": ("skill",),
    "刻印": ("mintmark",),
    "套装": ("suit",),
    "部件": ("equip",),
    "座驾": ("mount",),
    "群星": AUTOCARD_NEW_CONTENT_CATEGORIES,
    "群星卡牌": ("autocard_card",),
    "群星角色": ("autocard_role",),
    "群星芯片": ("autocard_chip",),
    "群星场地": ("autocard_sanctuary_effect",),
    "圣域": ("autocard_sanctuary_effect",),
}
_POOL = (
    "巅峰环境变化",
    "巅峰变化",
    "巅峰修改",
    "巅峰池改变",
    "巅峰池变化",
    "池子修改",
    "池子改变",
)
REQUESTED_CATEGORIES: dict[str, tuple[NewContentCategory, ...] | None] = {
    **dict.fromkeys(_ROOT),
    **{
        f"{prefix}{name}": categories
        for name, categories in _CATEGORIES.items()
        for prefix in _PREFIXES
    },
    **dict.fromkeys(_POOL, PEAK_POOL_NEW_CONTENT_CATEGORIES),
    "新增卡牌": ("autocard_card",),
}


@dataclass(frozen=True, slots=True)
class MenuEntry:
    key: str
    choice: NewContentChoice


def menu_entries(menu: NewContentMenu) -> dict[str, MenuEntry]:
    result: dict[str, MenuEntry] = {}
    for index, choice in enumerate(menu.choices, 1):
        key = choice.key or str(index)
        result[key] = MenuEntry(key, choice)
    return result


def format_menu(
    menu: NewContentMenu, entries: dict[str, MenuEntry], footer: str
) -> str:
    lines = [menu.title]
    for key, entry in entries.items():
        choice = entry.choice
        if choice.is_visible:
            label = f"{key}. {choice.name}"
            if choice.description:
                label += f"：{choice.description}"
            lines.append(label)
    return "\n".join((*lines, footer))
