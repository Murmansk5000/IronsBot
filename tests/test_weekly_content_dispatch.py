# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the registered command and temporary matcher without an actual bot."""

from __future__ import annotations

import sqlite3
from importlib import import_module
from itertools import count
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Adapter, Bot, GroupMessageEvent
from nonebot.adapters.onebot.v11.event import Reply
from nonebot.message import handle_event

if TYPE_CHECKING:
    from pathlib import Path
    from types import ModuleType

    from nonebug import App


def _publication(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.executescript(
            """
            CREATE TABLE new_content_release (
                id INTEGER, current_config_version TEXT, weekly_cycle TEXT,
                baseline_established INTEGER
            );
            INSERT INTO new_content_release VALUES (1, 'release-1', '2026-12-04', 1);
            CREATE TABLE new_content_item (
                category TEXT, entity_id INTEGER, name TEXT, sort_value INTEGER,
                payload_json TEXT, change_kind TEXT
            );
            INSERT INTO new_content_item VALUES
                ('pet', 101, '测试新精灵', 1, '{}', 'added'),
                ('pet', 102, '测试旧精灵', 2, '{}', 'modified'),
                ('skill', 201, '旧精灵新技能', 1,
                 '{"pets":[{"id":102, "name":"测试旧精灵"}]}', 'added'),
                ('skill', 202, '新精灵自带技能', 2,
                 '{"pets":[{"id":101, "name":"测试新精灵"}]}', 'added'),
                ('achievement', 301, '测试受限条目', 1, '{"point":0}', 'added');
            CREATE TABLE new_content_category_state (
                category TEXT, comparison_ready INTEGER, reason TEXT
            );
            INSERT INTO new_content_category_state VALUES
                ('pet', 1, 'ready'), ('skill', 1, 'ready'), ('achievement', 1, 'ready');
            CREATE TABLE seerapi_metadata (key TEXT, value TEXT);
            INSERT INTO seerapi_metadata VALUES
                ('update_cycle_start', '2020-01-01T00:00:00+08:00'),
                ('update_cycle_status', 'ready');
            """
        )


def _group_event(text: str, user: int, message_id: int) -> GroupMessageEvent:
    return GroupMessageEvent.model_validate(
        {
            "time": 1,
            "post_type": "message",
            "message_type": "group",
            "sub_type": "normal",
            "self_id": 123456789,
            "group_id": 123456,
            "user_id": user,
            "message_id": message_id,
            "message": text,
            "raw_message": text,
            "font": 0,
            "sender": {"user_id": user},
        }
    )


def _quote(
    event: GroupMessageEvent, anchor: int, *, sender: int = 123456789
) -> GroupMessageEvent:
    event.reply = Reply.model_validate(
        {
            "time": 1,
            "message_type": "group",
            "message_id": anchor,
            "real_id": anchor,
            "sender": {"user_id": sender},
            "message": "示例",
        }
    )
    return event


def _configure_weekly(path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    for plugin in (
        "ironsbot.plugins.seer_data",
        "ironsbot.plugins.headless_seer",
        "nonebot_plugin_htmlkit",
        "ironsbot.plugins.get_seer_info",
    ):
        assert nonebot.load_plugin(plugin) is not None, plugin
    weekly = import_module("ironsbot.plugins.get_seer_info.commands.new_content")
    _publication(path)
    monkeypatch.setattr(weekly.plugin_config, "weekly_content_local_path", path)
    monkeypatch.setattr(
        weekly.plugin_config, "weekly_content_expanded_categories", ["pet"]
    )
    monkeypatch.setattr(
        weekly.plugin_config,
        "weekly_content_group_categories",
        {123456: ["pet", "skill"]},
    )
    monkeypatch.setattr(
        weekly,
        "render_weekly_content",
        AsyncMock(side_effect=RuntimeError("test fallback")),
    )
    return weekly


@pytest.mark.asyncio
async def test_real_dispatch_keeps_menu_keys_and_session_owner(
    app: App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "weekly.sqlite"
    weekly = _configure_weekly(path, monkeypatch)
    receipts = count(1)
    send = AsyncMock(side_effect=lambda **_: {"message_id": next(receipts)})
    monkeypatch.setattr(Bot, "send", send)
    bot = Bot(Adapter(nonebot.get_driver()), "123456789")
    owner = 10001
    guest = 10002

    def last_message() -> str:
        return str(send.await_args_list[-1].kwargs["message"])

    with app.provider.context(
        {weekly._command.priority: [weekly._command, weekly._shared]}
    ):
        await handle_event(bot, _group_event("新增内容", owner, 1))
        root = last_message()
        assert "a1. 测试新精灵" in root
        assert "b1. 旧精灵新技能" in root
        assert all(
            hidden not in root for hidden in ("a2.", "新精灵自带技能", "测试受限条目")
        )

        calls = send.await_count
        for rejected in (
            _quote(_group_event("0", guest, 2), 1),
            _group_event("b1", guest, 20),
            _quote(_group_event("b1", guest, 21), 1, sender=guest),
            _quote(_group_event("b1", guest, 22), 1).model_copy(
                update={"group_id": 654321}
            ),
        ):
            await handle_event(bot, rejected)
        assert send.await_count == calls
        await handle_event(bot, _quote(_group_event("b1", guest, 23), 1))
        assert "旧精灵新技能" in last_message()

        await handle_event(bot, _group_event("b", owner, 3))
        focused = last_message()
        assert "2. 新精灵自带技能" in focused
        assert "0.【返回上级】" in focused
        calls = send.await_count
        await handle_event(bot, _quote(_group_event("b1", guest, 24), 1))
        assert send.await_count == calls
        await handle_event(bot, _quote(_group_event("2", guest, 25), calls))
        assert "新精灵自带技能" in last_message()

        await handle_event(bot, _group_event("2", owner, 4))
        assert "新精灵自带技能" in last_message()
        await handle_event(bot, _group_event("0", owner, 5))
        assert last_message() == root
        await handle_event(bot, _group_event("b1", owner, 6))
        assert "旧精灵新技能" in last_message()

        with sqlite3.connect(path) as db:
            db.execute(
                "UPDATE new_content_release SET current_config_version='release-2'"
            )
        await handle_event(bot, _group_event("b1", owner, 7))
        assert "数据已更新" in last_message()

        await handle_event(bot, _group_event("新增成就", owner, 8))
        assert "未开放" in last_message()

        await handle_event(bot, _group_event("新增技能", owner, 9))
        await handle_event(bot, _group_event("0", owner, 10))
        assert "已退出" in last_message()
        calls = send.await_count
        await handle_event(bot, _group_event("1", owner, 11))
        assert send.await_count == calls
