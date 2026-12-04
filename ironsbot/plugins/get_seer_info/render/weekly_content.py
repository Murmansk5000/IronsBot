# SPDX-License-Identifier: GPL-3.0-or-later
"""Use the existing asset and HTMLKit adapters for published weekly menus."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import TYPE_CHECKING

from httpx import HTTPError
from nonebot import require

require("nonebot_plugin_htmlkit")

from nonebot_plugin_htmlkit import template_to_pic

from ironsbot.plugins.http_client import get_http_origin_client
from ironsbot.plugins.seer_data.image import (
    EquipImageGetter,
    MintmarkBodyImageGetter,
    PetBodyImageGetter,
    PetHeadImageGetter,
    SuitImageGetter,
)
from ironsbot.utils.image import to_data_uri
from ironsbot.weekly_content.assets import thumbnail_key
from ironsbot.weekly_content.commands import menu_entries
from ironsbot.weekly_content.detail_text import format_detail
from ironsbot.weekly_content.diff import present_field_changes
from ironsbot.weekly_content.index import PEAK_POOL_NEW_CONTENT_CATEGORIES
from ironsbot.weekly_content.pool import present_pool_changes

from ._common import TEMPLATES_PATH

if TYPE_CHECKING:
    from ironsbot.weekly_content.assets import PinnedThumbnail
    from ironsbot.weekly_content.index import (
        NewContentCategory,
        NewContentItem,
        NewContentSnapshot,
    )
    from ironsbot.weekly_content.menu import NewContentMenu


async def render_weekly_content(
    snapshot: NewContentSnapshot,
    menu: NewContentMenu,
    footer: str,
    *,
    thumbnails: dict[tuple[str, str], PinnedThumbnail] | None = None,
) -> bytes:
    entries = [
        entry for entry in menu_entries(menu).values() if entry.choice.is_visible
    ]
    limiter = asyncio.Semaphore(4)

    visuals: dict[tuple[NewContentCategory, int], str | None] = {}

    async def prepare(item: NewContentItem) -> None:
        async with limiter:
            try:
                image = await asyncio.wait_for(
                    _thumbnail(item, thumbnails), timeout=3.0
                )
            except (asyncio.TimeoutError, HTTPError, OSError, RuntimeError):
                return
            visuals[item.category, item.entity_id] = image

    items = weekly_thumbnail_items(snapshot, menu)
    # Keep completed thumbnails if the page exhausts its asset budget.
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(
            asyncio.gather(*(prepare(item) for item in items)), timeout=6.0
        )
    pools = {
        category: present_pool_changes(category, snapshot.items_for(category), visuals)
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


def weekly_thumbnail_items(
    snapshot: NewContentSnapshot,
    menu: NewContentMenu,
) -> tuple[NewContentItem, ...]:
    items = [
        entry.choice.action.item
        for entry in menu_entries(menu).values()
        if entry.choice.is_visible and entry.choice.action.item is not None
    ]
    for choice in menu.choices:
        action = choice.action
        if (
            choice.is_visible
            and action.kind == "category"
            and action.category in PEAK_POOL_NEW_CONTENT_CATEGORIES
        ):
            items.extend(snapshot.items_for(action.category))
    return tuple(item for item in items if thumbnail_key(item) is not None)


async def _thumbnail(
    item: NewContentItem,
    thumbnails: dict[tuple[str, str], PinnedThumbnail] | None,
) -> str | None:
    if thumbnails is not None:
        key = thumbnail_key(item)
        pinned = thumbnails.get(key) if key is not None else None
        return await _pinned_thumbnail(pinned) if pinned is not None else None

    getter = {
        "pet": PetHeadImageGetter,
        "peak_pool": PetHeadImageGetter,
        "peak_expert_pool": PetHeadImageGetter,
        "peak_master_pool": PetHeadImageGetter,
        "pet_skin": PetBodyImageGetter,
        "mintmark": MintmarkBodyImageGetter,
        "suit": SuitImageGetter,
        "equip": EquipImageGetter,
        "mount": EquipImageGetter,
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


async def _pinned_thumbnail(pinned: PinnedThumbnail) -> str | None:
    max_size = 4 * 1024 * 1024
    data = bytearray()
    async with get_http_origin_client().stream(
        "GET", pinned.url, follow_redirects=False
    ) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > max_size:
                return None
            data.extend(chunk)
    raw = bytes(data)
    return to_data_uri(raw) if pinned.matches(raw) else None
