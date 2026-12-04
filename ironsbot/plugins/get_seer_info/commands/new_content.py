# SPDX-License-Identifier: GPL-3.0-or-later
"""Serve published weekly content through the existing OneBot query plugin."""

from nonebot import logger
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent, MessageSegment
from nonebot.matcher import Matcher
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
    NewContentCategory,
    NewContentIndex,
    NewContentIndexRepositoryError,
    NewContentIndexUnavailableError,
    NewContentItem,
    NewContentService,
    NewContentSnapshot,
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
from ..render.weekly_content import render_weekly_content


class _Repository:
    def load(self) -> NewContentIndex:
        path = plugin_config.weekly_content_local_path
        if path is None:
            engine = db_manager.get_engine("seerapi")
            if engine is None:
                raise NewContentIndexRepositoryError
            with Session(engine) as session:
                return load_new_content_index(session)

        engine = create_engine(f"sqlite:///{path.resolve().as_uri()}?mode=ro&uri=true")
        try:
            with Session(engine) as session:
                return load_new_content_index(session)
        finally:
            engine.dispose()


_service = NewContentService(_Repository())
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
                await matcher.send(_detail(action.item))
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
