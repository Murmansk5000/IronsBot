from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from ironsbot.core.platform import reference_digest
from ironsbot.services.bilibili.auth import is_bili_auth_invalid
from ironsbot.services.bilibili.content import (
    CompactedDynamicContent,
    DynamicContentCompactor,
)
from ironsbot.services.bilibili.dynamic_history import save_target_dynamics
from ironsbot.services.bilibili.hydration import (
    DynamicDetailFetcher,
    hydrate_dynamic_item,
)
from ironsbot.services.bilibili.live_models import (
    LiveObservation,
    LiveStatusUnavailableError,
)
from ironsbot.services.bilibili.menu import (
    DYNAMIC_MENU_DEFAULT_LIMIT,
    DynamicDetailSelection,
    DynamicMenuResult,
    build_dynamic_detail_for_selection,
    build_dynamic_menu_text,
    dynamic_record_ids,
)
from ironsbot.services.bilibili.parser import (
    dynamic_content,
    target_dynamics_from_response,
)
from ironsbot.services.bilibili.push import build_dynamic_history_snapshot
from ironsbot.services.bilibili.schedule import AutoCheckState, BoostSlot
from ironsbot.services.seer.external_references import SeerInfoReference

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Coroutine

    from ironsbot.core.bilibili import BiliConfig
    from ironsbot.core.platform import ActorRef, ConversationRef
    from ironsbot.services.bilibili.dynamic_history import (
        BiliDynamicHistoryStore,
        DynamicHistoryRecord,
    )
    from ironsbot.services.bilibili.edit_monitor import BiliEditMonitor
    from ironsbot.services.bilibili.live import BiliLiveMonitor
    from ironsbot.services.bilibili.targets import BiliTargetService
    from ironsbot.services.messaging.image_collage import ImageCollageService
    from ironsbot.services.seer.external_references import SeerInfoReferences

logger = logging.getLogger(__name__)
HTTP_OK = 200


async def _unavailable_dynamic_detail(
    _cookie: str,
    _dynamic_id: str,
) -> BiliFeedResponse:
    return BiliFeedResponse(status_code=0, data={})


class BiliCookieStore(Protocol):
    def load(self) -> str: ...

    def save(self, cookie: str) -> None: ...


async def _unavailable_live_status(_uids: list[int]) -> dict[int, LiveObservation]:
    raise LiveStatusUnavailableError.invalid()


@dataclass(frozen=True, slots=True)
class BiliFeedResponse:
    status_code: int
    data: object


@dataclass(frozen=True, slots=True)
class PreparedDynamicDetail:
    item: dict[str, Any]
    content_override: str | None = None


@dataclass(slots=True)
class BilibiliService:
    config: BiliConfig
    targets: BiliTargetService
    cookie_store: BiliCookieStore
    history: BiliDynamicHistoryStore
    fetch_feed: Callable[[str], Awaitable[BiliFeedResponse]]
    fetch_detail: DynamicDetailFetcher
    spawn: Callable[..., asyncio.Task[Any]]
    content_compactor: DynamicContentCompactor | None = None
    image_collage: ImageCollageService | None = None
    live: BiliLiveMonitor | None = None
    edits: BiliEditMonitor | None = None
    fetch_live: Callable[[list[int]], Awaitable[dict[int, LiveObservation]]] = (
        _unavailable_live_status
    )
    check_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    auto_check_state: AutoCheckState = field(default_factory=AutoCheckState)
    pending_check: bool = field(default=False, init=False)
    pending_regular_check: bool = field(default=False, init=False)
    pending_boost_slots: dict[str, BoostSlot] = field(default_factory=dict, init=False)
    register_delivery: Callable[..., None] | None = None
    external_references: SeerInfoReferences | None = None
    _detail_tasks: dict[str, asyncio.Task[dict[str, Any]]] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )
    _delivery_tasks: dict[str, asyncio.Task[None]] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )
    _history_backfill_attempted: bool = field(default=False, init=False, repr=False)

    def observe_live_preview(self, item: dict[str, Any]) -> None:
        if self.live is not None:
            try:
                self.live.ingest(item)
            except Exception:
                logger.exception("Bilibili live preview persistence failed")

    def observe_edit(self, item: dict[str, Any], pub_ts: int, uid: int) -> None:
        if self.edits is not None:
            self.edits.observe(item, pub_ts, uid)

    async def resolve_dynamic_item(
        self,
        item: dict[str, Any],
        *,
        cookie: str | None = None,
    ) -> dict[str, Any]:
        from ironsbot.services.bilibili.parser import (
            dynamic_body_hydration_reason,
            dynamic_id,
        )

        typed_item = dict(item)
        item_id = dynamic_id(typed_item)
        if not item_id or dynamic_body_hydration_reason(typed_item) is None:
            return typed_item
        task = self._detail_tasks.get(item_id)
        if task is None:
            task = self.spawn(
                hydrate_dynamic_item(
                    typed_item,
                    cookie=self.cookie_store.load() if cookie is None else cookie,
                    fetch_detail=self.fetch_detail,
                ),
                name=f"bilibili-dynamic-detail-{item_id}",
            )
            self._detail_tasks[item_id] = task
        try:
            return await asyncio.shield(task)
        finally:
            if task.done() and self._detail_tasks.get(item_id) is task:
                self._detail_tasks.pop(item_id, None)

    def delivery_in_progress(self, item_id: str) -> bool:
        task = self._delivery_tasks.get(item_id)
        return task is not None and not task.done()

    def spawn_delivery(
        self,
        item_id: str,
        coroutine: Coroutine[Any, Any, None],
    ) -> asyncio.Task[None]:
        task = self.spawn(coroutine, name=f"bilibili-delivery-{item_id}")
        self._delivery_tasks[item_id] = task
        task.add_done_callback(
            lambda finished: self._remove_delivery_task(item_id, finished)
        )
        return task

    def _remove_delivery_task(self, item_id: str, task: asyncio.Task[None]) -> None:
        if self._delivery_tasks.get(item_id) is task:
            self._delivery_tasks.pop(item_id, None)

    async def backfill_recent_empty_bodies(
        self,
        *,
        days: int = 7,
        limit: int = 20,
    ) -> int:
        from ironsbot.services.bilibili.parser import dynamic_body_hydration_reason
        from ironsbot.services.bilibili.push import build_dynamic_history_snapshot

        if self._history_backfill_attempted:
            return 0
        cookie = self.cookie_store.load()
        if not cookie:
            return 0
        self._history_backfill_attempted = True
        cutoff = int(time.time()) - max(days, 0) * 24 * 60 * 60
        updated = 0
        for record in self.history.list(limit=self.config.storage.history_max_items):
            if (
                record.pub_ts < cutoff
                or dynamic_body_hydration_reason(record.item) is None
            ):
                continue
            if updated >= max(limit, 0):
                break
            resolved = await self.resolve_dynamic_item(record.item, cookie=cookie)
            if dynamic_body_hydration_reason(resolved) is not None:
                continue
            self.history.save_snapshot(
                build_dynamic_history_snapshot(
                    resolved,
                    pub_ts=record.pub_ts,
                    author_mid=record.uid,
                    suppression_reason=record.suppression_reason,
                    pushed=record.pushed,
                )
            )
            self.history.clear_summary(record.dynamic_id)
            updated += 1
        return updated

    async def query_dynamic_menu(
        self,
        *,
        actor: ActorRef,
        conversation: ConversationRef,
    ) -> DynamicMenuResult:
        query_uids = self.targets.query_uids(actor, conversation)
        logger.info(
            "Bilibili dynamic menu query: platform=%s actor_kind=%s actor_ref=%s "
            "conversation_kind=%s conversation_ref=%s uids=%s",
            actor.platform.value,
            actor.kind,
            reference_digest(actor.id),
            conversation.kind,
            reference_digest(conversation.id),
            query_uids,
        )
        if not query_uids:
            return DynamicMenuResult(status="no_accounts")

        auth_invalid = False
        target_dynamics = []
        try:
            feed = await self.fetch_feed(self.cookie_store.load())
        except Exception as error:  # noqa: BLE001 - keep persisted history available
            logger.warning(
                "Bilibili history refresh failed; reading local cache: %s",
                type(error).__name__,
            )
        else:
            auth_invalid = is_bili_auth_invalid(feed.status_code, feed.data)
            if feed.status_code == HTTP_OK and not auth_invalid:
                target_dynamics = target_dynamics_from_response(
                    feed.data,
                    query_uids,
                    newest_first=True,
                )
        if target_dynamics:
            save_target_dynamics(
                self.history,
                target_dynamics,
                suppress_patterns=self.config.filters.suppress_push_patterns,
            )

        records = self.history.list(
            limit=DYNAMIC_MENU_DEFAULT_LIMIT,
            uids=query_uids,
        )
        if not records:
            return DynamicMenuResult(
                status="auth_invalid" if auth_invalid else "no_history",
                auth_invalid=auth_invalid,
            )

        prompt = build_dynamic_menu_text(records)
        if self.external_references is not None:
            prompt = self.external_references.append(
                prompt, SeerInfoReference.BILIBILI_HISTORY
            )
        return DynamicMenuResult(
            status="ok",
            dynamic_ids=tuple(dynamic_record_ids(records)),
            prompt=prompt,
            auth_invalid=auth_invalid,
        )

    def select_dynamic(
        self,
        cached_ids: list[object],
        raw_text: str,
    ) -> DynamicDetailSelection:
        return build_dynamic_detail_for_selection(
            self.history,
            cached_ids,
            raw_text,
        )

    async def prepare_dynamic_detail(
        self,
        record: DynamicHistoryRecord,
    ) -> PreparedDynamicDetail:
        """Hydrate and compact one history item through shared services."""
        item = await self.resolve_dynamic_item(record.item)
        if item != record.item:
            self.history.save_snapshot(
                build_dynamic_history_snapshot(
                    item,
                    pub_ts=record.pub_ts,
                    author_mid=record.uid,
                    suppression_reason=record.suppression_reason,
                    pushed=record.pushed,
                )
            )
            self.history.clear_summary(record.dynamic_id)
        current = self.history.get(record.dynamic_id) or record
        from ironsbot.services.bilibili.parser import (
            dynamic_body_hydration_reason,
            dynamic_delivery_content,
        )

        if dynamic_body_hydration_reason(item) in {
            "truncated",
            "truncated_article",
        }:
            return PreparedDynamicDetail(item, dynamic_delivery_content(item))
        if current.summary:
            persisted = CompactedDynamicContent(
                text=current.summary,
                generated_by_ai=current.summary_generated_by_ai,
            )
            return PreparedDynamicDetail(item, persisted.display_text)
        if self.content_compactor is None:
            return PreparedDynamicDetail(item)
        compacted = await self.content_compactor.compact(dynamic_content(item))
        if compacted is None:
            return PreparedDynamicDetail(item)
        self.history.save_summary(
            record.dynamic_id,
            compacted.text,
            generated_by_ai=compacted.generated_by_ai,
        )
        return PreparedDynamicDetail(item, compacted.display_text)
