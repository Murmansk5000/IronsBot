# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, TypeVar

from ironsbot.core.platform import reference_digest
from ironsbot.core.semantic_requests import (
    ActionDefinition,
    SemanticRequest,
    SemanticRequestSource,
    SemanticTarget,
)
from ironsbot.services.operations.headless_errors import (
    DisconnectedError,
    NotLoggedInError,
    SocketRecvError,
)
from ironsbot.services.seer.data import DataUnavailableError
from ironsbot.services.seer.external_references import peak_rank_reference
from ironsbot.services.seer.ids import (
    PLAYER_ID_ERROR_MESSAGE,
    is_valid_player_id,
)
from ironsbot.services.seer.peak_modes import PEAK_MODES
from ironsbot.services.seer.player_query_limits import (
    PlayerQueryQuotaExceededError,
)
from ironsbot.services.seer.player_request_protection import (
    PlayerRequestBusyError,
    PlayerRequestPausedError,
    PlayerRequestReconnectError,
    player_request_protection_message,
)
from ironsbot.services.seer.rank_list_formatting import timestamp_text
from ironsbot.services.seer.rank_list_global_messages import (
    format_global_rank_message,
)
from ironsbot.services.seer.rank_list_messages import format_local_rank_message
from ironsbot.services.seer.rank_list_models import (
    GLOBAL_RANKS,
    LOCAL_RANKS,
    RankListPreparedReply,
    RankListSelection,
)
from ironsbot.services.seer.rank_list_score_messages import (
    format_global_rank_score_message,
    score_player_items_for_display,
)
from ironsbot.services.seer.rank_pagination import RankPageConflictError
from ironsbot.services.seer.rank_player_query import (
    RankPlayerQueryResult,
    fetch_cached_rank_player_result,
    fetch_rank_player_result,
)
from ironsbot.services.seer.rank_ranges import (
    MAX_LOCAL_RANK_POSITION,
    MAX_RANK_POSITION,
    RankRangeError,
    range_completion,
    range_failure,
    validate_rank_interval,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from ironsbot.core.platform import ActorRef, ConversationRef
    from ironsbot.services.operations.headless import (
        HeadlessGame,
        HeadlessService,
    )
    from ironsbot.services.seer.external_references import SeerInfoReferences
    from ironsbot.services.seer.local_rank import LocalRankService
    from ironsbot.services.seer.player_query_limits import PlayerQueryQuotaService
    from ironsbot.services.seer.player_request_protection import (
        PlayerRequestProtectionService,
    )
    from ironsbot.services.seer.rank import RankService
    from ironsbot.services.seer.rank_display import RankDisplayService
    from ironsbot.services.seer.rank_list_models import (
        RankListCommand,
        RankPlayerCommand,
        RankScoreCommand,
    )
    from ironsbot.services.seer.rank_models import RankLookupResult

    PlayerErrorFormatter = Callable[
        [int, SocketRecvError | NotLoggedInError | DisconnectedError],
        str,
    ]

logger = logging.getLogger(__name__)
T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class RankQueryPolicy:
    player_error: PlayerErrorFormatter
    player_timeout_seconds: float


@dataclass(frozen=True, slots=True)
class RankPlayerPreparedReply:
    message: str
    on_delivered: Callable[[], None] | None = None
    lookup: RankLookupResult | None = None
    request_succeeded: bool = True

    def delivered(self) -> None:
        if self.on_delivered is not None:
            self.on_delivered()


class RankQueryService:
    def __init__(  # noqa: PLR0913 - composed rank query dependencies
        self,
        rank: RankService,
        local_rank: LocalRankService,
        display: RankDisplayService,
        headless: HeadlessService,
        policy: RankQueryPolicy,
        quotas: PlayerQueryQuotaService | None = None,
        requests: PlayerRequestProtectionService | None = None,
        *,
        external_references: SeerInfoReferences | None = None,
    ) -> None:
        self._rank = rank
        self._local_rank = local_rank
        self._display = display
        self._headless = headless
        self._policy = policy
        self._quotas = quotas
        self._requests = requests
        self._external_references = external_references

    def _with_peak_reference(self, message: str, rank_key: str) -> str:
        if self._external_references is not None:
            for mode, facts in PEAK_MODES.items():
                if rank_key == f"{facts.name}段位":
                    return self._external_references.append(
                        message,
                        peak_rank_reference(peak_type=mode.value, category="player"),
                    )
        return message

    def default_limit(self, conversation: ConversationRef | None) -> int:
        return self._display.limit_for_conversation(conversation)

    async def list(
        self,
        command: RankListCommand,
        *,
        actor: ActorRef | None = None,
        conversation: ConversationRef | None = None,
    ) -> str:
        return (
            await self.prepare_list(
                command,
                actor=actor,
                conversation=conversation,
            )
        ).message

    async def prepare_list(
        self,
        command: RankListCommand,
        *,
        actor: ActorRef | None = None,
        conversation: ConversationRef | None = None,
    ) -> RankListPreparedReply:
        try:
            validate_rank_interval(
                command.start_rank,
                command.end_rank,
                maximum=MAX_LOCAL_RANK_POSITION
                if command.kind == "local"
                else MAX_RANK_POSITION,
            )
            if command.kind == "local":
                return self._local_message(command)
            return await self._run_headless_request(
                lambda: self._global_message(
                    self._headless.get_game(),
                    command,
                    conversation=conversation,
                ),
                actor=actor,
                label="榜单查询",
            )
        except (
            NotLoggedInError,
            DisconnectedError,
            ConnectionError,
            TimeoutError,
            SocketRecvError,
        ) as error:
            return self._offline_range_message(command, error)
        except _PLAYER_REQUEST_ERRORS as error:
            return RankListPreparedReply(
                player_request_protection_message(error), request_succeeded=False
            )
        except (RankPageConflictError, DataUnavailableError, RankRangeError) as error:
            return RankListPreparedReply(str(error), request_succeeded=False)
        except ValueError as error:
            return RankListPreparedReply(
                range_failure(command.start_rank, command.end_rank, error),
                request_succeeded=False,
            )

    def _offline_range_message(
        self, command: RankListCommand, error: Exception
    ) -> RankListPreparedReply:
        unavailable = RankListPreparedReply(
            range_failure(command.start_rank, command.end_rank, error)
            + "\n游戏连接暂不可用，且没有可用的榜单缓存。",
            request_succeeded=False,
        )
        if command.kind == "local":
            return unavailable
        spec = self._rank.get_spec(command.rank_key)
        if self._rank.spec_needs_sub_key(spec):
            return unavailable
        result = self._rank.cached_visible_range_result(
            rank_key=command.rank_key,
            key=spec.key,
            sub_key=spec.sub_key,
            start_rank=command.start_rank,
            count=command.limit,
            allow_stale=True,
        )
        if result is None or not result.items or result.fetched_at is None:
            return unavailable
        return RankListPreparedReply(
            "⚠️ 游戏连接暂不可用，以下为历史缓存。\n"
            + format_global_rank_message(
                spec,
                result.items,
                timestamp=timestamp_text(result.fetched_at),
                start_rank=command.start_rank,
                requested_count=command.limit,
                ranks=result.ranks,
            ),
            request_succeeded=False,
        )

    async def score(
        self,
        command: RankScoreCommand,
        *,
        conversation: ConversationRef | None,
        actor: ActorRef | None = None,
    ) -> str:
        return (
            await self.prepare_score(
                command,
                conversation=conversation,
                actor=actor,
            )
        ).message

    async def prepare_score(
        self,
        command: RankScoreCommand,
        *,
        conversation: ConversationRef | None,
        actor: ActorRef | None = None,
    ) -> RankListPreparedReply:
        try:
            return await self._run_headless_request(
                lambda: self._score_message(
                    self._headless.get_game(),
                    command,
                    display_limit=self.default_limit(conversation),
                    conversation=conversation,
                ),
                actor=actor,
                label="榜单分数查询",
            )
        except _PLAYER_REQUEST_ERRORS as error:
            return RankListPreparedReply(
                player_request_protection_message(error), request_succeeded=False
            )
        except (RankPageConflictError, DataUnavailableError) as error:
            return RankListPreparedReply(str(error), request_succeeded=False)

    async def player(
        self,
        command: RankPlayerCommand,
        *,
        actor: ActorRef | None = None,
        conversation: ConversationRef | None = None,
    ) -> str:
        prepared = await self.prepare_player(
            command,
            actor=actor,
            conversation=conversation,
        )
        prepared.delivered()
        return prepared.message

    async def prepare_player(  # noqa: PLR0911
        self,
        command: RankPlayerCommand,
        *,
        actor: ActorRef | None = None,
        conversation: ConversationRef | None = None,
    ) -> RankPlayerPreparedReply:
        """Prepare a player-rank reply without committing delivery quota."""

        spec = GLOBAL_RANKS[command.rank_key]
        if not is_valid_player_id(command.player_id):
            return RankPlayerPreparedReply(
                PLAYER_ID_ERROR_MESSAGE, request_succeeded=False
            )
        quota_message = self._check_player_quota(command, actor)
        if quota_message:
            cached = fetch_cached_rank_player_result(
                self._rank,
                command=command,
            )
            if cached is not None:
                return RankPlayerPreparedReply(
                    self._with_peak_reference(
                        f"{cached.message}\n\n⚠️ 今日查询额度已用完，以上为缓存数据。",
                        command.rank_key,
                    )
                )
            return RankPlayerPreparedReply(quota_message, request_succeeded=False)
        anchor_only = bool(quota_message)
        try:
            result = await self._run_headless_request(
                lambda: self._fetch_player_message(
                    command,
                    actor,
                    conversation=conversation,
                    anchor_only=anchor_only,
                ),
                actor=actor,
                label="榜单玩家查询",
                semantic_request=SemanticRequest(
                    action=ActionDefinition(
                        f"seer.rank.player.{command.rank_key}",
                        f"{spec.title}玩家查询",
                    ),
                    target=SemanticTarget(
                        key=str(command.player_id),
                        display=f"米米号 {command.player_id}",
                    ),
                    source=SemanticRequestSource.DIRECT,
                ),
            )
        except PlayerQueryQuotaExceededError as error:
            return RankPlayerPreparedReply(error.message, request_succeeded=False)
        except _PLAYER_REQUEST_ERRORS as error:
            return RankPlayerPreparedReply(
                player_request_protection_message(error), request_succeeded=False
            )
        except TimeoutError:
            return RankPlayerPreparedReply(
                f"❌ {spec.title}玩家查询超时，请稍后再试。", request_succeeded=False
            )
        except (SocketRecvError, NotLoggedInError, DisconnectedError) as error:
            return RankPlayerPreparedReply(
                self._policy.player_error(command.player_id, error),
                request_succeeded=False,
            )
        except Exception as error:  # noqa: BLE001
            return RankPlayerPreparedReply(
                f"❌ {spec.title}玩家查询失败：{error}", request_succeeded=False
            )
        if quota_message:
            return RankPlayerPreparedReply(
                self._with_peak_reference(result.message, command.rank_key)
                if result.lookup.cost.lightweight_confirmed
                else quota_message
            )
        should_record_quota = (
            result.lookup.failure is None
            and not result.lookup.cost.lightweight_confirmed
        )
        return RankPlayerPreparedReply(
            self._with_peak_reference(result.message, command.rank_key)
            if result.lookup.failure is None
            else result.message,
            on_delivered=(
                partial(self._record_successful_player_quota, command, actor)
                if should_record_quota
                else None
            ),
            lookup=result.lookup,
            request_succeeded=result.lookup.failure is None,
        )

    async def _fetch_player_message(
        self,
        command: RankPlayerCommand,
        actor: ActorRef | None,
        *,
        conversation: ConversationRef | None,
        anchor_only: bool,
    ) -> RankPlayerQueryResult:
        quota_message = self._check_player_quota(command, actor)
        if quota_message and not anchor_only:
            raise PlayerQueryQuotaExceededError(quota_message)
        return await asyncio.wait_for(
            self._player_message(
                self._headless.get_game(),
                command,
                conversation=conversation,
                anchor_only=anchor_only,
            ),
            timeout=self._policy.player_timeout_seconds,
        )

    def set_display_limit(
        self,
        *,
        conversation: ConversationRef | None,
        actor: ActorRef,
        can_manage: bool,
        limit: int,
    ) -> str:
        if conversation is None or conversation.kind != "group":
            return "❌ 这个设置只能在群聊中修改。"
        if not can_manage:
            return "❌ 只有本群群主、管理员或超级管理员可以修改榜单默认显示条数。"
        max_limit = self._display.config.max_display_limit
        if limit < 1 or limit > max_limit:
            return f"❌ 榜单默认显示条数必须在 1~{max_limit} 之间，当前输入：{limit}。"
        self._display.set_conversation_limit(conversation, actor, limit)
        return f"✅ 本群榜单默认显示条数已设置为 {limit} 名。"

    async def _global_message(
        self,
        game: HeadlessGame,
        command: RankListCommand,
        *,
        conversation: ConversationRef | None,
    ) -> RankListPreparedReply:
        spec = self._rank.get_spec(command.rank_key)
        if self._rank.spec_needs_sub_key(spec):
            return RankListPreparedReply("❌找不到当前巅峰赛季数据。")
        count = command.limit
        with game.operations.track(
            "榜单查询",
            (
                f"{spec.title} 第 "
                f"{command.start_rank}-{command.start_rank + count - 1}名"
            ),
            source="榜单查询",
            conversation=conversation,
        ):
            result = await self._rank.fetch_visible_range_result(
                game,
                rank_key=command.rank_key,
                key=spec.key,
                sub_key=spec.sub_key,
                start_rank=command.start_rank,
                count=count,
            )
        message = format_global_rank_message(
            spec,
            result.items,
            timestamp=timestamp_text(result.fetched_at),
            start_rank=command.start_rank,
            requested_count=count,
            ranks=result.ranks,
        ) + (
            "\n"
            + range_completion(
                command.start_rank,
                command.end_rank - command.start_rank + 1,
                count,
                len(result.items),
                incomplete_reason=result.incomplete_reason
                or "部分位置被榜单过滤规则排除。",
            )
            if command.requested_end_rank is not None or len(result.items) < count
            else ""
        )
        return RankListPreparedReply(
            self._with_peak_reference(message, command.rank_key)
            if result.items
            else message,
            tuple(
                RankListSelection(
                    rank=result.ranks[offset]
                    if result.ranks is not None
                    else command.start_rank + offset,
                    player_id=item.id,
                    nick=item.nick,
                )
                for offset, item in enumerate(result.items)
            ),
            request_succeeded=bool(result.items),
        )

    async def _score_message(
        self,
        game: HeadlessGame,
        command: RankScoreCommand,
        *,
        display_limit: int,
        conversation: ConversationRef | None,
    ) -> RankListPreparedReply:
        spec = self._rank.get_spec(command.rank_key)
        if spec.score_format == "completion_time":
            return RankListPreparedReply(f"{spec.title}不支持按分数反查。")
        if self._rank.spec_needs_sub_key(spec):
            return RankListPreparedReply("❌找不到当前巅峰赛季数据。")
        with game.operations.track(
            "榜单分数查询",
            f"{spec.title} {command.score}{spec.unit}",
            source="榜单分数查询",
            conversation=conversation,
        ):
            result = await self._rank.fetch_score_segment(
                game,
                key=spec.key,
                sub_key=spec.sub_key,
                title=spec.title,
                score_name=spec.unit,
                target_score=command.score,
                rank_key=command.rank_key,
                sample_limit=display_limit,
            )
        logger.info(
            "rank score lookup completed: title=%s key=%s sub_key=%s "
            "score=%s items=%s total=%s boundary=%s searched_limit=%s "
            "truncated=%s",
            spec.title,
            spec.key,
            spec.sub_key,
            command.score,
            len(result.items),
            result.total_count,
            result.boundary_score,
            result.searched_limit,
            result.truncated,
        )
        shown = score_player_items_for_display(result, display_limit)
        return RankListPreparedReply(
            self._with_peak_reference(
                format_global_rank_score_message(
                    spec,
                    result,
                    timestamp=timestamp_text(result.fetched_at),
                    display_limit=display_limit,
                ),
                command.rank_key,
            ),
            tuple(
                RankListSelection(
                    rank=item.rank_index + 1,
                    player_id=item.id,
                    nick=item.nick,
                )
                for item in shown
            ),
        )

    async def _player_message(
        self,
        game: HeadlessGame,
        command: RankPlayerCommand,
        *,
        conversation: ConversationRef | None,
        anchor_only: bool,
    ) -> RankPlayerQueryResult:
        spec = self._rank.get_spec(command.rank_key)
        with game.operations.track(
            "榜单玩家查询",
            f"{spec.title} 米米号 {command.player_id}",
            source="榜单玩家查询",
            conversation=conversation,
        ):
            return await fetch_rank_player_result(
                self._rank,
                self._local_rank,
                game,
                command=command,
                anchor_only=anchor_only,
            )

    def _local_message(self, command: RankListCommand) -> RankListPreparedReply:
        spec = LOCAL_RANKS[command.rank_key]
        season_sub_key = (
            self._rank.get_spec(command.rank_key).sub_key
            if (global_spec := GLOBAL_RANKS.get(command.rank_key)) is not None
            and global_spec.beast_metric
            else self._rank.current_peak_sub_key()
            if spec.season_limited
            else None
        )
        if spec.season_limited and season_sub_key is None:
            return RankListPreparedReply("当前赛季数据不可用。", ())
        entries, sample_count = self._local_rank.entries(
            spec.metric_key,
            limit=command.limit,
            start_rank=command.start_rank,
            season_sub_key=season_sub_key,
        )
        return RankListPreparedReply(
            format_local_rank_message(
                spec,
                entries,
                sample_count=sample_count,
                season_sub_key=(
                    str(season_sub_key) if season_sub_key is not None else None
                ),
                start_rank=command.start_rank,
                requested_count=command.limit,
            )
            + (
                "\n"
                + range_completion(
                    command.start_rank,
                    command.end_rank - command.start_rank + 1,
                    command.limit,
                    len(entries),
                    incomplete_reason="本地样本不足。",
                )
                if command.requested_end_rank is not None
                else ""
            ),
            tuple(
                RankListSelection(
                    rank=entry.rank,
                    player_id=entry.user_id,
                    nick=entry.nick,
                )
                for entry in entries
            ),
        )

    def _check_player_quota(
        self,
        command: RankPlayerCommand,
        actor: ActorRef | None,
    ) -> str:
        if self._quotas is None or actor is None:
            return ""
        decision = self._quotas.check(
            actor=actor,
            player_id=command.player_id,
            action_key=f"rank:{command.rank_key}",
        )
        return "" if decision.allowed else decision.message

    def _record_player_quota(
        self,
        command: RankPlayerCommand,
        actor: ActorRef | None,
    ) -> str:
        if self._quotas is None or actor is None:
            return ""
        decision = self._quotas.consume(
            actor=actor,
            player_id=command.player_id,
            action_key=f"rank:{command.rank_key}",
        )
        return "" if decision.allowed else decision.message

    def _record_successful_player_quota(
        self,
        command: RankPlayerCommand,
        actor: ActorRef | None,
    ) -> None:
        quota_message = self._record_player_quota(command, actor)
        if quota_message and actor is not None:
            logger.warning(
                "rank player quota changed before successful record: "
                "actor_ref=%s player=%s rank_key=%s",
                reference_digest(actor.id),
                command.player_id,
                command.rank_key,
            )

    async def _run_headless_request(
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        actor: ActorRef | None,
        label: str,
        semantic_request: SemanticRequest | None = None,
    ) -> T:
        if self._requests is None:
            return await operation()
        return await self._requests.run(
            operation,
            actor=actor,
            label=label,
            semantic_request=semantic_request,
        )


_PLAYER_REQUEST_ERRORS = (
    PlayerRequestBusyError,
    PlayerRequestPausedError,
    PlayerRequestReconnectError,
)
