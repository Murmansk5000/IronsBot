from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from ironsbot.core.feature_policy import FeatureService
from ironsbot.core.message_input import MessageInputContext
from ironsbot.core.outbound import (
    BinaryImagePart,
    OutboundMessage,
    SendResult,
    TextPart,
)
from ironsbot.core.platform import (
    ActorRef,
    ConversationRef,
    IncomingMessageRef,
    Platform,
)
from ironsbot.services import portable_new_content_commands
from ironsbot.services.portable_new_content_commands import (
    build_portable_new_content_operations,
)
from ironsbot.services.portable_query_sessions import PortableQuerySessions
from ironsbot.services.portable_reply import (
    PortableReply,
    deliver_portable_reply,
    slow_operation_reply,
)
from ironsbot.services.seer.new_content import (
    NewContentCategory,
    NewContentCategoryState,
    NewContentItem,
    NewContentSnapshot,
    NewContentSnapshotChangedError,
    NewContentWeekExpiredError,
)
from ironsbot.services.seer.new_content_details import (
    format_new_content_revision_detail,
    format_new_content_skill_detail,
)
from ironsbot.services.seer.query_result import QueryReply
from ironsbot.services.seer.render_pipeline import (
    RenderFailureError,
    RenderRequest,
    RenderResult,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from ironsbot.services.seer.resources import SeerQueryResources


class _DataQueries:
    def __init__(self, snapshot: NewContentSnapshot) -> None:
        self.snapshot = snapshot

    def new_content_snapshot(self) -> NewContentSnapshot:
        return self.snapshot


class _Details:
    async def select(
        self,
        _snapshot: NewContentSnapshot,
        item: NewContentItem,
        **_kwargs: object,
    ) -> QueryReply | str:
        if item.category == "skill":
            return format_new_content_skill_detail(item)
        if item.category == "pet":
            return QueryReply(
                text=f"精灵详情:{item.entity_id}",
                image=b"detail-image" if item.change_kind == "modified" else None,
            )
        return f"成就详情:{item.entity_id}"


class _AutocardMedia:
    async def outbound(self, *_args: object, **_kwargs: object) -> OutboundMessage:
        raise AssertionError


class _MenuRenderer:
    def __init__(self, *, changed: bool = False, expired: bool = False) -> None:
        self.changed = changed
        self.expired = expired
        self.details: list[NewContentItem] = []
        self.skill_gate: asyncio.Event | None = None
        self.calls: list[
            tuple[tuple[NewContentCategory, ...], NewContentCategory | None]
        ] = []

    async def __call__(  # noqa: PLR0913
        self,
        snapshot: NewContentSnapshot,
        display_categories: tuple[NewContentCategory, ...],
        focused_category: NewContentCategory | None,
        menu_title: str,
        expanded_categories: frozenset[NewContentCategory],
        auto_expand_max_items: int,
        navigation_label: str = "退出",
        *,
        detail_item: NewContentItem | None = None,
    ) -> bytes:
        del snapshot, expanded_categories, auto_expand_max_items
        if detail_item is not None:
            assert menu_title == "技能详情"
            assert not navigation_label
            self.details.append(detail_item)
            return b"rendered-skill"
        assert menu_title == "新增内容"
        assert navigation_label in {"退出", "返回上级"}
        self.calls.append((display_categories, focused_category))
        if self.expired:
            raise NewContentWeekExpiredError
        if self.changed:
            raise NewContentSnapshotChangedError
        if focused_category == "skill" and self.skill_gate is not None:
            await self.skill_gate.wait()
        return b"rendered-menu"


class _FailedMenuRenderer(_MenuRenderer):
    async def __call__(self, *_args: object, **_kwargs: object) -> bytes:
        raise RenderFailureError(
            RenderResult(
                RenderRequest("new_content"), None, "failed", "prepare", "TimeoutError"
            )
        )


def _snapshot() -> NewContentSnapshot:
    return NewContentSnapshot(
        baseline_established=True,
        config_version="20260911",
        weekly_cycle="2026-09-11",
        source_weekly_cycle="2026-09-11",
        items=(
            NewContentItem("pet", 4927, "超级噗纽", 4927, {}),
            NewContentItem(
                "achievement",
                6171016,
                "深海之泪",
                6171016,
                {"point": 10},
            ),
        ),
        category_states=(
            NewContentCategoryState(
                "pet",
                comparison_ready=True,
                reason="comparable",
            ),
            NewContentCategoryState(
                "achievement",
                comparison_ready=True,
                reason="comparable",
            ),
        ),
    )


def _weekly_skill_snapshot() -> NewContentSnapshot:
    snapshot = _snapshot()
    return replace(
        snapshot,
        items=(
            *snapshot.items,
            NewContentItem(
                "skill",
                123,
                "示例技能",
                123,
                {"info": "示例效果", "pets": [{"id": 88, "name": "示例精灵"}]},
            ),
        ),
        category_states=(
            *snapshot.category_states,
            NewContentCategoryState(
                "skill", comparison_ready=True, reason="comparable"
            ),
        ),
    )


def _context(text: str = "新增内容") -> MessageInputContext:
    actor = ActorRef(Platform.QQ_OFFICIAL, "opaque-user")
    return MessageInputContext(
        IncomingMessageRef(
            platform=Platform.QQ_OFFICIAL,
            actor=actor,
            conversation=ConversationRef(Platform.QQ_OFFICIAL, "private", actor.id),
            message_id="message-id",
            text=text,
        ),
        mentions_bot=False,
    )


def _features(*features: str) -> FeatureService:
    return FeatureService(
        group_features={},
        actor_features={_context().message.actor: frozenset(features)},
        superusers=frozenset(),
    )


def _resources(
    snapshot: NewContentSnapshot,
    renderer: _MenuRenderer | None = None,
) -> SeerQueryResources:
    return cast(
        "SeerQueryResources",
        SimpleNamespace(
            data_queries=_DataQueries(snapshot),
            new_content_details=_Details(),
            autocard_media=_AutocardMedia(),
            new_content_menu=renderer or _MenuRenderer(),
        ),
    )


def _text(message: OutboundMessage | None) -> str:
    assert message is not None
    return "".join(part.text for part in message.parts if isinstance(part, TextPart))


@pytest.mark.asyncio
async def test_selected_weekly_skill_offers_single_image_and_text_fallback() -> None:
    sessions = PortableQuerySessions()
    snapshot = _weekly_skill_snapshot()
    renderer = _MenuRenderer()
    operations = build_portable_new_content_operations(
        _resources(snapshot, renderer), sessions, _features("seer_data", "seer_pet")
    )
    context = _context("新增技能")
    await operations["seer.data.new_skill"]("新增技能", context)

    result = await sessions.select("1", context, allow_deferred=True)

    assert isinstance(result, PortableReply)
    assert renderer.details == [snapshot.items[-1]]
    assert result.message.parts == (BinaryImagePart(b"rendered-skill", "image/png"),)
    assert "示例效果" in _text(result.initial_media_fallback)
    assert "示例精灵" in _text(result.initial_media_fallback)


@pytest.mark.asyncio
async def test_selected_weekly_skill_returns_text_when_rendering_fails() -> None:
    sessions = PortableQuerySessions()
    operations = build_portable_new_content_operations(
        _resources(_weekly_skill_snapshot(), _FailedMenuRenderer()),
        sessions,
        _features("seer_data", "seer_pet"),
    )
    context = _context("新增技能")
    await operations["seer.data.new_skill"]("新增技能", context)
    result = await sessions.select("1", context)
    assert "示例效果" in _text(result)
    assert "示例精灵" in _text(result)


@pytest.mark.asyncio
async def test_slow_direct_skill_acknowledges_before_new_root_supersedes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer = _MenuRenderer()
    release_skill = renderer.skill_gate = asyncio.Event()
    acknowledged = asyncio.Event()

    async def fast_advisory(
        operation: Awaitable[OutboundMessage | str], *, delay_seconds: float
    ) -> PortableReply:
        assert (
            delay_seconds == portable_new_content_commands.WEEKLY_SKILL_PROGRESS_SECONDS
        )
        return await slow_operation_reply(operation, delay_seconds=0)

    monkeypatch.setattr(
        portable_new_content_commands, "slow_operation_reply", fast_advisory
    )
    sessions = PortableQuerySessions()
    context = _context("新增技能")
    operations = build_portable_new_content_operations(
        _resources(_weekly_skill_snapshot(), renderer),
        sessions,
        _features("seer_data", "seer_pet"),
    )
    send_attempts: list[OutboundMessage] = []

    async def send(message: OutboundMessage) -> SendResult:
        send_attempts.append(message)
        acknowledged.set()
        return SendResult(delivered=True, message_id="reply")

    first = await sessions.interactions.execute(
        operations["seer.data.new_skill"], "新增技能", context
    )
    assert isinstance(first, PortableReply)
    assert first.initial_is_advisory

    async def deliver_first() -> bool:
        try:
            return await deliver_portable_reply(first, send)
        except asyncio.CancelledError:
            return False

    async with asyncio.TaskGroup() as tasks:
        first_task = tasks.create_task(deliver_first())
        await asyncio.wait_for(acknowledged.wait(), timeout=1)
        root_context = replace(
            context, message=replace(context.message, message_id="root")
        )
        root = await sessions.interactions.execute(
            operations["seer.data.new_content"], "新增内容", root_context
        )
        assert isinstance(root, PortableReply)
        assert await deliver_portable_reply(root, send)
        release_skill.set()

    assert not first_task.result()
    progress, menu = send_attempts
    assert "正在查询" in _text(progress)
    assert menu.parts == (BinaryImagePart(b"rendered-menu", "image/png"),)


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", [Platform.ONEBOT, Platform.QQ_OFFICIAL])
async def test_failed_weekly_image_keeps_same_menu_navigation(
    platform: Platform,
) -> None:
    sessions = PortableQuerySessions()
    original = _context()
    actor = ActorRef(platform, "fictional-user")
    context = replace(
        original,
        message=replace(
            original.message,
            platform=platform,
            actor=actor,
            conversation=ConversationRef(platform, "private", actor.id),
        ),
    )
    features = FeatureService(
        group_features={},
        actor_features={actor: frozenset({"seer_data", "seer_pet"})},
        superusers=frozenset(),
    )
    operations = build_portable_new_content_operations(
        _resources(_snapshot(), _FailedMenuRenderer()),
        sessions,
        features,
        preview_max_items=0,
    )
    root = cast(
        "OutboundMessage",
        await operations["seer.data.new_content"]("更新内容", context),
    )
    assert "文字菜单" in _text(root)
    assert "a. ▶ 新增精灵" in _text(root)
    assert "0.【退出】" in _text(root)
    category = await sessions.select("a", context)
    assert "超级噗纽" in _text(category)
    assert "0.【返回上级】" in _text(category)
    detail = await sessions.select("1", context)
    assert _text(detail) == "精灵详情:4927"
    parent = await sessions.select("0", context)
    assert "新增精灵" in _text(parent)


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", [Platform.ONEBOT, Platform.QQ_OFFICIAL])
async def test_modified_detail_shows_published_change_after_text_menu(
    platform: Platform,
) -> None:
    sessions = PortableQuerySessions()
    original = _context()
    actor = ActorRef(platform, "123456789")
    context = replace(
        original,
        message=replace(
            original.message,
            platform=platform,
            actor=actor,
            conversation=ConversationRef(platform, "private", actor.id),
        ),
    )
    snapshot = _snapshot()
    item = replace(
        snapshot.items[0],
        change_kind="modified",
        payload={
            "field_changes_version": 1,
            "field_changes": [
                {
                    "path": ["payload", "description"],
                    "old_exists": True,
                    "new_exists": True,
                    "old": "旧说明",
                    "new": "新说明",
                }
            ],
        },
    )
    operations = build_portable_new_content_operations(
        _resources(replace(snapshot, items=(item,)), _FailedMenuRenderer()),
        sessions,
        FeatureService(
            group_features={},
            actor_features={actor: frozenset({"seer_data", "seer_pet"})},
            superusers=frozenset(),
        ),
        preview_max_items=0,
    )
    root = cast(
        "OutboundMessage",
        await operations["seer.data.new_content"]("新增内容", context),
    )
    assert "文字菜单" in _text(root)
    await sessions.select("a", context)
    detail = await sessions.select("1", context)
    assert detail is not None
    assert detail.parts[0] == BinaryImagePart(b"detail-image", "image/png")
    text = _text(detail)
    assert "精灵详情:4927" in text
    assert "旧说明 → 新说明" in text


def test_revision_detail_reports_unavailable_history() -> None:
    item = replace(_snapshot().items[0], change_kind="modified")
    assert (
        format_new_content_revision_detail(item) == "【本周变更】\n旧值未提供，无法对比"
    )


def test_chip_revision_skips_only_changes_already_in_native_detail() -> None:
    item = NewContentItem(
        "autocard_chip",
        100,
        "示例芯片",
        100,
        {
            "description": "新效果",
            "previous_description": "旧效果",
            "field_changes_version": 1,
            "field_changes": [
                {
                    "path": ["payload", key],
                    "old_exists": True,
                    "new_exists": True,
                    "old": old,
                    "new": new,
                }
                for key, old, new in (
                    ("description", "旧效果", "新效果"),
                    ("health", 10, 20),
                )
            ],
        },
        change_kind="modified",
    )
    assert format_new_content_revision_detail(item) == "【本周变更】\n生命值：10 → 20"


@pytest.mark.asyncio
async def test_root_menu_replaces_category_session_with_numeric_item_menu() -> None:
    sessions = PortableQuerySessions()
    renderer = _MenuRenderer()
    operations = build_portable_new_content_operations(
        _resources(_snapshot(), renderer),
        sessions,
        _features("seer_data", "seer_pet"),
        preview_max_items=0,
    )
    context = _context()

    root = cast(
        "OutboundMessage",
        await operations["seer.data.new_content"]("新增内容", context),
    )
    category = await sessions.select("1", context)
    detail = await sessions.select("1", context)

    assert root.parts == (BinaryImagePart(b"rendered-menu", "image/png"),)
    assert root.prompt is not None
    assert [choice.label for choice in root.prompt.choices][:2] == [
        "▶ 新增精灵",
        "▶ 新增成就",
    ]
    assert category is not None
    assert category.parts == root.parts
    assert category.prompt is not None
    assert category.prompt.choices[0].label == "超级噗纽"
    assert renderer.calls == [(("pet", "achievement"), None), (("pet",), "pet")]
    assert _text(detail) == "精灵详情:4927"
    assert sessions.recognizes_response("1", context)


@pytest.mark.asyncio
async def test_focused_menu_accepts_hidden_root_letters() -> None:
    sessions = PortableQuerySessions()
    operations = build_portable_new_content_operations(
        _resources(_snapshot()),
        sessions,
        _features("seer_data", "seer_pet", "seer_achievement"),
        preview_max_items=0,
    )
    context = _context()

    await operations["seer.data.new_content"]("新增内容", context)
    pet_menu = await sessions.select("a", context)

    assert isinstance(pet_menu, OutboundMessage)
    assert pet_menu.prompt is not None
    assert [(choice.id, choice.is_visible) for choice in pet_menu.prompt.choices] == [
        ("1", True),
        ("b", False),
        ("0", True),
    ]
    assert "1～1" in _text(await sessions.select("2", context))

    achievement_menu = await sessions.select("b", context)
    assert isinstance(achievement_menu, OutboundMessage)
    assert achievement_menu.prompt is not None
    achievement_choices = [
        (choice.id, choice.is_visible) for choice in achievement_menu.prompt.choices
    ]
    assert achievement_choices == [
        ("1", True),
        ("a", False),
        ("0", True),
    ]
    assert _text(await sessions.select("1", context)) == "成就详情:6171016"
    assert isinstance(await sessions.select("a", context), OutboundMessage)
    restored = await sessions.select("0", context)
    assert isinstance(restored, OutboundMessage) and restored.prompt is not None
    assert _text(await sessions.select("0", context)) == "已退出新增内容查询。"


@pytest.mark.asyncio
async def test_hidden_category_rechecks_current_feature_permission() -> None:
    context = _context()
    snapshot = _snapshot()
    snapshot = replace(
        snapshot,
        items=(
            *snapshot.items,
            NewContentItem("mintmark", 41112, "V8-01", 41112, {}),
        ),
        category_states=(
            *snapshot.category_states,
            NewContentCategoryState(
                "mintmark", comparison_ready=True, reason="comparable"
            ),
        ),
    )
    grants = {
        context.message.actor: frozenset({"seer_data", "seer_pet", "seer_mintmark"})
    }
    features = FeatureService(
        group_features={},
        actor_features=grants,
        superusers=frozenset(),
        superuser_bypass=False,
    )
    sessions = PortableQuerySessions()
    operations = build_portable_new_content_operations(
        _resources(snapshot), sessions, features, preview_max_items=0
    )

    await operations["seer.data.new_content"]("新增内容", context)
    await sessions.select("a", context)
    grants[context.message.actor] = frozenset({"seer_data", "seer_pet"})

    denied = await sessions.select("b", context)
    assert _text(denied) == "当前会话没有使用该选项的权限。"


@pytest.mark.asyncio
async def test_focused_command_reuses_spec_and_enforces_category_features() -> None:
    sessions = PortableQuerySessions()
    resources = _resources(_snapshot())
    allowed = build_portable_new_content_operations(
        resources,
        sessions,
        _features("seer_data", "seer_pet"),
    )
    denied = build_portable_new_content_operations(
        resources,
        PortableQuerySessions(),
        _features("seer_data"),
    )
    context = _context("新增精灵")

    menu = cast(
        "OutboundMessage",
        await allowed["seer.data.new_pet"]("新增精灵", context),
    )
    denied_result = cast(
        "OutboundMessage",
        await denied["seer.data.new_pet"]("新增精灵", context),
    )

    assert menu.parts == (BinaryImagePart(b"rendered-menu", "image/png"),)
    assert menu.prompt is not None
    assert menu.prompt.choices[0].label == "超级噗纽"
    assert _text(denied_result) == "当前群未开放此新增内容分类。"


@pytest.mark.asyncio
async def test_changed_publication_does_not_install_an_unrendered_menu() -> None:
    sessions = PortableQuerySessions()
    operations = build_portable_new_content_operations(
        _resources(_snapshot(), _MenuRenderer(changed=True)),
        sessions,
        _features("seer_data", "seer_pet"),
    )
    context = _context()
    result = cast(
        "OutboundMessage",
        await operations["seer.data.new_content"]("新增内容", context),
    )
    assert "数据已更新" in _text(result)
    assert not sessions.has_active_session(context)


@pytest.mark.asyncio
async def test_expired_week_does_not_install_menu_or_expose_old_items() -> None:
    sessions = PortableQuerySessions()
    operations = build_portable_new_content_operations(
        _resources(_snapshot(), _MenuRenderer(expired=True)),
        sessions,
        _features("seer_data", "seer_pet"),
    )
    context = _context()

    result = cast(
        "OutboundMessage",
        await operations["seer.data.new_content"]("新增内容", context),
    )
    assert "当前数据版本仍为" in _text(result)
    assert not sessions.has_active_session(context)


@pytest.mark.asyncio
async def test_open_menu_cannot_switch_category_after_week_expires() -> None:
    sessions = PortableQuerySessions()
    renderer = _MenuRenderer()
    operations = build_portable_new_content_operations(
        _resources(_snapshot(), renderer),
        sessions,
        _features("seer_data", "seer_pet", "seer_achievement"),
        preview_max_items=0,
    )
    context = _context()

    await operations["seer.data.new_content"]("新增内容", context)
    renderer.expired = True
    result = await sessions.select("a", context)

    assert "当前数据版本仍为 2026-09-11 周期" in _text(result)
    assert renderer.calls == [(("pet", "achievement"), None), (("pet",), "pet")]


def test_new_content_specs_are_the_single_operation_inventory() -> None:
    operations = build_portable_new_content_operations(
        _resources(_snapshot()),
        PortableQuerySessions(),
        _features("seer_data", "seer_pet"),
    )

    assert set(operations) == {
        "seer.data.new_content",
        "seer.data.new_achievement",
        "seer.data.new_pet",
        "seer.data.peak_environment_changes",
        "seer.data.new_skin",
        "seer.data.new_skill",
        "seer.data.new_mintmark",
        "seer.data.new_suit",
        "seer.data.new_equip",
        "seer.data.new_mount",
        "seer.data.new_autocard",
        "seer.data.new_autocard_role",
        "seer.data.new_autocard_card",
        "seer.data.new_autocard_chip",
        "seer.data.new_autocard_sanctuary_effect",
    }
