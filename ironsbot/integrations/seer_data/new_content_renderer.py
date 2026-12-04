# SPDX-License-Identifier: GPL-3.0-or-later
"""Materialize and render a prepared release-level new-content menu."""

from __future__ import annotations

import asyncio
import io
from dataclasses import replace
from typing import TYPE_CHECKING, cast

from PIL import Image, ImageOps

from ironsbot.services.seer.data import PublishedDataIncompleteError
from ironsbot.services.seer.images import (
    ImageSourceError,
    SeerImageSource,
    to_data_uri,
)
from ironsbot.services.seer.new_content import (
    CATEGORY_NAMES,
    PEAK_POOL_NEW_CONTENT_CATEGORIES,
    NewContentCategory,
    NewContentItem,
    NewContentSnapshot,
    NewContentSnapshotChangedError,
    format_new_content_category_count,
    new_content_category_preview_items,
    new_content_root_category_items,
)
from ironsbot.services.seer.new_content_diff import (
    compared_text_values,
    present_field_changes,
    without_compared_skill_text,
)
from ironsbot.services.seer.new_content_text import (
    plain_weekly_skill,
    plain_weekly_text,
)
from ironsbot.services.seer.render_paths import PET_INFO_IMAGES_PATH
from ironsbot.services.seer.rendering.cache_key import render_request_cache_key
from ironsbot.services.seer.rendering.new_content import (
    NewContentMenuItem,
    present_new_content_menu,
    render_new_content_document,
)
from ironsbot.services.seer.rendering.new_content_pool_changes import (
    PoolChangePreview,
    present_pool_changes,
)

from .new_content_details import SKILL_CATEGORY_ATTRIBUTE
from .new_content_snapshot import (
    NewContentAssetRequest,
    NewContentPreparedItem,
    NewContentSnapshotBuilder,
)

if TYPE_CHECKING:
    from ironsbot.services.seer.autocard import AutocardService
    from ironsbot.services.seer.data import SeerDataReader
    from ironsbot.services.seer.render_cache import RenderCache
    from ironsbot.services.seer.rendering import HtmlTemplateRenderer


async def render_new_content_menu(  # noqa: PLR0913
    cache: RenderCache,
    data: SeerDataReader,
    images: SeerImageSource,
    autocard: AutocardService,
    render_html: HtmlTemplateRenderer,
    snapshot: NewContentSnapshot,
    display_categories: tuple[NewContentCategory, ...],
    focused_category: NewContentCategory | None,
    menu_title: str = "新增内容",
    expanded_categories: frozenset[NewContentCategory] = frozenset(),
    auto_expand_max_items: int = 5,
    navigation_label: str = "退出",
    *,
    detail_item: NewContentItem | None = None,
) -> bytes:
    """Render a release menu after all database state is frozen in a snapshot."""

    request_key = _cache_key(
        snapshot,
        display_categories,
        focused_category,
        menu_title,
        expanded_categories,
        auto_expand_max_items,
    )
    request_key += f":navigation={navigation_label}"
    request_key += _skill_detail_cache_suffix(snapshot, detail_item)
    cache_entry = cache.entry("new_content", request_key)
    if cached := cache_entry.get():
        return cached

    # All ORM and domain-service reads complete before the first await below.
    expanded: frozenset[NewContentCategory] = frozenset(
        category
        for category in display_categories
        if auto_expand_max_items > 0
        and category in expanded_categories
        and category not in PEAK_POOL_NEW_CONTENT_CATEGORIES
    )
    builder = NewContentSnapshotBuilder(data, autocard)
    preview_items = {
        category: new_content_category_preview_items(
            snapshot,
            category,
            auto_expand_max_items,
        )
        for category in expanded
    }
    items = (
        (detail_item,)
        if detail_item is not None
        else tuple(
            item
            for category in display_categories
            if focused_category is not None or category in expanded
            for item in (
                snapshot.items_for(category)
                if focused_category is not None
                else preview_items[category]
            )
        )
    )
    prepared_items = tuple(
        builder.prepare_item(
            item, preview=focused_category is None and detail_item is None
        )
        for item in items
    )
    incomplete = next(
        (prepared for prepared in prepared_items if not prepared.details.complete),
        None,
    )
    if incomplete is not None:
        raise PublishedDataIncompleteError(
            f"new_content_{incomplete.item.category}",
            entity_id=incomplete.item.entity_id,
        )
    visuals, (pool_previews, pool_images_complete) = await asyncio.gather(
        asyncio.gather(
            *(
                _item_visuals(images, prepared, preview=focused_category is None)
                for prepared in prepared_items
            )
        ),
        _pool_change_previews(
            images,
            snapshot,
            tuple(
                category
                for category in display_categories
                if auto_expand_max_items > 0 and category in expanded_categories
            ),
            focused_category,
        ),
    )
    rows = (
        [_content_row("", prepared_items[0])]
        if detail_item is not None
        else _initial_rows(
            snapshot,
            display_categories,
            prepared_items,
            focused_category,
            expanded,
            pool_previews,
        )
    )

    cacheable = (
        all(prepared.details.complete for prepared in prepared_items)
        and pool_images_complete
    )
    prepared_by_key = {
        (prepared.item.category, prepared.item.entity_id): (prepared, visual)
        for prepared, visual in zip(prepared_items, visuals, strict=True)
    }
    for index, row in enumerate(rows):
        if row.entity_key is None or row.entity_key not in prepared_by_key:
            continue
        prepared, visual = prepared_by_key[row.entity_key]
        image, type_icon = visual
        rows[index] = replace(
            rows[index],
            image=image,
            type_icon=type_icon,
            image_notice=(
                "官方图片暂未上线"
                if prepared.asset is not None
                and image is None
                and rows[index].image_layout == "square"
                else ""
            ),
        )
        if prepared.asset is not None and prepared.asset.required and image is None:
            cacheable = False
        if prepared.details.type_id is not None and type_icon is None:
            cacheable = False

    skill_icons = await _load_skill_type_icons(images, prepared_items, visuals)
    if (
        any(
            prepared.details.skill is not None
            and prepared.details.skill["category_id"] == SKILL_CATEGORY_ATTRIBUTE
            for prepared in prepared_items
        )
        and not skill_icons["prop"]
    ):
        cacheable = False
    document = present_new_content_menu(
        snapshot.weekly_cycle,
        rows,
        skill_icons,
        f"{snapshot.update_label} · {menu_title}"
        if snapshot.update_label
        else menu_title,
        navigation_label=navigation_label,
    )
    result = await render_new_content_document(render_html, document)
    if cacheable:
        cache_entry.put(result)
    return result


def _skill_detail_cache_suffix(
    snapshot: NewContentSnapshot, item: NewContentItem | None
) -> str:
    if item is None:
        return ""
    if item.category != "skill" or item not in snapshot.items:
        raise NewContentSnapshotChangedError
    return f":skill_detail={item.entity_id}"


def _cache_key(  # noqa: PLR0913
    snapshot: NewContentSnapshot,
    display_categories: tuple[NewContentCategory, ...],
    focused_category: NewContentCategory | None,
    menu_title: str,
    expanded_categories: frozenset[NewContentCategory],
    auto_expand_max_items: int,
) -> str:
    return render_request_cache_key(
        "new_content_revision_v8_skill_cards",
        (
            snapshot,
            display_categories,
            focused_category,
            menu_title,
            tuple(sorted(expanded_categories)),
            auto_expand_max_items,
        ),
    )


def _initial_rows(  # noqa: PLR0913 - the render inputs remain explicit
    snapshot: NewContentSnapshot,
    display_categories: tuple[NewContentCategory, ...],
    prepared_items: tuple[NewContentPreparedItem, ...],
    focused_category: NewContentCategory | None,
    expanded_categories: frozenset[NewContentCategory],
    pool_previews: dict[NewContentCategory, PoolChangePreview],
) -> list[NewContentMenuItem]:
    if focused_category is not None:
        return [
            _content_row(str(index), prepared)
            for index, prepared in enumerate(prepared_items, start=1)
        ]
    rows: list[NewContentMenuItem] = []
    prepared_by_category = {
        category: [item for item in prepared_items if item.item.category == category]
        for category in display_categories
    }
    for index, category in enumerate(display_categories):
        code = chr(ord("a") + index)
        rows.append(
            NewContentMenuItem(
                code=code,
                name=CATEGORY_NAMES[category],
                description=format_new_content_category_count(
                    new_content_root_category_items(snapshot, category)
                ),
                metadata="",
                side_title="",
                side_description="",
                stats=(),
                stats_layout="inline",
                stats_total="",
                type_name="",
                gender_name="",
                type_icon=None,
                gender_icon=None,
                image_layout="square",
                image_notice="",
                is_category=True,
                expanded=category in expanded_categories,
                image=None,
                skill=None,
                friend_skill=None,
                pool_preview=pool_previews.get(category),
            )
        )
        if category in expanded_categories:
            rows.extend(
                _content_row(f"{code}{item_index}", prepared, preview=True)
                for item_index, prepared in enumerate(
                    prepared_by_category[category], start=1
                )
            )
    return rows


def _content_row(
    code: str, prepared: NewContentPreparedItem, *, preview: bool = False
) -> NewContentMenuItem:
    details = prepared.details
    diffs, notice = present_field_changes(prepared.item)
    compared = compared_text_values(prepared.item)
    description = plain_weekly_text(details.description)
    side_description = plain_weekly_text(details.side_description)
    if side_description.strip() in compared:
        side_description = ""
    row = NewContentMenuItem(
        code=code,
        name=prepared.item.name,
        description="" if description.strip() in compared else description,
        metadata=details.metadata,
        side_title=details.side_title if side_description else "",
        side_description=side_description,
        stats=details.stats,
        stats_layout=details.stats_layout,
        stats_total=details.stats_total,
        type_name=details.type_name,
        gender_name=details.gender_name,
        type_icon=None,
        gender_icon=_gender_icon_data_uri(details.gender_id),
        image_layout=(
            prepared.asset.layout if prepared.asset is not None else "square"
        ),
        image_notice="",
        is_category=False,
        expanded=False,
        image=None,
        skill=without_compared_skill_text(plain_weekly_skill(details.skill), compared),
        friend_skill=without_compared_skill_text(
            plain_weekly_skill(details.friend_skill), compared
        ),
        entity_key=(prepared.item.category, prepared.item.entity_id),
        diff_fields=diffs,
        diff_notice=notice,
        preview=preview,
        change_label="修改" if prepared.item.change_kind == "modified" else "新增",
        related_pets=details.related_pets,
    )
    if preview:
        return replace(
            row,
            description="",
            metadata="",
            side_title="",
            side_description="",
            stats=(),
            stats_total="",
            skill=None,
            friend_skill=None,
            diff_fields=(),
            diff_notice="",
        )
    return row


async def _pool_change_images(
    images: SeerImageSource,
    items: tuple[NewContentItem, ...],
) -> dict[tuple[NewContentCategory, int], str | None]:
    results = await asyncio.gather(
        *(_pool_change_image(images, item) for item in items)
    )
    return {
        (item.category, item.entity_id): image
        for item, image in zip(items, results, strict=True)
    }


async def _pool_change_previews(
    images: SeerImageSource,
    snapshot: NewContentSnapshot,
    display_categories: tuple[NewContentCategory, ...],
    focused_category: NewContentCategory | None,
) -> tuple[dict[NewContentCategory, PoolChangePreview], bool]:
    if focused_category is not None:
        return {}, True
    pool_categories = cast(
        "tuple[NewContentCategory, ...]",
        tuple(
            category
            for category in display_categories
            if category in PEAK_POOL_NEW_CONTENT_CATEGORIES
        ),
    )
    pool_items = tuple(
        item for category in pool_categories for item in snapshot.items_for(category)
    )
    loaded_images = await _pool_change_images(images, pool_items)
    previews: dict[NewContentCategory, PoolChangePreview] = {}
    for category in pool_categories:
        previews[category] = present_pool_changes(
            category,
            snapshot.items_for(category),
            loaded_images,
        )
    return previews, all(image is not None for image in loaded_images.values())


async def _pool_change_image(
    images: SeerImageSource,
    item: NewContentItem,
) -> str | None:
    try:
        return _fitted_image(
            await images.fetch("pet_head", str(item.entity_id), fallback=False),
            (42, 42),
        )
    except (ImageSourceError, RuntimeError, TypeError, ValueError, OSError):
        return None


async def _item_visuals(
    images: SeerImageSource,
    prepared: NewContentPreparedItem,
    *,
    preview: bool = False,
) -> tuple[str | None, str | None]:
    image, type_icon = await asyncio.gather(
        _asset_data_uri(images, prepared.asset, preview=preview),
        _type_icon(images, prepared.details.type_id),
    )
    return image, type_icon


async def _asset_data_uri(
    images: SeerImageSource,
    request: NewContentAssetRequest | None,
    *,
    preview: bool = False,
) -> str | None:
    if request is None:
        return None
    try:
        if request.kind and request.key:
            size = (74, 102) if request.layout == "portrait" else (102, 102)
            if preview:
                size = (28, 40) if request.layout == "portrait" else (40, 40)
            return _fitted_image(
                await images.fetch(request.kind, request.key, fallback=False),  # type: ignore[arg-type]
                size,
            )
    except (ImageSourceError, RuntimeError, TypeError, ValueError, OSError):
        return None
    return None


def _fitted_image(raw: bytes, size: tuple[int, int]) -> str:
    # Fit before HTML layout: the native renderer does not implement object-fit.
    with Image.open(io.BytesIO(raw)) as image:
        fitted = ImageOps.pad(
            image.convert("RGBA"),
            size,
            method=Image.Resampling.LANCZOS,
            color=(0, 0, 0, 0),
        )
    output = io.BytesIO()
    fitted.save(output, format="PNG")
    return to_data_uri(output.getvalue())


async def _type_icon(
    images: SeerImageSource,
    type_id: int | str | None,
) -> str | None:
    if type_id is None:
        return None
    try:
        return to_data_uri(
            await images.fetch("element_type", str(type_id), fallback=False)  # type: ignore[arg-type]
        )
    except ImageSourceError:
        return None


async def _load_skill_type_icons(
    images: SeerImageSource,
    prepared_items: tuple[NewContentPreparedItem, ...],
    visuals: list[tuple[str | None, str | None]],
) -> dict[int | str, str]:
    """Build the icon map expected by the shared pet skill-card macro."""

    type_icons: dict[int | str, str] = {"prop": ""}
    has_attribute_skill = False
    for prepared, (_image, type_icon) in zip(prepared_items, visuals, strict=True):
        skill = prepared.details.skill
        if skill is None:
            continue
        type_icons[skill["type_id"]] = type_icon or ""
        has_attribute_skill |= skill["category_id"] == SKILL_CATEGORY_ATTRIBUTE
    if has_attribute_skill:
        type_icons["prop"] = await _type_icon(images, "prop") or ""
    return type_icons


def _gender_icon_data_uri(gender_id: int | None) -> str | None:
    if gender_id is None:
        return None
    icon_path = PET_INFO_IMAGES_PATH / f"{gender_id}.png"
    if not icon_path.exists():
        icon_path = PET_INFO_IMAGES_PATH / "0.png"
    return to_data_uri(icon_path.read_bytes())
