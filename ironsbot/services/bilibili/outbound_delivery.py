# SPDX-License-Identifier: MIT
"""Platform-neutral delivery for monitored Bilibili dynamics."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from ironsbot.core.delivery_attempt import (
    controlled_delivery,
    delivery_round,
    reuse_media_uploads,
)
from ironsbot.core.outbound import (
    BinaryImagePart,
    DeliveryFailureKind,
    MessagePart,
    OutboundMessage,
    SendResult,
    TextPart,
)
from ironsbot.core.platform import ConversationRef, Platform, reference_digest
from ironsbot.services.bilibili import delivery_logging as diagnostics
from ironsbot.services.bilibili import delivery_notices, image_messages
from ironsbot.services.bilibili.conversation_queue import (
    dispatch_entry,
    settle_turn,
    submit_delivery,
    wake_ready,
)
from ironsbot.services.bilibili.delivery_ledger import StageMessenger
from ironsbot.services.bilibili.delivery_lifecycle import (
    OrderedStages,
    drain_owned_workers,
)
from ironsbot.services.bilibili.delivery_preparation import (
    bounded_preparation,
    preparation_failure,
    prepare_frozen_text,
)
from ironsbot.services.bilibili.delivery_rounds import DynamicRetryPlan
from ironsbot.services.bilibili.delivery_targets import (
    canonical_targets,
    pending_targets,
)
from ironsbot.services.bilibili.edit_delivery import (
    prepare_edit_media,
    prepare_edit_text,
    suppress_invisible_edit,
)
from ironsbot.services.bilibili.image_messages import (
    prepare_dynamic_image_message as prepare_dynamic_image_message,  # noqa: PLC0414 - public helper export
)
from ironsbot.services.bilibili.link_message import render_dynamic_link_message
from ironsbot.services.bilibili.media_preparation import prepare_shared_media
from ironsbot.services.bilibili.parser import (
    dynamic_body_hydration_reason,
    dynamic_content,
    dynamic_delivery_content,
    item_author_name,
)
from ironsbot.services.bilibili.preferences import (
    bili_stage_subscription_key,
)
from ironsbot.services.bilibili.revisions import delivery_key, revision_meta
from ironsbot.services.bilibili.stage_subscriptions import DynamicStagePolicy
from ironsbot.services.messaging.proactive_delivery import (
    ProactiveDeliveryRequest,
    append_outbound_text_once,
)

if TYPE_CHECKING:
    from ironsbot.core.tasks import TaskSpawner
    from ironsbot.services.bilibili.content import DynamicContentCompactor
    from ironsbot.services.bilibili.delivery_ledger import DynamicDeliveryLedger
    from ironsbot.services.bilibili.dynamic_history import BiliDynamicHistoryStore
    from ironsbot.services.bilibili.edit_rendering import BiliEditRenderer
    from ironsbot.services.bilibili.target_models import BiliPushTargets
    from ironsbot.services.messaging.admin_notice import AdminNoticeService
    from ironsbot.services.messaging.image_collage import ImageCollageService
    from ironsbot.services.messaging.proactive_delivery import (
        ProactiveDeliverySummary,
        ProactiveMessageDelivery,
    )
    from ironsbot.services.messaging.subscriptions import PushSubscriptionRepository


FULL_DYNAMIC_PUSH_ACTION = "Bilibili dynamic content push"
LINK_DYNAMIC_PUSH_ACTION = "Bilibili dynamic link push"
BILI_PUSH_ADMIN_HINT = (
    "群主/管理员可发送：B站账号 / B站推送模式 <账号别名|公开昵称|UID> <内容|链接|默认>"
)
BILI_PUSH_ADMIN_HINT_KEY = "bilibili_admin_hint"
DYNAMIC_HISTORY_HINT = "回复“动态”查询历史动态"
CATEGORY_SUBSCRIPTION_HINT = "发送 TD 可按标签管理动态订阅。"
CATEGORY_SUBSCRIPTION_HINT_KEY = "bilibili_category_subscription_hint"
DYNAMIC_PUSH_INTERVAL_SECONDS = 0.0
FULL_DYNAMIC_CONTENT_FAILURE_SUBSCRIPTION_KEY = "admin_notice"
FULL_DYNAMIC_CONTENT_FAILURE_ACTION = "Bilibili dynamic content delivery failure"

HistoryQueryChecker = Callable[[ConversationRef], bool]
_LOGGER = logging.getLogger(__name__)
FailureKey = tuple[ConversationRef, str]
_LARGE_IMAGE_BYTES = 8 * 1024**2
_LARGE_IMAGE_UPLOAD_LIMIT = 4


@dataclass(frozen=True, slots=True)
class BilibiliDynamicOutboundSender:
    """Send dynamic text and remote images through the shared outbound port."""

    delivery: ProactiveMessageDelivery
    subscriptions: PushSubscriptionRepository
    content_compactor: DynamicContentCompactor | None = None
    history: BiliDynamicHistoryStore | None = None
    can_query_history: HistoryQueryChecker | None = None
    admin_notices: AdminNoticeService | None = None
    has_category_subscriptions: Callable[[int], bool] | None = None
    category_labels: Callable[[int, tuple[str, ...]], tuple[str, ...]] | None = None
    account_name: Callable[[int], str | None] | None = None
    image_collage: ImageCollageService | None = None
    combine_images: bool = True
    ledger: DynamicDeliveryLedger | None = None
    spawn: TaskSpawner | None = None
    edit_renderer: BiliEditRenderer | None = None
    stage_eligible: (
        Callable[[ConversationRef, int, str, tuple[str, ...]], bool] | None
    ) = None

    async def send(  # noqa: PLR0913 - public frozen delivery identity
        self,
        item: dict[str, Any],
        pub_ts: int,
        author_mid: int,
        targets: BiliPushTargets,
        categories: tuple[str, ...] = (),
        *,
        resume: bool = False,
    ) -> None:
        await submit_delivery(
            self,
            {
                "item": item,
                "pub_ts": pub_ts,
                "uid": author_mid,
                "targets": targets,
                "categories": categories,
            },
            resume=resume,
        )

    def enqueue(
        self,
        item: dict[str, Any],
        pub_ts: int,
        author_mid: int,
        targets: BiliPushTargets,
        categories: tuple[str, ...] = (),
    ) -> None:
        if self.ledger is not None:
            self.ledger.prepare(
                item,
                pub_ts,
                author_mid,
                canonical_targets(self.delivery.private_routes, targets),
                categories,
            )

    async def send_queued(self, entry: dict[str, Any]) -> None:
        await dispatch_entry(self, entry)

    async def _send_owned(  # noqa: C901, PLR0913, PLR0915 - ordered independent target stages
        self,
        item: dict[str, Any],
        pub_ts: int,
        author_mid: int,
        targets: BiliPushTargets,
        categories: tuple[str, ...] = (),
        *,
        resume: bool = False,
    ) -> None:
        dynamic_id = delivery_key(item)
        started = diagnostics.push_started(
            dynamic_id, author_mid, targets, resume=resume
        )
        subscription_key = bili_stage_subscription_key(author_mid, "link")
        link_message = render_dynamic_link_message(
            item,
            pub_ts,
            fallback_name=self.account_name(author_mid) if self.account_name else None,
        )
        if link_message is None:
            return
        if categories:
            labels = (
                self.category_labels(author_mid, categories)
                if self.category_labels is not None
                else categories
            )
            link_message = OutboundMessage(
                (TextPart("🏷️ 标签：" + " / ".join(labels) + "\n"), *link_message.parts)
            )

        failures: dict[FailureKey, SendResult] = (
            {
                (target, stage): result
                for target, stage, result in self.ledger.failures(dynamic_id)
            }
            if resume and self.ledger is not None
            else {}
        )
        stage_policy = DynamicStagePolicy(
            self.subscriptions,
            self.ledger,
            dynamic_id,
            author_mid,
            categories,
            self.stage_eligible,
            failures,
        )
        if await suppress_invisible_edit(self, item, targets, stage_policy):
            return
        full_targets = targets
        # Keep disabled targets in the round so their durable retries can be
        # terminally skipped rather than resurrected when a switch is reopened.
        link_targets = [
            *targets.link_group_conversations,
            *targets.link_private_conversations,
        ]

        text_targets = stage_policy.full_targets(full_targets, "text")
        text_targets = pending_targets(self.ledger, text_targets, dynamic_id, "text")
        image_targets = stage_policy.full_targets(full_targets, "image")
        image_targets = pending_targets(self.ledger, image_targets, dynamic_id, "image")
        text_task = (
            asyncio.gather(
                bounded_preparation(
                    prepare_frozen_text(
                        self.ledger,
                        dynamic_id,
                        lambda: self._prepare_text_message(item),
                    )
                )
            )
            if text_targets.has_targets
            else None
        )
        image_task: asyncio.Future[tuple[OutboundMessage | None]] | None = None
        full_conversations = tuple(
            dict.fromkeys(
                (
                    *full_targets.full_group_conversations,
                    *full_targets.full_private_conversations,
                )
            )
        )
        text_conversations = frozenset(
            (
                *text_targets.full_group_conversations,
                *text_targets.full_private_conversations,
            )
        )
        image_conversations = frozenset(
            (
                *image_targets.full_group_conversations,
                *image_targets.full_private_conversations,
            )
        )
        completed: set[FailureKey] = set()
        ordered = OrderedStages(
            self.ledger, dynamic_id, failures, completed, spawn=self.spawn
        )
        preparation_rounds: dict[str, int] = {}
        large_image_slots = asyncio.Semaphore(_LARGE_IMAGE_UPLOAD_LIMIT)
        stage_allowed = stage_policy.allowed

        async def prepared_message(stage: str) -> OutboundMessage | None:
            nonlocal image_task, text_task
            if stage == "image" and image_task is None:
                image_task = asyncio.gather(
                    self._prepare_frozen_images(item, dynamic_id)
                )
            task = image_task if stage == "image" else text_task
            if task is None:
                return None
            if (
                stage in preparation_rounds
                and preparation_rounds[stage] != delivery_round.get()
                and task.done()
                and not task.cancelled()
                and task.exception() is not None
            ):
                task = asyncio.gather(
                    bounded_preparation(self._prepare_frozen_images(item, dynamic_id))
                    if stage == "image"
                    else bounded_preparation(
                        prepare_frozen_text(
                            self.ledger,
                            dynamic_id,
                            lambda: self._prepare_text_message(item),
                        )
                    )
                )
                if stage == "image":
                    image_task = task
                else:
                    text_task = task
            try:
                return (await task)[0]
            except Exception as error:
                if (
                    stage == "image"
                    and preparation_rounds.get(stage) != delivery_round.get()
                ):
                    diagnostics.preparation_failed(dynamic_id, error)
                preparation_rounds[stage] = delivery_round.get()
                raise

        def eligible(conversation: ConversationRef, stage: str) -> bool:
            if self.ledger is not None:
                return self.ledger.unattempted(dynamic_id, conversation, stage)
            previous = failures.get((conversation, stage))
            return (conversation, stage) not in completed and (
                previous is None
                or previous.failure_kind is DeliveryFailureKind.RETRYABLE
            )

        def image_preparation_failed(
            conversation: ConversationRef, error: Exception
        ) -> None:
            failure = preparation_failure(error)
            if self.ledger is not None:
                if failure.failure_kind is DeliveryFailureKind.PERMANENT:
                    self.ledger.fail_media(dynamic_id, conversation, failure)
                elif self.ledger.claim(dynamic_id, conversation, "image"):
                    self.ledger.finish(dynamic_id, conversation, "image", failure)
            failures[(conversation, "image")] = failure

        async def send_image_unit(
            conversation: ConversationRef,
            stage: str,
            part: MessagePart,
            *,
            limited: bool,
        ) -> None:
            async def send_part() -> None:
                await self._send_content(
                    OutboundMessage((part,)),
                    conversation,
                    failures,
                    dynamic_id=dynamic_id,
                    stage=stage,
                )

            if limited:
                await ordered.run_admitted(
                    conversation,
                    stage,
                    send_part,
                    large_image_slots,
                    allowed=lambda: (
                        stage_allowed(conversation, "image")
                        and eligible(conversation, stage)
                    ),
                )
            else:
                await ordered.run(conversation, stage, send_part)
            ordered.record_completion(conversation, stage)

        async def send_images(conversation: ConversationRef) -> None:
            if (
                not stage_allowed(conversation, "image")
                or conversation not in image_conversations
            ):
                return
            try:

                async def prepare_image() -> None:
                    nonlocal image_message
                    image_message = await prepared_message("image")

                image_message: OutboundMessage | None = None
                await ordered.run(conversation, "image", prepare_image)
            except Exception as error:  # noqa: BLE001 - preparation cannot submit messages
                image_preparation_failed(conversation, error)
                return
            if image_message is None or not stage_allowed(conversation, "image"):
                return
            if ordered.failed(conversation, "image"):
                return
            limited = (
                conversation.platform is Platform.QQ_OFFICIAL
                and sum(
                    len(part.content)
                    for part in image_message.parts
                    if isinstance(part, BinaryImagePart)
                )
                >= _LARGE_IMAGE_BYTES
            )
            if self.ledger is None or self.ledger.image_units(
                dynamic_id,
                conversation,
                len(image_message.parts),
                separate_upload_budget=limited,
            ):
                failures.pop((conversation, "image"), None)
            for index, part in enumerate(image_message.parts, 1):
                stage = f"image:{index}"
                if eligible(conversation, stage):
                    await send_image_unit(conversation, stage, part, limited=limited)
                if not ordered.advance(conversation, stage) or not stage_allowed(
                    conversation, "image"
                ):
                    break  # Preserve image order across retry rounds and restarts.

        async def send_text(conversation: ConversationRef) -> None:
            if not stage_allowed(conversation, "text"):
                return
            if text_task is None:
                if self.ledger is not None:
                    self.ledger.skip_stage(dynamic_id, conversation, "text")
                return
            if conversation not in text_conversations or not eligible(
                conversation, "text"
            ):
                return

            async def prepare_and_send() -> None:
                message = await prepared_message("text")
                if message is not None and stage_allowed(conversation, "text"):
                    await self._send_content(
                        message,
                        conversation,
                        failures,
                        dynamic_id=dynamic_id,
                        stage="text",
                    )
                elif self.ledger is not None:
                    self.ledger.skip_stage(dynamic_id, conversation, "text")

            try:
                await ordered.run(conversation, "text", prepare_and_send)
            except Exception as error:  # noqa: BLE001 - preparation failure is unsent
                failure = preparation_failure(error)
                if self.ledger is not None and self.ledger.claim(
                    dynamic_id, conversation, "text"
                ):
                    self.ledger.finish(dynamic_id, conversation, "text", failure)
                failures[(conversation, "text")] = failure
            ordered.record_completion(conversation, "text")

        async def send_target(conversation: ConversationRef, *, full: bool) -> None:
            async def deliver() -> None:
                if stage_allowed(conversation, "link") and eligible(
                    conversation, "link"
                ):
                    await ordered.run(
                        conversation,
                        "link",
                        lambda: self._send_link_message(
                            link_message,
                            (conversation,) if conversation.kind == "group" else (),
                            (conversation,) if conversation.kind == "private" else (),
                            action_name=(
                                f"{FULL_DYNAMIC_PUSH_ACTION} link"
                                if full
                                else LINK_DYNAMIC_PUSH_ACTION
                            ),
                            subscription_key=subscription_key,
                            author_mid=author_mid,
                            dynamic_id=dynamic_id,
                            failures=failures,
                        ),
                    )
                    ordered.record_completion(conversation, "link")
                if not full or not ordered.advance(conversation, "link"):
                    return
                await send_text(conversation)
                if ordered.advance(conversation, "text"):
                    await send_images(conversation)

            token = controlled_delivery.set(True)
            try:
                await deliver()
            finally:
                controlled_delivery.reset(token)

        pending = list(dict.fromkeys((*link_targets, *full_conversations)))
        full_set = frozenset(full_conversations)

        async def send_one(conversation: ConversationRef) -> None:
            await send_target(conversation, full=conversation in full_set)
            settle_turn(self, dynamic_id, conversation)

        async with reuse_media_uploads():
            try:
                await DynamicRetryPlan(
                    dynamic_id, self.delivery.policy, self.ledger
                ).run(
                    pending,
                    send_one,
                    failures,
                    resume=resume,
                )
            finally:
                await drain_owned_workers()
        prepared = await asyncio.gather(
            *(task for task in (text_task, image_task) if task is not None),
            return_exceptions=True,
        )
        for task, result in zip(
            (task for task in (text_task, image_task) if task is not None),
            prepared,
            strict=True,
        ):
            if task is image_task:
                continue  # Media preparation errors were recorded against each target.
            if isinstance(result, BaseException):
                _LOGGER.warning(
                    "Bilibili preparation deferred: dynamic=%s error_type=%s",
                    dynamic_id,
                    type(result).__name__,
                )
        await self._finish_delivery(item, author_mid, failures, started=started)

    async def _prepare_frozen_images(
        self,
        item: dict[str, Any],
        dynamic_id: str,
    ) -> OutboundMessage | None:
        if revision_meta(item):
            return await prepare_edit_media(self, item)
        started = diagnostics.media_started(dynamic_id)
        message = await prepare_shared_media(
            item,
            dynamic_id,
            self.image_collage,
            self.ledger,
            combine=self.combine_images,
            spawn=self.spawn,
        )
        diagnostics.media_ready(dynamic_id, message, started, cached=False)
        return message

    async def _prepare_text_message(
        self, item: dict[str, Any]
    ) -> OutboundMessage | None:
        if revision_meta(item):
            return await prepare_edit_text(self, item)
        compacted = (
            await self.content_compactor.compact(dynamic_content(item))
            if self.content_compactor is not None
            and dynamic_body_hydration_reason(item) is None
            else None
        )
        content_override = compacted.display_text if compacted is not None else None
        if (
            compacted is not None
            and self.history is not None
            and (item_id := str(item.get("id_str", "")).strip())
        ):
            self.history.save_summary(
                item_id,
                compacted.text,
                generated_by_ai=compacted.generated_by_ai,
            )
        return render_dynamic_text_message(item, content_override)

    async def _finish_delivery(
        self,
        item: dict[str, Any],
        author_mid: int,
        failures: dict[FailureKey, SendResult],
        *,
        started: float,
    ) -> None:
        dynamic_id = delivery_key(item)
        if self.ledger is not None:
            failures.clear()
            failures.update(
                ((target, stage), result)
                for target, stage, result in self.ledger.failures(dynamic_id)
            )
            if not self.ledger.skip_remaining(dynamic_id):
                diagnostics.push_finished(
                    dynamic_id,
                    started,
                    self.ledger.state_counts(dynamic_id),
                    len(failures),
                    deferred=True,
                )
                return
            failures.clear()
            failures.update(
                ((target, stage), result)
                for target, stage, result in self.ledger.failures(dynamic_id)
            )
        diagnostics.push_finished(
            dynamic_id,
            started,
            self.ledger.state_counts(dynamic_id) if self.ledger else {},
            len(failures),
            deferred=False,
        )
        if failures and (
            self.ledger is None or self.ledger.claim_notification(dynamic_id)
        ):
            await self._notify_content_delivery_failure(
                item,
                author_mid,
                failures,
            )

    def _stage_delivery(self, dynamic_id: str, stage: str) -> ProactiveMessageDelivery:
        if self.ledger is None:
            return self.delivery
        delivery = replace(self.delivery, private_failure_notice=None, outbox=None)
        return replace(
            delivery,
            messenger=StageMessenger(
                self.delivery.messenger,
                self.ledger,
                dynamic_id,
                stage,
                on_receipt=lambda: wake_ready(self),
            ),
        )

    async def _send_link_message(  # noqa: PLR0913 - separate target collections
        self,
        message: OutboundMessage,
        group_conversations: Iterable[ConversationRef],
        private_conversations: Iterable[ConversationRef],
        *,
        action_name: str,
        subscription_key: str,
        author_mid: int,
        dynamic_id: str,
        failures: dict[FailureKey, SendResult],
    ) -> None:
        summary = await self._stage_delivery(dynamic_id, "link").send_many(
            (
                ProactiveDeliveryRequest(
                    conversation,
                    self._target_link_message(
                        message,
                        conversation,
                        author_mid=author_mid,
                    ),
                )
                for conversation in (*group_conversations, *private_conversations)
                if self.ledger is None
                or self.ledger.unattempted(dynamic_id, conversation, "link")
            ),
            action_name=action_name,
            interval_seconds=DYNAMIC_PUSH_INTERVAL_SECONDS,
            subscription_key=subscription_key,
            include_promotions=True,
            max_attempts=1,
        )
        self._capture_failures(summary, failures, stage="link", dynamic_id=dynamic_id)

    async def _send_content(
        self,
        content_message: OutboundMessage,
        conversation: ConversationRef,
        failures: dict[FailureKey, SendResult],
        *,
        dynamic_id: str,
        stage: str,
    ) -> None:
        summary = await self._stage_delivery(dynamic_id, stage).send(
            content_message,
            (conversation,),
            action_name=FULL_DYNAMIC_PUSH_ACTION,
            interval_seconds=DYNAMIC_PUSH_INTERVAL_SECONDS,
            max_attempts=1,
        )
        self._capture_failures(summary, failures, stage=stage, dynamic_id=dynamic_id)

    def _capture_failures(
        self,
        summary: ProactiveDeliverySummary,
        failures: dict[FailureKey, SendResult],
        *,
        stage: str,
        dynamic_id: str,
    ) -> None:
        failed = set(summary.failed)
        recorded: set[ConversationRef] = set()
        for conversation, result in summary.results:
            recorded.add(conversation)
            if (
                self.ledger is not None
                and result.failure_kind is DeliveryFailureKind.TRANSPORT_UNAVAILABLE
            ):
                self.ledger.defer_stage(dynamic_id, conversation, stage, result)
            if result.failure_kind is DeliveryFailureKind.TRANSPORT_UNAVAILABLE:
                failures[(conversation, stage)] = result
            if result.delivered:
                failures.pop((conversation, stage), None)
            if (
                conversation in failed
                and not result.delivered
                and result.attempted
                and result.failure_kind is not DeliveryFailureKind.TRANSPORT_UNAVAILABLE
            ):
                previous = failures.get((conversation, stage))
                failures[(conversation, stage)] = (
                    replace(
                        result,
                        attempt_count=(previous.attempt_count if previous else 0) + 1,
                    )
                    if self.ledger is None
                    else result
                )
        for conversation in failed - recorded:
            failures[(conversation, stage)] = SendResult(
                delivered=False,
                error_code="delivery_failed",
                failure_kind=DeliveryFailureKind.PERMANENT,
            )

    async def _notify_content_delivery_failure(
        self,
        item: dict[str, Any],
        author_mid: int,
        failures: dict[FailureKey, SendResult],
    ) -> None:
        if self.admin_notices is None:
            _LOGGER.error(
                "%s failed after shared delivery policy without an admin notice "
                "service: "
                "author=%s dynamic=%s targets=%s",
                FULL_DYNAMIC_PUSH_ACTION,
                author_mid,
                item.get("id_str", "unknown"),
                tuple(
                    (
                        conversation.platform.value,
                        conversation.kind,
                        reference_digest(conversation.id),
                        stage,
                    )
                    for conversation, stage in failures
                ),
            )
            return
        name = item_author_name(item)
        if name in {f"UID {author_mid}", "该账号"}:
            name = (
                self.account_name(author_mid) if self.account_name else None
            ) or name
        await self.admin_notices.send_private_to_superusers(
            delivery_notices.delivery_failure_text(
                name, author_mid, str(item.get("id_str", "未知")), failures
            ),
            subscription_key=FULL_DYNAMIC_CONTENT_FAILURE_SUBSCRIPTION_KEY,
            action_name=FULL_DYNAMIC_CONTENT_FAILURE_ACTION,
            diagnostic=delivery_notices.failure_context(item, author_mid, failures),
        )

    def _target_link_message(
        self,
        message: OutboundMessage,
        conversation: ConversationRef,
        *,
        author_mid: int | None = None,
    ) -> OutboundMessage:
        result = message
        if self.can_query_history is not None and self.can_query_history(conversation):
            result = append_outbound_text_once(result, DYNAMIC_HISTORY_HINT)
        if (
            self.has_category_subscriptions is not None
            and author_mid is not None
            and self.has_category_subscriptions(author_mid)
            and self.subscriptions.mark_daily_hint_sent(
                conversation,
                CATEGORY_SUBSCRIPTION_HINT_KEY,
            )
        ):
            result = append_outbound_text_once(result, CATEGORY_SUBSCRIPTION_HINT)
        if conversation.kind == "group" and self.subscriptions.mark_daily_hint_sent(
            conversation,
            BILI_PUSH_ADMIN_HINT_KEY,
        ):
            result = append_outbound_text_once(result, BILI_PUSH_ADMIN_HINT)
        return result


def render_dynamic_text_message(
    item: dict[str, Any],
    content_override: str | None = None,
) -> OutboundMessage | None:
    """Render dynamic body text independently from source images."""

    try:
        content = (content_override or dynamic_delivery_content(item)).strip()
    except (TypeError, ValueError, KeyError):
        _LOGGER.exception("failed to render Bilibili dynamic text")
        return None
    return OutboundMessage.from_text(content) if content else None


def render_dynamic_content_message(
    item: dict[str, Any],
    content_override: str | None = None,
) -> OutboundMessage | None:
    """Render the complete portable body used by interactive history queries."""

    text = render_dynamic_text_message(item, content_override)
    images = image_messages.render_dynamic_image_message(item)
    parts = (
        *(text.parts if text is not None else ()),
        *(images.parts if images is not None else ()),
    )
    return OutboundMessage(parts) if parts else None


async def prepare_dynamic_content_messages(
    item: dict[str, Any],
    content_override: str | None,
    collage: ImageCollageService | None,
    *,
    combine_images: bool = True,
) -> tuple[OutboundMessage, ...]:
    text = render_dynamic_text_message(item, content_override)
    images = await prepare_dynamic_image_message(
        item,
        collage,
        combine_images=combine_images,
    )
    return tuple(part for part in (text, images) if part is not None)
