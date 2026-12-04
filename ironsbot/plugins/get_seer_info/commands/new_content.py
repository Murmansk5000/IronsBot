# SPDX-License-Identifier: GPL-3.0-or-later
"""Serve published weekly content through the existing OneBot query plugin."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from nonebot import logger
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent, MessageSegment
from nonebot.matcher import Matcher
from seerapi_models import PetORM
from sqlmodel import Session, create_engine

from ironsbot.plugins.db_sync.manager import db_manager
from ironsbot.utils.matcher import (
    enter_prompt_loop,
    prompt_session_manager,
    reject_with_rule,
)
from ironsbot.utils.rule import no_reply
from ironsbot.weekly_content.commands import (
    REQUESTED_CATEGORIES,
    format_menu,
    menu_entries,
)
from ironsbot.weekly_content.detail_text import format_detail
from ironsbot.weekly_content.diff import present_field_changes
from ironsbot.weekly_content.index import (
    NEW_CONTENT_CATEGORIES,
    PEAK_POOL_NEW_CONTENT_CATEGORIES,
    NewContentCategory,
    NewContentIndex,
    NewContentIndexRepositoryError,
    NewContentIndexUnavailableError,
    NewContentItem,
    NewContentService,
    NewContentSnapshot,
    NewContentSnapshotChangedError,
    new_content_unavailable_message,
)
from ironsbot.weekly_content.menu import (
    NewContentMenuLayout,
    build_new_content_menu,
    focus_new_content_category,
    plan_new_content_menu,
)
from ironsbot.weekly_content.repository import load_new_content_index

from ..config import plugin_config
from ..group import matcher_group
from ..render.pet_info import render_pet_info
from ..render.weekly_content import render_weekly_content


@dataclass(frozen=True)
class _SessionIndex:
    session: Session

    def load(self) -> NewContentIndex:
        return load_new_content_index(self.session)


class _Repository:
    def load(self) -> NewContentIndex:
        with self.session() as session:
            return load_new_content_index(session)

    @contextmanager
    def session(self) -> Iterator[Session]:
        path = plugin_config.weekly_content_local_path
        if path is None:
            engine = db_manager.get_engine("seerapi")
            if engine is None:
                raise NewContentIndexRepositoryError
            with Session(engine) as session:
                yield session
            return

        engine = create_engine(f"sqlite:///{path.resolve().as_uri()}?mode=ro&uri=true")
        try:
            with Session(engine) as session:
                yield session
        finally:
            engine.dispose()


_repository = _Repository()
_service = NewContentService(_repository)
_command = matcher_group.on_fullmatch(tuple(REQUESTED_CATEGORIES), rule=no_reply())


def _available(event: MessageEvent) -> tuple[NewContentCategory, ...]:
    if isinstance(event, GroupMessageEvent):
        allowed = plugin_config.weekly_content_group_categories.get(event.group_id)
        if allowed is not None:
            return tuple(
                category for category in NEW_CONTENT_CATEGORIES if category in allowed
            )
    return NEW_CONTENT_CATEGORIES


async def _display(
    matcher: Matcher,
    snapshot: NewContentSnapshot,
    layout: NewContentMenuLayout,
    *,
    can_return: bool,
) -> None:
    menu = build_new_content_menu(snapshot, layout)
    entries = menu_entries(menu)
    footer = "0.【返回上级】" if can_return else "0.【退出】"
    try:
        image = await render_weekly_content(snapshot, menu, footer)
    except Exception as error:  # noqa: BLE001 - HTMLKit has no common render error.
        logger.warning(f"周更菜单出图失败：{type(error).__name__}")
        await matcher.send(format_menu(menu, entries, footer))
    else:
        await matcher.send(MessageSegment.image(image))


@_command.handle()
async def weekly_content(matcher: Matcher, event: MessageEvent) -> None:
    try:
        snapshot = _service.snapshot()
    except NewContentIndexUnavailableError:
        await matcher.finish(new_content_unavailable_message())
    requested = REQUESTED_CATEGORIES[event.get_plaintext().strip()]
    start = plan_new_content_menu(
        snapshot,
        _available(event),
        requested,
        expanded_categories=frozenset(plugin_config.weekly_content_expanded_categories),
        preview_max_items=plugin_config.weekly_content_preview_max_items,
    )
    if isinstance(start, str):
        await matcher.finish(start)

    await _open_selection(matcher, event, snapshot, start)


async def _open_selection(
    matcher: Matcher,
    event: MessageEvent,
    snapshot: NewContentSnapshot,
    start: NewContentMenuLayout,
) -> None:
    root = start if start.focused_category is None else None
    layout = start
    owner = event.get_session_id()
    version = prompt_session_manager.acquire(owner)

    def accepts(message: Event) -> bool:
        if not isinstance(message, MessageEvent) or message.get_session_id() != owner:
            return False
        key = message.get_plaintext().strip().lower()
        return key == "0" or key in menu_entries(
            build_new_content_menu(snapshot, layout)
        )

    rule = prompt_session_manager.make_rule(owner, version, accepts)

    async def choose(matcher: Matcher, event: MessageEvent) -> None:
        nonlocal layout
        if not _still_current(snapshot):
            await matcher.finish("数据已更新或暂不可用，请重新发送指令查看。")

        key = event.get_plaintext().strip().lower()
        if key == "0":
            if root is None or layout.focused_category is None:
                await matcher.finish("已退出新增内容查询。")
            layout = root
            await _display(matcher, snapshot, layout, can_return=False)
        else:
            entry = menu_entries(build_new_content_menu(snapshot, layout))[key]
            action = entry.choice.action
            if action.category not in _available(event):
                await matcher.finish("当前群未开放此新增内容分类。")
            if action.kind == "category":
                layout = focus_new_content_category(root or start, action.category)
                await _display(matcher, snapshot, layout, can_return=root is not None)
            elif action.item is not None:
                await _send_detail(matcher, snapshot, action.item)
        await reject_with_rule(matcher, rule)

    await _display(matcher, snapshot, layout, can_return=False)
    await enter_prompt_loop(matcher, [choose], rule)


def _still_current(snapshot: NewContentSnapshot) -> bool:
    try:
        return _service.snapshot() == snapshot
    except NewContentIndexUnavailableError:
        return False


def _detail(item: NewContentItem) -> str:
    fields, notice = present_field_changes(item)
    lines = [format_detail(item)]
    if notice:
        lines.append(notice)
    for field in fields:
        old = "".join(x.text for x in field.fragments if x.kind != "insert")
        new = "".join(x.text for x in field.fragments if x.kind != "delete")
        lines.append(f"{field.label}：{old} → {new}")
    return "\n".join(lines)


async def _send_detail(
    matcher: Matcher, snapshot: NewContentSnapshot, item: NewContentItem
) -> None:
    text = _detail(item)
    if item.category not in {"pet", *PEAK_POOL_NEW_CONTENT_CATEGORIES}:
        await matcher.send(text)
        return
    try:
        image = await asyncio.wait_for(
            _pet_card(snapshot, item.entity_id), timeout=12.0
        )
    except (NewContentIndexUnavailableError, NewContentSnapshotChangedError):
        await matcher.finish("数据已更新或暂不可用，请重新发送指令查看。")
    except Exception as error:  # noqa: BLE001 - HTMLKit has no common render error.
        logger.warning(f"周更精灵详情图生成失败：{type(error).__name__}")
        image = None
    if image is not None:
        await matcher.send(MessageSegment.image(image))
    if image is None or item.category != "pet" or item.change_kind == "modified":
        await matcher.send(text)


async def _pet_card(snapshot: NewContentSnapshot, pet_id: int) -> bytes | None:
    with _repository.session() as session:
        NewContentService(_SessionIndex(session)).require_snapshot(snapshot)
        pet = session.get(PetORM, pet_id)
        if pet is None:
            return None
        return await render_pet_info(pet, use_cache=False)
