from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, cast

import pytest

from ironsbot.config.models.features import FEATURE_BUNDLES
from ironsbot.config.models.pet_config import PetConfigConfig
from ironsbot.core.command_catalog import command_context_from_input
from ironsbot.core.feature_policy import FeatureService
from ironsbot.core.message_input import MessageInputContext
from ironsbot.core.outbound import BinaryImagePart, OutboundMessage, TextPart
from ironsbot.core.platform import (
    ActorRef,
    ConversationRef,
    IncomingMessageRef,
    Platform,
)
from ironsbot.services.pet_config_commands import (
    PetConfigRouting,
    pet_config_command_contracts,
)
from ironsbot.services.portable_pet_config_commands import (
    build_portable_pet_config_operation,
)
from ironsbot.services.portable_query_sessions import PortableQuerySessions
from ironsbot.services.seer.query_result import QueryChoice, QueryReply, QueryResult

if TYPE_CHECKING:
    from ironsbot.services.pet_config import PetConfigQueryService


class _PetConfig:
    def recognizes_pet(self, argument: str) -> bool:
        return argument in {"雷伊", "小雷", "70", "雷", "玄武"}

    async def search(self, argument: str) -> QueryResult[int]:
        if argument == "雷":
            return QueryResult(
                choices=(
                    QueryChoice("雷伊", "70", 70),
                    QueryChoice("雷锘", "71", 71),
                )
            )
        if argument == "雷伊":
            return QueryResult(reply=QueryReply(image=b"pet-config"))
        return QueryResult()

    async def select(self, pet_id: int) -> QueryResult[object]:
        return QueryResult(
            reply=QueryReply(
                leading_text=f"精灵 {pet_id}\n",
                image=f"image-{pet_id}".encode(),
            )
        )


def _context(text: str) -> MessageInputContext:
    actor = ActorRef(Platform.QQ_OFFICIAL, "user", account_id="bot")
    return MessageInputContext(
        IncomingMessageRef(
            platform=Platform.QQ_OFFICIAL,
            actor=actor,
            conversation=ConversationRef(
                Platform.QQ_OFFICIAL,
                "private",
                actor.id,
                account_id="bot",
            ),
            message_id=f"message-{text}",
            text=text,
        ),
        mentions_bot=False,
    )


def _operation(sessions: PortableQuerySessions):
    return build_portable_pet_config_operation(
        cast("PetConfigQueryService", _PetConfig()),
        sessions,
        image_command_texts=frozenset({"配置"}),
    )


def _group(
    text: str, platform: Platform, group: str = "xitalun"
) -> MessageInputContext:
    return MessageInputContext(
        IncomingMessageRef(
            platform=platform,
            actor=ActorRef(platform, "user", account_id="bot"),
            conversation=ConversationRef(platform, "group", group, account_id="bot"),
            message_id="query",
            text=text,
        ),
        mentions_bot=False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", [Platform.ONEBOT, Platform.QQ_OFFICIAL])
@pytest.mark.parametrize(
    ("text", "permissions", "expected"),
    [
        ("小雷配置", {"deny_pet_config"}, TextPart("西塔伦关了，查不了配置")),
        ("配置70", {"deny_pet_config"}, TextPart("西塔伦关了，查不了配置")),
        (
            "雷伊配置",
            {"deny_pet_config", "pet_config"},
            BinaryImagePart(b"pet-config", "image/png"),
        ),
        ("雷伊配置", {"pet_config"}, BinaryImagePart(b"pet-config", "image/png")),
        ("路由器配置", {"deny_pet_config"}, None),
        ("玄武配置", {"deny_pet_config"}, TextPart("西塔伦关了，查不了配置")),
        ("配置玄武", {"deny_pet_config"}, TextPart("西塔伦关了，查不了配置")),
        ("雷伊配置", set(), None),
    ],
)
async def test_routes_pet_config_by_scope_and_pet_resolution(
    platform: Platform, text: str, permissions: set[str], expected: object
) -> None:
    context = _group(text, platform)
    features = FeatureService(
        {context.message.conversation: frozenset(permissions)}, {}, frozenset()
    )
    routing = PetConfigRouting(
        PetConfigConfig(deny_message="西塔伦关了，查不了配置"), features
    )
    operation = build_portable_pet_config_operation(
        cast("PetConfigQueryService", _PetConfig()),
        PortableQuerySessions(),
        routing=routing,
    )
    result = await operation(text, context)
    if expected is None:
        assert result is None
    else:
        assert isinstance(result, OutboundMessage)
        assert result.parts == (expected,)


def test_notice_requires_an_explicit_group_grant_even_for_superusers() -> None:
    group = _group("雷伊配置", Platform.QQ_OFFICIAL, "elsewhere")
    private = _context("雷伊配置")
    features = FeatureService(
        {},
        {private.message.actor: frozenset({"deny_pet_config"})},
        frozenset({group.message.actor}),
    )
    routing = PetConfigRouting(
        PetConfigConfig(enabled=False, deny_message="notice"), features
    )
    (contract,) = pet_config_command_contracts(enabled=False, routing=routing)
    assert not contract.is_executable(command_context_from_input(group), features)
    assert not contract.is_executable(command_context_from_input(private), features)
    assert "deny_pet_config" not in FEATURE_BUNDLES["all"]


@pytest.mark.asyncio
async def test_notice_can_win_but_cannot_authorize_an_existing_image_menu() -> None:
    context = _group("雷配置", Platform.QQ_OFFICIAL)
    grants = {
        context.message.conversation: frozenset({"pet_config", "deny_pet_config"})
    }
    config = PetConfigConfig(deny_message="notice")
    routing = PetConfigRouting(config, FeatureService(grants, {}, frozenset()))
    first_notice = replace(
        routing,
        config=PetConfigConfig(
            deny_message="notice", route_priority=("notice", "image")
        ),
    )
    assert first_notice.select(command_context_from_input(context)) == "notice"

    sessions = PortableQuerySessions()
    operation = build_portable_pet_config_operation(
        cast("PetConfigQueryService", _PetConfig()), sessions, routing=routing
    )
    assert await operation("雷配置", context) is not None
    grants[context.message.conversation] = frozenset({"deny_pet_config"})
    result = await sessions.select("2", context)
    assert result is not None
    assert result.parts == (TextPart("当前会话没有使用该选项的权限。"),)


@pytest.mark.asyncio
async def test_portable_pet_config_returns_binary_image() -> None:
    result = await _operation(PortableQuerySessions())("雷伊配置", _context("雷伊配置"))

    assert isinstance(result, OutboundMessage)
    assert result.parts == (BinaryImagePart(b"pet-config", "image/png"),)


@pytest.mark.asyncio
async def test_portable_pet_config_reuses_numeric_selection_session() -> None:
    sessions = PortableQuerySessions()
    context = _context("雷配置")

    prompt = await _operation(sessions)("雷配置", context)
    selected = await sessions.select("2", context)

    assert isinstance(prompt, OutboundMessage)
    assert isinstance(prompt.parts[0], TextPart)
    assert "1. 雷伊（70）" in prompt.parts[0].text
    assert selected is not None
    assert selected.parts == (
        TextPart("精灵 71\n"),
        BinaryImagePart(b"image-71", "image/png"),
    )


@pytest.mark.asyncio
async def test_empty_pet_config_affix_lookup_stays_silent() -> None:
    result = await _operation(PortableQuerySessions())(
        "不存在的精灵配置",
        _context("不存在的精灵配置"),
    )

    assert result is None


@pytest.mark.asyncio
async def test_portable_pet_config_does_not_claim_reserved_image_command() -> None:
    operation = _operation(PortableQuerySessions())

    with pytest.raises(ValueError, match="parser rejected"):
        await operation("配置", _context("配置"))
