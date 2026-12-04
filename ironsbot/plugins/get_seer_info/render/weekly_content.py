# SPDX-License-Identifier: GPL-3.0-or-later
"""Use the existing asset and HTMLKit adapters for published weekly menus."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from httpx import HTTPError
from nonebot import require

require("nonebot_plugin_htmlkit")

from nonebot_plugin_htmlkit import template_to_pic

from ironsbot.plugins.seer_data.image import (
    EquipImageGetter,
    MintmarkBodyImageGetter,
    PetBodyImageGetter,
    PetHeadImageGetter,
    SuitImageGetter,
)
from ironsbot.utils.image import to_data_uri
from ironsbot.weekly_content.commands import menu_entries
from ironsbot.weekly_content.detail_text import format_detail
from ironsbot.weekly_content.diff import present_field_changes
from ironsbot.weekly_content.index import PEAK_POOL_NEW_CONTENT_CATEGORIES
from ironsbot.weekly_content.pool import present_pool_changes

from ._common import TEMPLATES_PATH

if TYPE_CHECKING:
    from ironsbot.weekly_content.index import NewContentItem, NewContentSnapshot
    from ironsbot.weekly_content.menu import NewContentMenu


async def render_weekly_content(
    snapshot: NewContentSnapshot,
    menu: NewContentMenu,
    footer: str,
) -> bytes:
    entries = [
        entry for entry in menu_entries(menu).values() if entry.choice.is_visible
    ]
    limiter = asyncio.Semaphore(4)

    async def prepare(item: NewContentItem) -> str | None:
        async with limiter:
            try:
                return await asyncio.wait_for(_thumbnail(item), timeout=3.0)
            except (asyncio.TimeoutError, HTTPError, OSError, RuntimeError):
                return None

    items = tuple(
        entry.choice.action.item
        for entry in entries
        if entry.choice.action.item is not None
    )
    visual_ids = [(item.category, item.entity_id) for item in items]
    visuals = dict(
        zip(
            visual_ids,
            await asyncio.gather(*(prepare(item) for item in items)),
            strict=True,
        )
    )
    pools = {
        category: present_pool_changes(category, snapshot.items_for(category), {})
        for entry in entries
        if entry.choice.action.kind == "category"
        and (category := entry.choice.action.category)
        in PEAK_POOL_NEW_CONTENT_CATEGORIES
    }
    return await template_to_pic(
        template_path=TEMPLATES_PATH / "weekly_content",
        template_name="template.html.j2",
        templates={
            "title": menu.title,
            "version": snapshot.update_label,
            "entries": entries,
            "visuals": visuals,
            "pool_previews": pools,
            "footer": footer,
            "detail": format_detail,
            "changes": present_field_changes,
        },
        max_width=880,
        allow_refit=False,
    )


async def _thumbnail(item: NewContentItem) -> str | None:
    getter = {
        "pet": PetHeadImageGetter,
        "peak_pool": PetHeadImageGetter,
        "peak_expert_pool": PetHeadImageGetter,
        "peak_master_pool": PetHeadImageGetter,
        "pet_skin": PetBodyImageGetter,
        "mintmark": MintmarkBodyImageGetter,
        "suit": SuitImageGetter,
        "equip": EquipImageGetter,
    }.get(item.category)
    if getter is None:
        return None
    key = (
        item.payload.get("resource_id")
        if item.category == "pet_skin"
        else item.entity_id
    )
    if type(key) is not int or key <= 0:
        return None
    return to_data_uri(await getter.get_bytes(str(key)))
