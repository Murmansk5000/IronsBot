# SPDX-License-Identifier: MIT
"""Portable operation for locally maintained pet configuration images."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ironsbot.core.command_catalog import command_context_from_input
from ironsbot.core.outbound import OutboundMessage
from ironsbot.services.pet_config_commands import pet_config_input
from ironsbot.services.portable_query_operations import build_query_operation
from ironsbot.services.portable_query_sessions import QueryOperationSpec
from ironsbot.services.seer.query_result import QueryResult

if TYPE_CHECKING:
    from ironsbot.core.message_input import MessageInputContext
    from ironsbot.services.pet_config import PetConfigQueryService
    from ironsbot.services.pet_config_commands import PetConfigRouting
    from ironsbot.services.portable_query_sessions import PortableQuerySessions
    from ironsbot.services.portable_reply import PortableOperation


def build_portable_pet_config_operation(
    service: PetConfigQueryService,
    sessions: PortableQuerySessions,
    *,
    image_command_texts: frozenset[str] = frozenset(),
    routing: PetConfigRouting | None = None,
) -> PortableOperation:
    """Build the catalog-owned pet configuration query operation."""

    parser = pet_config_input(image_command_texts)

    async def select(pet_id: int, context: MessageInputContext) -> QueryResult[object]:
        if routing is not None and not routing.image_allowed(
            command_context_from_input(context)
        ):
            return QueryResult(message="当前会话没有使用该选项的权限。")
        return await service.select(pet_id)

    image_query = build_query_operation(
        sessions,
        QueryOperationSpec(
            parser=parser.parse_argument,
            search=service.search,
            select=service.select,
            prompt_title="请问你想查询哪只精灵的配置？",
            contextual_select=select,
        ),
    )

    async def execute(
        text: str, context: MessageInputContext
    ) -> OutboundMessage | None:
        if routing is None:
            return await image_query(text, context)
        route = routing.select(command_context_from_input(context))
        if route == "image":
            return await image_query(text, context)
        if (
            route == "notice"
            and (argument := parser.parse_argument(text))
            and service.recognizes_pet(argument.strip())
        ):
            return OutboundMessage.from_text(routing.config.deny_message.strip())
        return None

    return execute
