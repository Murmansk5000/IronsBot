# SPDX-License-Identifier: MIT
"""Platform-neutral execution for commands selected by the shared catalog."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, cast

from ironsbot.core.command_catalog import CommandContext, command_context_from_input
from ironsbot.core.help import DIRECT_COMMAND_HELP_HINT_TEXT
from ironsbot.core.message_input import MessageInputKind
from ironsbot.core.message_origin import message_origin
from ironsbot.core.outbound import OutboundMessage
from ironsbot.core.semantic_requests import semantic_request_scope
from ironsbot.services.ai.chat_operation import execute_chat
from ironsbot.services.ai.fallback_operations import (
    addressed_hint,
    execute_intent,
    resolve_intent,
)
from ironsbot.services.ai.input_routing import AiInputRoutingService
from ironsbot.services.ai.source_context import format_ai_source_context
from ironsbot.services.command_delivery import CommandReplyDelivery
from ironsbot.services.command_errors import CommandErrorReporter
from ironsbot.services.command_ingress import CommandIngress
from ironsbot.services.error_diagnostics import query_diagnostic
from ironsbot.services.identity_link_commands import (
    build_portable_identity_link_operations,
)
from ironsbot.services.official_identity_info import (
    OFFICIAL_IDENTITY_INFO_COMMAND_ID,
    official_identity_info,
)
from ironsbot.services.pet_config_commands import PetConfigRouting
from ironsbot.services.player_extension_commands import build_player_extension_operation
from ironsbot.services.portable_activity_commands import (
    build_portable_activity_operations,
)
from ironsbot.services.portable_autocard_commands import (
    build_portable_autocard_operations,
)
from ironsbot.services.portable_bilibili_commands import (
    build_portable_bilibili_operations,
)
from ironsbot.services.portable_countermark_commands import (
    build_portable_countermark_operations,
)
from ironsbot.services.portable_interactions import as_portable_reply
from ironsbot.services.portable_lucky_skin_commands import (
    build_portable_lucky_skin_operations,
)
from ironsbot.services.portable_menu_access import menu_access_resolver
from ironsbot.services.portable_messaging_commands import (
    build_portable_mention_operation,
    build_portable_messaging_operations,
    build_portable_sendpic_operations,
    build_portable_text_operation,
)
from ironsbot.services.portable_new_content_commands import (
    build_portable_new_content_operations,
)
from ironsbot.services.portable_operation_access import authorized_operation
from ironsbot.services.portable_operational_commands import (
    build_portable_about_operation,
    build_portable_data_sync_operations,
    build_portable_docker_operations,
    build_portable_meeting_operations,
    build_portable_server_status_operations,
)
from ironsbot.services.portable_pet_config_commands import (
    build_portable_pet_config_operation,
)
from ironsbot.services.portable_player_commands import (
    build_portable_player_operations,
)
from ironsbot.services.portable_query_sessions import (
    PortableQuerySessions,
)
from ironsbot.services.portable_rank_commands import (
    build_portable_rank_admin_operations,
    build_portable_rank_operations,
)
from ironsbot.services.portable_reply import PortableOperation, PortableReply
from ironsbot.services.portable_request_identity import (
    direct_command_request,
    execute_ai_fallback,
)
from ironsbot.services.portable_seer_commands import build_portable_seer_operations
from ironsbot.services.portable_team_resource_commands import (
    build_portable_team_resource_operations,
)
from ironsbot.services.seer.query_commands import (
    is_query_input_syntax,
    is_retired_autocard_input,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from ironsbot.config.models.messaging import MessageAction
    from ironsbot.config.models.pet_config import PetConfigConfig
    from ironsbot.core.command_catalog import CommandCatalog, CommandContract
    from ironsbot.core.feature_policy import FeatureService
    from ironsbot.core.inbound_claims import InboundMessageClaims
    from ironsbot.core.message_input import MessageInputContext
    from ironsbot.core.outbound import SendResult
    from ironsbot.core.plugin_install import PluginContributionCatalog
    from ironsbot.services.about import AboutService
    from ironsbot.services.activity.service import ActivityService
    from ironsbot.services.ai.actions import AiIntentActionExecutor
    from ironsbot.services.ai.service import AiService
    from ironsbot.services.bilibili.runtime import BilibiliMonitorService
    from ironsbot.services.bilibili.service import BilibiliService
    from ironsbot.services.identity_link_commands import IdentityLinkCommands
    from ironsbot.services.identity_observation import SilentIdentityObservationService
    from ironsbot.services.identity_principals import IdentityPrincipalService
    from ironsbot.services.messaging.addressed_input import AddressedInputHintService
    from ironsbot.services.messaging.admin_notice import AdminNoticeService
    from ironsbot.services.messaging.push_time import PushTimeOption
    from ironsbot.services.messaging.sendpic import SendpicService
    from ironsbot.services.messaging.service import MessagingService
    from ironsbot.services.official_union_identity import OfficialUnionIdentityService
    from ironsbot.services.operations.data_sync import DataSyncService
    from ironsbot.services.operations.docker_update import DockerUpdateService
    from ironsbot.services.operations.server_status import ServerStatusService
    from ironsbot.services.pet_config import PetConfigQueryService
    from ironsbot.services.portable_reply import DeliveryStage
    from ironsbot.services.seer.lucky_skin_window import LuckySkinWindowService
    from ironsbot.services.seer.new_content import NewContentCategory
    from ironsbot.services.seer.player_id_resolver import PlayerIdResolver
    from ironsbot.services.seer.resources import SeerQueryResources
    from ironsbot.services.team.resource import TeamResourceService


class PortableCommandRouterError(ValueError):
    @classmethod
    def missing_identity_principals(cls) -> PortableCommandRouterError:
        return cls("lucky skin window requires identity principals")

    @classmethod
    def missing_ai_intent_executor(cls) -> PortableCommandRouterError:
        return cls("portable AI intent commands require an action executor")

    @classmethod
    def missing_operations(
        cls,
        command_ids: set[str],
    ) -> PortableCommandRouterError:
        return cls(
            "direct commands have no shared operation: "
            + ", ".join(sorted(command_ids))
        )


class PortableCommandRouter:
    """Dispatch catalog-owned commands without importing a platform adapter."""

    def __init__(  # noqa: PLR0913 - router dependencies stay explicit
        self,
        catalog: CommandCatalog,
        operations: Mapping[str, PortableOperation],
        features: FeatureService,
        *,
        ai: AiService,
        ai_intent_actions: AiIntentActionExecutor | None = None,
        ai_input_routing: AiInputRoutingService,
        addressed_input_hints: AddressedInputHintService,
        admin_notices: AdminNoticeService | None = None,
        errors: CommandErrorReporter | None = None,
        messaging: MessagingService | None = None,
        identity_principals: IdentityPrincipalService | None = None,
        identity_observer: SilentIdentityObservationService | None = None,
        union_identity: OfficialUnionIdentityService | None = None,
        inbound_claims: InboundMessageClaims | None = None,
        query_sessions: PortableQuerySessions | None = None,
        resolved_target_commands: frozenset[str] = frozenset(),
    ) -> None:
        unknown = set(operations) - catalog.command_ids
        if unknown:
            msg = "portable operations reference unknown commands: " + ", ".join(
                sorted(unknown)
            )
            raise ValueError(msg)
        built_in_ids = {"ai_chat.group", "ai_chat.private"}
        missing = set(
            catalog.qq_official_direct_command_ids | catalog.onebot_direct_command_ids
        ) - (set(operations) | built_in_ids)
        if missing:
            raise PortableCommandRouterError.missing_operations(missing)
        self._catalog = catalog
        self._operations = dict(operations)
        self._resolved_target_commands = resolved_target_commands
        self._features = features
        self._ai = ai
        if ai_intent_actions is None and any(
            command_id.startswith("ai_intent.") for command_id in catalog.command_ids
        ):
            raise PortableCommandRouterError.missing_ai_intent_executor()
        self._ai_intent_actions = ai_intent_actions
        self._ai_input_routing = ai_input_routing
        self._addressed_input_hints = addressed_input_hints
        self._errors = (
            errors if errors is not None else CommandErrorReporter(admin_notices)
        )
        self._messaging = messaging
        self._identity_principals = identity_principals
        self._query_sessions = query_sessions or PortableQuerySessions()
        self.delivery = CommandReplyDelivery(
            self._query_sessions, self._errors, identity_observer
        )
        self.ingress = CommandIngress(
            self, self.delivery, identity_observer, union_identity
        )
        if inbound_claims is not None:
            self.ingress = replace(self.ingress, claims=inbound_claims)
        self._query_sessions.access_resolver = menu_access_resolver(catalog, features)
        from ironsbot.services.portable_menu_access import explicit_command_resolver

        self._query_sessions.explicit_command = explicit_command_resolver(
            catalog, features
        )

    async def execute(
        self,
        context: MessageInputContext,
        send: Callable[[OutboundMessage], Awaitable[SendResult]],
        *,
        on_sent: Callable[[DeliveryStage, SendResult], None] | None = None,
    ) -> bool:
        reply = await self.dispatch(context)
        if reply is None:
            return False
        return await self.delivery.deliver(context, reply, send, on_sent=on_sent)

    def recognizes(
        self,
        context: MessageInputContext,
    ) -> bool:
        if self.is_blocked(context):
            return False
        raw_command = context.text
        command = _command_text(context.text)
        command_context = command_context_from_input(context)
        return (
            self._query_sessions.recognizes_response(command, context)
            or is_query_input_syntax(raw_command)
            or (
                self._matching_contract(
                    raw_command,
                    context=command_context,
                )
                is not None
            )
            or (
                self._messaging is not None
                and self._messaging.match_mention_reply(context) is not None
            )
            or self._keyword_action(context) is not None
            or self._ai_input_routing.decide(
                context,
                command_context,
            ).recognized
        )

    def bare_mention_hint(
        self,
        context: MessageInputContext,
    ) -> PortableReply | None:
        """Offer the same bounded help hint even before a group route is known."""

        if (
            context.kind is not MessageInputKind.BOT_MENTION
            or context.message.conversation.kind != "group"
            or context.text.strip()
            or context.member_mentions
            or self.is_blocked(context)
            or not self._addressed_input_hints.admit(context)
        ):
            return None
        return PortableReply(OutboundMessage.from_text(DIRECT_COMMAND_HELP_HINT_TEXT))

    async def dispatch(self, context: MessageInputContext) -> PortableReply | None:
        with message_origin(context):
            try:
                reply = await self._dispatch(context)
            except Exception as error:  # noqa: BLE001 - shared business boundary
                reply = PortableReply(await self._errors.reply(context, error))
            return (
                replace(
                    reply,
                    on_operation_error=partial(self._errors.reply, context),
                    on_delivery_error=partial(self._errors.report, context),
                )
                if reply is not None
                else None
            )

    async def _dispatch(  # noqa: PLR0911 - explicit routing precedence
        self,
        context: MessageInputContext,
    ) -> PortableReply | None:
        if self.is_blocked(context) or is_retired_autocard_input(context.text):
            return None
        raw_command = context.text
        command = _command_text(context.text)
        command_context = command_context_from_input(context)
        is_menu_reply = self._query_sessions.recognizes_response(command, context)
        selected = await self._query_sessions.interactions.select(command, context)
        if is_menu_reply:
            return (
                selected
                if isinstance(selected, PortableReply) or selected is None
                else PortableReply(selected)
            )
        contract = self._matching_contract(
            raw_command,
            context=command_context,
        )
        if contract is None:
            if is_query_input_syntax(raw_command):
                self._query_sessions.discard(context)
                return None
            if self._messaging is not None:
                mention_reply = await build_portable_mention_operation(self._messaging)(
                    command, context
                )
                if mention_reply is not None:
                    return cast("PortableReply", mention_reply)
                keyword_action = self._keyword_action(context)
                if keyword_action is not None:
                    contract = self._catalog.get(
                        f"messaging.keyword.{keyword_action.id}"
                    )
                    assert contract is not None
                    return await self._dispatch_operation(
                        contract,
                        build_portable_text_operation(
                            keyword_action,
                            self._messaging.command_mentions(keyword_action.id),
                            self._identity_principals,
                        ),
                        command,
                        context,
                    )
            if (
                context.kind is MessageInputKind.BOT_MENTION
                and not context.text.strip()
                and not context.member_mentions
            ):
                return self.bare_mention_hint(context)
            prompt = raw_command.strip()
            return await execute_ai_fallback(
                self._query_sessions,
                context,
                prompt,
                lambda: self._fallback_reply(context, command_context, prompt),
            )
        return await self._dispatch_operation(
            contract, self._operations[contract.id], command, context
        )

    async def _dispatch_operation(
        self,
        contract: CommandContract,
        operation: PortableOperation,
        command: str,
        context: MessageInputContext,
    ) -> PortableReply | None:
        request = (
            None
            if contract.id in self._resolved_target_commands
            else direct_command_request(
                contract.id, command, context, category=contract.category
            )
        )

        async def execute() -> PortableReply | None:
            with (
                semantic_request_scope(request, actor=context.message.actor),
                query_diagnostic(contract.id, command),
            ):
                authorized = authorized_operation(operation, contract, self._features)
                if contract.interaction == "automatic":
                    result = await authorized(command, context)
                    return as_portable_reply(result) if result is not None else None
                return await self._query_sessions.interactions.execute(
                    authorized,
                    command,
                    context,
                )

        if request is None:
            return await execute()
        return await self._query_sessions.interactions.execute_request(
            request, context, execute
        )

    def _matching_contract(
        self,
        text: str,
        *,
        context: CommandContext,
    ) -> CommandContract | None:
        return next(
            (
                contract
                for contract in self._available_contracts(context)
                if contract.matches_direct_input(context, text)
            ),
            None,
        )

    def _available_contracts(
        self, context: CommandContext
    ) -> tuple[CommandContract, ...]:
        executable_ids = self._operations.keys() | {
            "ai_chat.group",
            "ai_chat.private",
        }
        return tuple(
            contract
            for contract in self._catalog.executable_for_context(
                context,
                self._features,
            )
            if contract.id in executable_ids
        )

    async def _fallback_reply(
        self,
        context: MessageInputContext,
        command_context: CommandContext,
        prompt: str,
    ) -> PortableReply | None:
        decision = self._ai_input_routing.decide(
            context,
            command_context,
        )
        if decision.try_intent and self._ai_intent_actions is not None:
            source_context = format_ai_source_context(context)
            action = await resolve_intent(
                self._ai,
                self._ai_input_routing,
                context,
                prompt,
                source_context=source_context,
            )
            if action is not None:
                reply = await execute_intent(
                    self._ai_intent_actions,
                    action,
                    prompt,
                    source_context=source_context,
                )
                if reply is not None:
                    return reply
        if decision.try_chat:
            reply = await execute_chat(
                self._ai,
                context,
                prompt,
                source_context=format_ai_source_context(context),
            )
            return (
                None
                if reply is None
                else PortableReply(OutboundMessage.from_text(reply))
            )
        return addressed_hint(
            self._addressed_input_hints, self._ai_input_routing, context
        )

    def is_blocked(self, context: MessageInputContext) -> bool:
        message = context.message
        return self._features.is_message_blocked(
            message.actor,
            message.conversation,
        )

    def _keyword_action(self, context: MessageInputContext) -> MessageAction | None:
        if self._messaging is None or not context.text.strip():
            return None
        message = context.message
        return self._messaging.match_action(
            context.text,
            actor=message.actor,
            conversation=message.conversation,
            interaction="automatic",
        )


def build_portable_command_router(  # noqa: PLR0913 - composition dependencies
    *,
    catalog: CommandCatalog,
    about: AboutService,
    seer: SeerQueryResources,
    player_id_resolver: PlayerIdResolver,
    identity_links: IdentityLinkCommands,
    features: FeatureService,
    ai: AiService,
    identity_principals: IdentityPrincipalService | None = None,
    identity_observer: SilentIdentityObservationService | None = None,
    union_identity: OfficialUnionIdentityService | None = None,
    inbound_claims: InboundMessageClaims | None = None,
    ai_intent_actions: AiIntentActionExecutor | None = None,
    addressed_input_hints: AddressedInputHintService,
    admin_notices: AdminNoticeService | None = None,
    errors: CommandErrorReporter | None = None,
    team_resource: TeamResourceService,
    lucky_skin_window: LuckySkinWindowService | None = None,
    activity: ActivityService | None = None,
    messaging: MessagingService | None = None,
    refresh_push_time_jobs: Callable[[PushTimeOption], Awaitable[None]] | None = None,
    sendpic: SendpicService | None = None,
    bilibili: BilibiliService | None = None,
    bilibili_monitor: BilibiliMonitorService | None = None,
    server_status: ServerStatusService | None = None,
    data_sync: DataSyncService | None = None,
    docker_update: DockerUpdateService | None = None,
    meeting_number: str = "",
    meeting_template: str = "{meeting_number}",
    pet_config: PetConfigQueryService | None = None,
    pet_config_settings: PetConfigConfig | None = None,
    contribution_catalog: PluginContributionCatalog | None = None,
    query_sessions: PortableQuerySessions | None = None,
    ignored_help_plugins: tuple[str, ...] = (),
    image_command_texts: frozenset[str] = frozenset(),
    new_content_expanded_categories: frozenset[NewContentCategory] = frozenset(),
    new_content_preview_max_items: int = 5,
) -> PortableCommandRouter:
    sessions = query_sessions or PortableQuerySessions()
    seer_operations = build_portable_seer_operations(
        catalog,
        seer,
        sessions,
        features,
        player_id_resolver,
    )
    player_operations = build_portable_player_operations(
        seer.player,
        player_id_resolver,
        sessions,
        features,
        seer.player_detail_extensions,
        seer.rank_queries,
        menu_actions=seer.player_menu_actions,
        nickname_lookup=seer.player_nickname_lookup,
    )
    identity_link_operations = _catalog_operations(
        catalog,
        build_portable_identity_link_operations(identity_links),
    )
    raw_lucky_skin_operations: dict[str, PortableOperation] = {}
    if lucky_skin_window is not None:
        if identity_principals is None:
            raise PortableCommandRouterError.missing_identity_principals()
        raw_lucky_skin_operations = build_portable_lucky_skin_operations(
            lucky_skin_window,
            seer.pet_query,
            features,
            sessions,
            player_id_resolver,
            identity_principals,
        )
    lucky_skin_operations = _catalog_operations(catalog, raw_lucky_skin_operations)
    rank_operations = _catalog_operations(
        catalog,
        build_portable_rank_operations(
            seer.rank_queries,
            player_id_resolver,
            sessions,
            player_operations["seer.player.query"],
            features,
            player_shortcut=player_operations["seer.player.default"],
        ),
    )
    rank_admin_operations = _catalog_operation_family(
        catalog,
        {
            "rank.sample_status",
            "rank.sample_refresh",
            "rank.page_status",
            "rank.page_refresh",
            "rank.page_batch",
        },
        lambda: build_portable_rank_admin_operations(seer.rank_admin),
    )
    new_content_operations = _catalog_operations(
        catalog,
        build_portable_new_content_operations(
            seer,
            sessions,
            features,
            expanded_categories=new_content_expanded_categories,
            preview_max_items=new_content_preview_max_items,
        ),
    )
    autocard_operations = _catalog_operation_family(
        catalog,
        {"seer.autocard.query", "seer.autocard.sanctuary"},
        lambda: build_portable_autocard_operations(
            seer.autocard, seer.autocard_media, seer.autocard_sanctuary, sessions
        ),
    )
    countermark_operations = _catalog_operation_family(
        catalog,
        {"seer.mintmark.rank"},
        lambda: build_portable_countermark_operations(seer.countermark_rank),
    )
    team_resource_operations = _catalog_operations(
        catalog,
        build_portable_team_resource_operations(
            team_resource,
            player_id_resolver,
            seer.team_query,
            sessions,
        ),
    )
    activity_operations = _catalog_operations(
        catalog,
        {} if activity is None else build_portable_activity_operations(activity),
    )
    messaging_operations = _catalog_operations(
        catalog,
        (
            {}
            if messaging is None
            else build_portable_messaging_operations(
                messaging,
                sessions,
                refresh_push_time_jobs=refresh_push_time_jobs,
                identity_principals=identity_principals,
            )
        ),
    )
    sendpic_operations = _catalog_operations(
        catalog,
        {} if sendpic is None else build_portable_sendpic_operations(sendpic),
    )
    bilibili_operations = _catalog_operations(
        catalog,
        (
            {}
            if bilibili is None or bilibili_monitor is None
            else build_portable_bilibili_operations(
                bilibili,
                sessions,
                notify_auth_invalid=bilibili_monitor.notify_auth_invalid,
                refresh_now=bilibili_monitor.manual_refresh,
                features=features,
            )
        ),
    )
    server_status_operations = _catalog_operations(
        catalog,
        (
            {}
            if server_status is None
            else build_portable_server_status_operations(server_status)
        ),
    )
    data_sync_operations = _catalog_operations(
        catalog,
        (
            {}
            if data_sync is None
            else build_portable_data_sync_operations(data_sync, sessions)
        ),
    )
    docker_operations = _catalog_operations(
        catalog,
        (
            {}
            if docker_update is None
            else build_portable_docker_operations(docker_update, sessions)
        ),
    )
    meeting_operations = _catalog_operations(
        catalog,
        build_portable_meeting_operations(meeting_number, meeting_template),
    )
    pet_config_operations = (
        {}
        if pet_config is None or "pet_config.query" not in catalog.command_ids
        else {
            "pet_config.query": build_portable_pet_config_operation(
                pet_config,
                sessions,
                image_command_texts=image_command_texts,
                routing=(
                    PetConfigRouting(pet_config_settings, features)
                    if pet_config_settings is not None
                    else None
                ),
            )
        }
    )

    operations: dict[str, PortableOperation] = {
        "about": build_portable_about_operation(about),
        **seer_operations,
        **team_resource_operations,
        **activity_operations,
        **messaging_operations,
        **sendpic_operations,
        **bilibili_operations,
        **server_status_operations,
        **data_sync_operations,
        **docker_operations,
        **meeting_operations,
        **pet_config_operations,
        **new_content_operations,
        **autocard_operations,
        **countermark_operations,
        **player_operations,
        **identity_link_operations,
        **lucky_skin_operations,
        **rank_operations,
        **rank_admin_operations,
    }
    if OFFICIAL_IDENTITY_INFO_COMMAND_ID in catalog.command_ids:
        operations[OFFICIAL_IDENTITY_INFO_COMMAND_ID] = official_identity_info
    extension_operation = build_player_extension_operation(
        seer.player_detail_extensions,
        player_id_resolver,
        features,
        sessions,
        seer.player,
    )
    for action in seer.player_detail_extensions.actions():
        # A detail action may link to an existing, broader direct command (team).
        if action.command_help_id not in operations:
            operations[action.command_help_id] = extension_operation
    from ironsbot.services.help_menu import build_portable_help_operation

    operations["help"] = build_portable_help_operation(
        contribution_catalog.contributions if contribution_catalog is not None else (),
        catalog,
        features,
        sessions,
        ignored_plugins=ignored_help_plugins,
        command_ids=frozenset(
            {*operations, "help", "ai_chat.group", "ai_chat.private"}
        ),
    )
    return PortableCommandRouter(
        catalog,
        operations,
        features,
        ai=ai,
        ai_intent_actions=ai_intent_actions,
        ai_input_routing=AiInputRoutingService(features, catalog),
        addressed_input_hints=addressed_input_hints,
        admin_notices=admin_notices,
        errors=errors,
        messaging=messaging,
        identity_observer=identity_observer,
        union_identity=union_identity,
        inbound_claims=inbound_claims,
        identity_principals=identity_principals,
        query_sessions=sessions,
        resolved_target_commands=frozenset(
            key
            for key, operation in operations.items()
            if operation is extension_operation
        ),
    )


def _catalog_operations(
    catalog: CommandCatalog,
    operations: Mapping[str, PortableOperation],
) -> dict[str, PortableOperation]:
    return {
        command_id: operation
        for command_id, operation in operations.items()
        if command_id in catalog.command_ids
    }


def _catalog_operation_family(
    catalog: CommandCatalog,
    command_ids: set[str],
    factory: Callable[[], Mapping[str, PortableOperation]],
) -> dict[str, PortableOperation]:
    """Build one optional operation family only when its commands are loaded."""

    if catalog.command_ids.isdisjoint(command_ids):
        return {}
    return _catalog_operations(catalog, factory())


def _command_text(text: str) -> str:
    stripped = text.strip()
    return stripped[1:].strip() if stripped.startswith("/") else stripped
