# SPDX-License-Identifier: MIT
"""Shared Bilibili monitor assembly owned by application composition."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from ironsbot.integrations.bilibili_image_diff import compare_images
from ironsbot.integrations.configured_targets.bilibili import (
    build_bili_configured_targets,
)
from ironsbot.integrations.http.bilibili import (
    fetch_bili_account_name,
    fetch_bili_dynamic_detail,
    fetch_bili_feed,
    poll_bili_login_qr,
    request_bili_login_qr,
)
from ironsbot.integrations.http.bilibili_live import fetch_live_status
from ironsbot.integrations.storage.bilibili_cookie import FileBiliCookieStore
from ironsbot.integrations.storage.bilibili_delivery_ledger import (
    SqliteDynamicDeliveryLedger,
)
from ironsbot.integrations.storage.bilibili_history import (
    SqliteBiliDynamicHistoryStore,
)
from ironsbot.integrations.storage.bilibili_live import SqliteBiliLiveStore
from ironsbot.integrations.storage.bilibili_preferences import (
    SqliteBiliPushPreferenceStore,
)
from ironsbot.integrations.storage.bilibili_revisions import SqliteBiliRevisionStore
from ironsbot.services.bilibili.accounts import BiliAccountNames
from ironsbot.services.bilibili.content import DynamicContentCompactor
from ironsbot.services.bilibili.delivery_recovery import BiliDeliveryRecovery
from ironsbot.services.bilibili.edit_monitor import BiliEditMonitor
from ironsbot.services.bilibili.edit_rendering import BiliEditRenderer
from ironsbot.services.bilibili.live import BiliLiveMonitor
from ironsbot.services.bilibili.login import BilibiliLoginService
from ironsbot.services.bilibili.login_notice import send_bili_login_notice
from ironsbot.services.bilibili.outbound_delivery import BilibiliDynamicOutboundSender
from ironsbot.services.bilibili.private_routes import BiliPrivateRoutes
from ironsbot.services.bilibili.runtime import BilibiliMonitorService
from ironsbot.services.bilibili.service import BilibiliService
from ironsbot.services.bilibili.targets import BiliTargetService
from ironsbot.services.seer.external_references import SeerInfoReferences

if TYPE_CHECKING:
    from ironsbot.app.lifecycle import TaskOwner
    from ironsbot.config.models.settings import Settings
    from ironsbot.core.bilibili import BiliConfig
    from ironsbot.core.feature_policy import FeatureService
    from ironsbot.integrations.http.clients import HttpClients
    from ironsbot.services.ai.service import AiService
    from ironsbot.services.identity_principals import IdentityPrincipalService
    from ironsbot.services.messaging.admin_notice import AdminNoticeService
    from ironsbot.services.messaging.image_collage import ImageCollageService
    from ironsbot.services.messaging.proactive_delivery import ProactiveMessageDelivery
    from ironsbot.services.messaging.subscriptions import PushSubscriptionRepository
    from ironsbot.services.seer.render_coordinator import RenderCoordinator


@dataclass(frozen=True, slots=True)
class BilibiliComponents:
    """Bilibili query, history, target, and login services."""

    service: BilibiliService
    login: BilibiliLoginService
    preferences: SqliteBiliPushPreferenceStore


def build_bilibili_components(  # noqa: PLR0913 - explicit composition dependencies
    settings: Settings,
    http_clients: HttpClients,
    features: FeatureService,
    subscriptions: PushSubscriptionRepository,
    task_owner: TaskOwner,
    identity_principals: IdentityPrincipalService,
    image_collage: ImageCollageService,
    private_routes: BiliPrivateRoutes | None = None,
) -> BilibiliComponents:
    """Build Bilibili services and compile configured delivery targets."""
    data_dir = settings.bilibili.storage.data_dir
    cookie_store = FileBiliCookieStore(data_dir / "bili_cookie_cache.txt")
    preferences = SqliteBiliPushPreferenceStore(
        settings.paths.qq_state,
        principal_for=identity_principals.conversation_principal,
    )
    routes = private_routes or _private_routes(settings)
    service = BilibiliService(
        config=settings.bilibili,
        targets=BiliTargetService(
            settings.bilibili,
            features,
            build_bili_configured_targets(
                settings.bilibili,
                settings.platform_references,
            ),
            preferences,
            subscriptions,
            BiliAccountNames(partial(fetch_bili_account_name, http_clients.origin)),
            private_routes=routes,
        ),
        cookie_store=cookie_store,
        history=SqliteBiliDynamicHistoryStore(
            data_dir / "dynamic_history.sqlite",
            settings.bilibili.storage.history_max_items,
        ),
        fetch_feed=partial(fetch_bili_feed, http_clients.origin),
        fetch_detail=partial(fetch_bili_dynamic_detail, http_clients.origin),
        spawn=task_owner.create,
        image_collage=image_collage,
        fetch_live=partial(fetch_live_status, http_clients.origin),
        external_references=SeerInfoReferences(settings.seer.external_references),
    )
    return BilibiliComponents(
        service=service,
        login=BilibiliLoginService(
            settings.bilibili.login_notice_cooldown_seconds,
            cookie_store,
            request_qr=partial(request_bili_login_qr, http_clients.origin),
            poll_qr=partial(poll_bili_login_qr, http_clients.origin),
            spawn=task_owner.create,
        ),
        preferences=preferences,
    )


def _private_routes(settings: Settings) -> BiliPrivateRoutes:
    accounts = settings.bot.qq_official.enabled_accounts
    default = accounts.get(settings.bot.qq_official.resolved_default_account or "")
    return BiliPrivateRoutes(
        onebot_enabled=settings.outbound_platform_selection.onebot_outbound_enabled,
        official_accounts=frozenset(account.app_id for account in accounts.values()),
        default_account=None if default is None else default.app_id,
        preferred_accounts={
            str(settings.identities.users[user].qq): accounts[alias].app_id
            for user, alias in settings.bot.qq_official.private_routes.items()
            if settings.identities.users[user].qq is not None
        },
        use_default_for_unconfigured_targets=settings.bot.use_default_for_unconfigured_targets,
        onebot_preferred_users=frozenset(
            str(
                settings.qq_references.resolve_user(
                    target, location=f"bot.onebot.routing.users.{target}"
                )
            )
            for target in settings.bot.onebot.routing.users
        )
        if settings.bot.onebot.routing.enabled
        else frozenset(),
    )


def build_bilibili_monitor(  # noqa: PLR0913 - composition root
    *,
    service: BilibiliService,
    login: BilibiliLoginService,
    subscriptions: PushSubscriptionRepository,
    admin_notices: AdminNoticeService,
    proactive_delivery: ProactiveMessageDelivery,
    ai_service: AiService,
    config: BiliConfig,
    render_coordinator: RenderCoordinator | None = None,
) -> BilibiliMonitorService:
    """Assemble monitoring with platform-neutral notice and push delivery."""
    notice_sender = partial(send_bili_login_notice, admin_notices)
    auth_invalid = partial(
        login.notify_required,
        send_notice=notice_sender,
    )
    compactor = DynamicContentCompactor(
        getattr(ai_service, "summarize_bilibili_dynamic", None),
        config.push.content_max_chars,
        config.push.summary_max_chars,
        config.push.summary_use_ai,
    )
    service.content_compactor = compactor
    service.live = BiliLiveMonitor(
        service,
        SqliteBiliLiveStore(Path(config.storage.data_dir) / "live_state.sqlite"),
        service.fetch_live,
        proactive_delivery,
    )
    push_delivery = BilibiliDynamicOutboundSender(
        spawn=service.spawn,
        delivery=proactive_delivery,
        subscriptions=subscriptions,
        content_compactor=compactor,
        stage_eligible=service.targets.stage_eligible,
        history=service.history,
        can_query_history=service.targets.can_conversation_query_history,
        admin_notices=admin_notices,
        has_category_subscriptions=(
            lambda uid: service.targets.category_config_for_uid(uid) is not None
        ),
        account_name=service.targets.account_display_name,
        image_collage=service.image_collage,
        combine_images=config.push.combine_images,
        ledger=SqliteDynamicDeliveryLedger(
            Path(config.storage.data_dir) / "delivery_stages.sqlite",
            media_root=Path(config.storage.data_dir) / "delivery_media",
        ),
        category_labels=lambda uid, keys: tuple(
            "直播预告"
            if key == "live_preview"
            else definition.label
            if (category_config := service.targets.category_config_for_uid(uid))
            is not None
            and (definition := category_config.categories.get(key)) is not None
            else key
            for key in keys
        ),
    )
    service.register_delivery = push_delivery.enqueue
    if render_coordinator is not None and service.image_collage is not None:
        assert push_delivery.ledger is not None
        push_delivery = replace(
            push_delivery,
            edit_renderer=BiliEditRenderer(
                render_coordinator,
                push_delivery.ledger,
                service.image_collage,
                compare_images,
                service.spawn,
            ),
        )
        service.register_delivery = push_delivery.enqueue
    service.edits = BiliEditMonitor(
        service,
        SqliteBiliRevisionStore(
            Path(config.storage.data_dir) / "delivery_stages.sqlite"
        ),
        push_delivery.send,
        auth_invalid,
    )
    return BilibiliMonitorService(
        service,
        auth_invalid,
        push_delivery.send,
        delivery_recovery=BiliDeliveryRecovery(
            push_delivery, service.targets, before_recover=service.edits.flush
        ),
    )
