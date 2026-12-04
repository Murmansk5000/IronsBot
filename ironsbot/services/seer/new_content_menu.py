# SPDX-License-Identifier: GPL-3.0-or-later
"""Platform-neutral planning for release content selection menus."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from typing import Literal

from .new_content import (
    AUTOCARD_NEW_CONTENT_CATEGORIES,
    CATEGORY_NAMES,
    DEFAULT_NEW_CONTENT_AUTO_EXPAND_MAX_ITEMS,
    PEAK_POOL_NEW_CONTENT_CATEGORIES,
    NewContentCategory,
    NewContentItem,
    NewContentSnapshot,
    format_new_content_item_description,
    format_new_content_pool_transition,
    new_content_category_preview_items,
    new_content_category_unavailable_message,
    new_content_root_category_items,
    new_content_stale_week_message,
)


@dataclass(frozen=True, slots=True)
class NewContentAction:
    kind: Literal["category", "item"]
    category: NewContentCategory
    item: NewContentItem | None = None


@dataclass(frozen=True, slots=True)
class NewContentMenuLayout:
    display_categories: tuple[NewContentCategory, ...]
    focused_category: NewContentCategory | None = None
    expanded_categories: frozenset[NewContentCategory] = frozenset()
    preview_max_items: int = DEFAULT_NEW_CONTENT_AUTO_EXPAND_MAX_ITEMS
    root_categories: tuple[NewContentCategory, ...] = ()


@dataclass(frozen=True, slots=True)
class NewContentChoice:
    name: str
    description: str
    action: NewContentAction
    key: str | None = None
    is_visible: bool = True


@dataclass(frozen=True, slots=True)
class NewContentMenu:
    title: str
    choices: tuple[NewContentChoice, ...]


def plan_new_content_menu(
    snapshot: NewContentSnapshot,
    available: tuple[NewContentCategory, ...],
    requested: tuple[NewContentCategory, ...] | None = None,
    *,
    expanded_categories: frozenset[NewContentCategory] = frozenset(),
    preview_max_items: int = DEFAULT_NEW_CONTENT_AUTO_EXPAND_MAX_ITEMS,
) -> NewContentMenuLayout | str:
    """Return a visible layout or the reason no selection can be offered."""

    if requested is not None and not set(requested).issubset(available):
        return "当前群未开放此新增内容分类。"
    if not snapshot.is_current_week or snapshot.cycle_status in {
        "cycle_unavailable",
        "baseline_unavailable",
        "syncing",
    }:
        return _cycle_menu_message(snapshot)
    categories = available if requested is None else requested
    comparable: tuple[NewContentCategory, ...] = tuple(
        category for category in categories if snapshot.is_category_comparable(category)
    )
    if requested is not None and not comparable:
        return new_content_category_unavailable_message(snapshot, requested)
    visible: tuple[NewContentCategory, ...] = tuple(
        category for category in comparable if snapshot.items_for(category)
    )
    if requested is not None and not visible:
        return _empty_new_content_message(snapshot, requested)
    if not visible:
        return "本周暂未检测到可验证的新增或修改内容。"
    return NewContentMenuLayout(
        display_categories=visible,
        root_categories=visible,
        focused_category=(
            requested[0] if requested is not None and len(requested) == 1 else None
        ),
        expanded_categories=frozenset(
            category
            for category in visible
            if category in expanded_categories
            and preview_max_items > 0
            and (
                category in PEAK_POOL_NEW_CONTENT_CATEGORIES
                or new_content_category_preview_items(
                    snapshot, category, preview_max_items
                )
            )
        ),
        preview_max_items=preview_max_items,
    )


def _cycle_menu_message(snapshot: NewContentSnapshot) -> str:
    if snapshot.cycle_status == "baseline_unavailable":
        return "本档新增内容缺少档期开始前的数据基线，暂无法可靠比较。"
    if snapshot.cycle_status == "syncing":
        return "新档期数据正在同步，稍后再查新增内容。"
    return new_content_stale_week_message(snapshot)


def focus_new_content_category(
    layout: NewContentMenuLayout, category: NewContentCategory
) -> NewContentMenuLayout:
    if category not in (layout.root_categories or layout.display_categories):
        msg = "new-content category is not available in this menu"
        raise ValueError(msg)
    return replace(
        layout,
        display_categories=(category,),
        focused_category=category,
        root_categories=layout.root_categories or layout.display_categories,
    )


def build_new_content_menu(
    snapshot: NewContentSnapshot, layout: NewContentMenuLayout
) -> NewContentMenu:
    if layout.focused_category is not None:
        category = layout.focused_category
        if category not in layout.display_categories:
            msg = "focused new-content category is not visible"
            raise ValueError(msg)
        choices = [_item_choice(item) for item in snapshot.items_for(category)]
        choices.extend(
            NewContentChoice(
                name=CATEGORY_NAMES[root_category],
                description="",
                action=NewContentAction("category", root_category),
                key=chr(ord("a") + index),
                is_visible=False,
            )
            for index, root_category in enumerate(
                layout.root_categories or layout.display_categories
            )
            if root_category != category
        )
        return NewContentMenu(
            title=f"🆕【{CATEGORY_NAMES[category]}】输入编号查看详情：",
            choices=tuple(choices),
        )
    choices: list[NewContentChoice] = []
    for index, category in enumerate(layout.display_categories):
        code = chr(ord("a") + index)
        items = new_content_root_category_items(snapshot, category)
        description = f"{len(items)} 项"
        is_pool = category in PEAK_POOL_NEW_CONTENT_CATEGORIES
        expanded = category in layout.expanded_categories
        if is_pool and expanded:
            transitions = Counter(
                format_new_content_pool_transition(item) for item in items
            )
            description += "｜" + "；".join(
                f"{transition}：{count} 只" for transition, count in transitions.items()
            )
        choices.append(
            NewContentChoice(
                name=f"▶ {CATEGORY_NAMES[category]}",
                description=description,
                action=NewContentAction("category", category),
                key=code,
            )
        )
        if expanded and not is_pool:
            choices.extend(
                _item_choice(item, key=f"{code}{item_index}")
                for item_index, item in enumerate(
                    new_content_category_preview_items(
                        snapshot,
                        category,
                        layout.preview_max_items,
                    ),
                    start=1,
                )
            )
    return NewContentMenu(
        title="🆕【新增内容】输入编号查看详情：", choices=tuple(choices)
    )


def _item_choice(item: NewContentItem, *, key: str | None = None) -> NewContentChoice:
    return NewContentChoice(
        name=item.name,
        description=format_new_content_item_description(item),
        action=NewContentAction("item", item.category, item),
        key=key,
    )


def _empty_new_content_message(
    snapshot: NewContentSnapshot, categories: tuple[NewContentCategory, ...]
) -> str:
    name = (
        "新增群星"
        if categories == AUTOCARD_NEW_CONTENT_CATEGORIES
        else CATEGORY_NAMES[categories[0]]
    )
    first_observations: tuple[NewContentCategory, ...] = tuple(
        category
        for category in categories
        if snapshot.category_state(category).reason == "first_observation"
    )
    if first_observations:
        notice = new_content_category_unavailable_message(snapshot, first_observations)
        return f"本周暂无{name}。{notice}"
    return f"本周暂无{name}。"
