# SPDX-License-Identifier: MIT
"""Portable weekly release-content menus backed by shared Seer services."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ironsbot.core.outbound import BinaryImagePart, OutboundMessage, TextPart
from ironsbot.services.portable_menu_navigation import menu_parent
from ironsbot.services.portable_query_sessions import PortableMenuSpec
from ironsbot.services.portable_reply import PortableReply, slow_operation_reply
from ironsbot.services.seer.autocard import AutocardEntry
from ironsbot.services.seer.data import (
    DataPublicationChangedError,
    DataUnavailableError,
    PublishedDataIncompleteError,
)
from ironsbot.services.seer.data_query_commands import (
    NEW_CONTENT_COMMAND_SPECS,
    available_new_content_categories,
)
from ironsbot.services.seer.errors import DATABASE_UNAVAILABLE_MESSAGE
from ironsbot.services.seer.new_content import (
    NewContentIndexUnavailableError,
    NewContentSnapshotChangedError,
    NewContentWeekExpiredError,
    new_content_stale_week_message,
    new_content_unavailable_message,
)
from ironsbot.services.seer.new_content_details import (
    format_new_content_revision_detail,
)
from ironsbot.services.seer.new_content_menu import (
    NewContentAction,
    NewContentMenuLayout,
    build_new_content_menu,
    focus_new_content_category,
    plan_new_content_menu,
)
from ironsbot.services.seer.query_result import QueryReply
from ironsbot.services.seer.render_pipeline import RenderFailureError

WEEKLY_SKILL_PROGRESS_SECONDS = 2.0

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ironsbot.core.feature_policy import FeatureService
    from ironsbot.core.message_input import MessageInputContext
    from ironsbot.services.portable_query_sessions import PortableQuerySessions
    from ironsbot.services.portable_reply import PortableOperation
    from ironsbot.services.seer.data_queries import SeerDataQueryService
    from ironsbot.services.seer.new_content import (
        NewContentCategory,
        NewContentItem,
        NewContentSnapshot,
    )
    from ironsbot.services.seer.resources import SeerQueryResources


def build_portable_new_content_operations(
    resources: SeerQueryResources,
    sessions: PortableQuerySessions,
    features: FeatureService,
    *,
    expanded_categories: frozenset[NewContentCategory] = frozenset(),
    preview_max_items: int = 5,
) -> Mapping[str, PortableOperation]:
    """Expose every catalogued weekly-content command through one owner."""

    owner = _PortableNewContentOperations(
        resources.data_queries,
        resources,
        sessions,
        features,
        expanded_categories,
        preview_max_items,
    )
    return {
        "seer.data.new_content": owner.root,
        **{spec.command_id: owner.focused for spec in NEW_CONTENT_COMMAND_SPECS},
    }


@dataclass(frozen=True, slots=True)
class _PortableNewContentOperations:
    service: SeerDataQueryService
    resources: SeerQueryResources
    sessions: PortableQuerySessions
    features: FeatureService
    expanded_categories: frozenset[NewContentCategory]
    preview_max_items: int

    async def root(
        self,
        text: str,
        context: MessageInputContext,
    ) -> OutboundMessage | PortableReply:
        del text
        return await self._start(context, None)

    async def focused(
        self,
        text: str,
        context: MessageInputContext,
    ) -> OutboundMessage | PortableReply:
        spec = next(
            (
                candidate
                for candidate in NEW_CONTENT_COMMAND_SPECS
                if text in candidate.commands
            ),
            None,
        )
        if spec is None:
            msg = f"catalog accepted unknown new-content command: {text!r}"
            raise ValueError(msg)
        return await self._start(context, spec.categories)

    async def _start(
        self,
        context: MessageInputContext,
        categories: tuple[NewContentCategory, ...] | None,
    ) -> OutboundMessage | PortableReply:
        try:
            snapshot = self.service.new_content_snapshot()
        except DataUnavailableError:
            return OutboundMessage.from_text(DATABASE_UNAVAILABLE_MESSAGE)
        except NewContentIndexUnavailableError:
            return OutboundMessage.from_text(new_content_unavailable_message())

        message = context.message
        available = available_new_content_categories(
            lambda feature: self.features.is_feature_allowed(
                message.actor,
                message.conversation,
                feature,
            )
        )
        layout = plan_new_content_menu(
            snapshot,
            available,
            categories,
            expanded_categories=self.expanded_categories,
            preview_max_items=self.preview_max_items,
        )
        if isinstance(layout, str):
            return OutboundMessage.from_text(layout)
        if layout.focused_category == "skill":
            return await slow_operation_reply(
                self._offer(context, snapshot, layout),
                delay_seconds=WEEKLY_SKILL_PROGRESS_SECONDS,
            )
        return await self._offer(context, snapshot, layout)

    async def _offer(
        self,
        context: MessageInputContext,
        snapshot: NewContentSnapshot,
        layout: NewContentMenuLayout,
        *,
        child: bool = False,
    ) -> OutboundMessage:
        menu = build_new_content_menu(snapshot, layout)
        navigation = "返回上级" if menu_parent(child=child) is not None else "退出"
        try:
            image = await self.resources.new_content_menu(
                snapshot,
                layout.display_categories,
                layout.focused_category,
                "新增内容",
                layout.expanded_categories,
                layout.preview_max_items,
                navigation,
            )
            prompt = OutboundMessage((BinaryImagePart(image, "image/png"),))
        except (RenderFailureError, PublishedDataIncompleteError):
            lines = ["图片生成失败，已切换为文字菜单。", menu.title]
            lines.extend(
                f"{choice.key or index}. {choice.name}"
                + (f"：{choice.description}" if choice.description else "")
                for index, choice in enumerate(menu.choices, start=1)
                if choice.is_visible
            )
            lines.append(f"0.【{navigation}】")
            prompt = OutboundMessage.from_text("\n".join(lines))
        except (NewContentSnapshotChangedError, DataPublicationChangedError) as error:
            notice = (
                new_content_stale_week_message(snapshot)
                if isinstance(error, NewContentWeekExpiredError)
                else "数据已更新，当前新增内容菜单已失效，重新发送指令查看。"
            )
            return OutboundMessage.from_text(notice)

        async def select(
            action: NewContentAction,
            context: MessageInputContext,
        ) -> OutboundMessage | PortableReply:
            if action.kind == "category":
                return await self._offer(
                    context,
                    snapshot,
                    focus_new_content_category(layout, action.category),
                    child=layout.focused_category is None,
                )
            if action.item is None:
                return OutboundMessage.from_text("当前新增内容没有可展示的详情。")
            return await self._detail(snapshot, action.item, context)

        async def resume(responder: MessageInputContext) -> OutboundMessage:
            try:
                current = self.service.new_content_snapshot()
            except (DataUnavailableError, NewContentIndexUnavailableError):
                return OutboundMessage.from_text(new_content_unavailable_message())
            if current != snapshot:
                return OutboundMessage.from_text(
                    "数据已更新，当前新增内容菜单已失效，重新发送指令查看。"
                )
            available = available_new_content_categories(
                lambda feature: self.features.is_feature_allowed(
                    responder.message.actor, responder.message.conversation, feature
                )
            )
            if not set(layout.display_categories).issubset(available):
                return OutboundMessage.from_text("当前会话没有使用上级菜单的权限。")
            return self.sessions.offer_menu(responder, replace(spec, child=False))

        spec = PortableMenuSpec(
            choices=tuple(choice.action for choice in menu.choices),
            labels=tuple(choice.name for choice in menu.choices),
            choice_keys=tuple(
                str(index) if choice.is_visible else choice.key or ""
                for index, choice in enumerate(menu.choices, start=1)
            ),
            text_inputs=tuple(
                frozenset({choice.key}) if choice.key else frozenset()
                for choice in menu.choices
            ),
            hidden_choice_indexes=frozenset(
                index
                for index, choice in enumerate(menu.choices, start=1)
                if not choice.is_visible
            ),
            select=select,
            prompt=prompt,
            keep_open=True,
            child=child,
            shareable=True,
            can_select=lambda action, responder: (
                action.category
                in available_new_content_categories(
                    lambda feature: self.features.is_feature_allowed(
                        responder.message.actor,
                        responder.message.conversation,
                        feature,
                    )
                )
            ),
            exit_message="已退出新增内容查询。",
            refresh_on_return=resume,
        )
        return self.sessions.offer_menu(context, spec)

    async def _detail(
        self,
        snapshot: NewContentSnapshot,
        item: NewContentItem,
        context: MessageInputContext,
    ) -> OutboundMessage | PortableReply:
        skill_image = None
        try:
            detail = await self.resources.new_content_details.select(
                snapshot, item, execution_identity=context.execution_identity
            )
            if item.category == "skill":
                with suppress(RenderFailureError, PublishedDataIncompleteError):
                    skill_image = await self.resources.new_content_menu(
                        snapshot,
                        ("skill",),
                        "skill",
                        "技能详情",
                        frozenset(),
                        0,
                        "",
                        detail_item=item,
                    )
        except (NewContentSnapshotChangedError, DataPublicationChangedError) as error:
            notice = (
                new_content_stale_week_message(snapshot)
                if isinstance(error, NewContentWeekExpiredError)
                else "数据已更新，当前新增内容菜单已失效，重新发送指令查看。"
            )
            return OutboundMessage.from_text(notice)
        except DataUnavailableError:
            return OutboundMessage.from_text(DATABASE_UNAVAILABLE_MESSAGE)

        if isinstance(detail, QueryReply):
            reply = detail.to_outbound()
        elif isinstance(detail, AutocardEntry):
            reply = await self.resources.autocard_media.outbound(
                detail,
                include_additional_images=False,
            )
        elif isinstance(detail, str) and detail:
            reply = OutboundMessage.from_text(detail)
        else:
            reply = OutboundMessage.from_text("当前新增内容没有可展示的详情。")
        if revision := format_new_content_revision_detail(item):
            reply = replace(reply, parts=(*reply.parts, TextPart(f"\n\n{revision}")))
        if skill_image is not None:
            return PortableReply(
                OutboundMessage((BinaryImagePart(skill_image, "image/png"),)),
                initial_media_fallback=reply,
            )
        return reply
