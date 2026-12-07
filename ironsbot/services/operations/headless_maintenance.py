# SPDX-License-Identifier: MIT
"""Server notice and game availability evidence contracts."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from ironsbot.core.time import TZ_CN
from ironsbot.services.messaging.delivery_tasks import DeliveryIntent

if TYPE_CHECKING:
    from collections.abc import Callable

    from ironsbot.services.messaging.admin_notice import AdminNoticeService

UNAVAILABLE_MIN = timedelta(minutes=10)
UNAVAILABLE_MAX_GAP = timedelta(minutes=5)
RECOVERY_STABLE = timedelta(seconds=60)
RECOVERY_NOTICE_TTL = timedelta(minutes=15)


@dataclass(frozen=True, slots=True)
class HeadlessMaintenanceEvent:
    raw_value: int
    scheduled_at: datetime


class HeadlessMaintenanceNotifier(Protocol):
    async def __call__(self, event: HeadlessMaintenanceEvent) -> None: ...


class HeadlessGameLoginNotifier(Protocol):
    async def __call__(self, confirmed_at: datetime, /) -> None: ...


class HeadlessGameStableNotifier(Protocol):
    async def __call__(self, logged_at: datetime, checked_at: datetime, /) -> None: ...


@dataclass(frozen=True, slots=True)
class VerifiedGameUnavailable:
    """Only for game-wide responses whose unavailable meaning is verified."""

    observed_at: datetime


@dataclass(frozen=True, slots=True)
class GameRecovery:
    outage_at: datetime
    confirmed_at: datetime


class GameRecoveryStore(Protocol):
    async def clear_previous_run(self, scope: str) -> None: ...

    async def record_unavailable(self, scope: str, at: datetime) -> None: ...

    async def record_login(self, scope: str, at: datetime) -> None: ...

    async def confirm_recovery(
        self, scope: str, logged_at: datetime, checked_at: datetime
    ) -> None: ...

    async def pending(self, scope: str, now: datetime) -> GameRecovery | None: ...

    async def finish(self, scope: str, event: GameRecovery) -> None: ...


class GameRecoveryService:
    def __init__(
        self,
        store: GameRecoveryStore,
        notices: AdminNoticeService,
        *,
        scope: str,
        now: Callable[[], datetime],
    ) -> None:
        self._store = store
        self._notices = notices
        self._scope = scope
        self._now = now
        self._lock = asyncio.Lock()

    def _valid(self, at: datetime) -> bool:
        return (
            at.tzinfo is not None and at.utcoffset() is not None and at <= self._now()
        )

    async def observe_unavailable(self, event: VerifiedGameUnavailable) -> None:
        if self._valid(event.observed_at):
            async with self._lock:
                await self._store.record_unavailable(self._scope, event.observed_at)

    async def game_logged_in(self, at: datetime) -> None:
        if self._valid(at):
            async with self._lock:
                await self._store.record_login(self._scope, at)

    async def game_stable(self, logged_at: datetime, checked_at: datetime) -> None:
        if not (self._valid(logged_at) and self._valid(checked_at)):
            return
        async with self._lock:
            await self._store.confirm_recovery(self._scope, logged_at, checked_at)
            await self._deliver_pending()

    async def start(self) -> None:
        async with self._lock:
            await self._store.clear_previous_run(self._scope)

    async def _deliver_pending(self) -> None:
        while event := await self._store.pending(self._scope, self._now()):
            await self._notices.send_feature_notice(
                "✅ 赛尔号服务已恢复\n确认时间："
                f"{event.confirmed_at.astimezone(TZ_CN):%Y-%m-%d %H:%M:%S}（北京时间）",
                action_name="headless game recovery notice",
                subscription_key="seer_maintenance_notice",
                feature="server_status_query",
                intent=DeliveryIntent(
                    f"game-recovered:{self._scope}:{event.outage_at.isoformat()}",
                    (event.confirmed_at + RECOVERY_NOTICE_TTL).timestamp(),
                    feature="server_status_query",
                    discard_on_restart=True,
                ),
            )
            await self._store.finish(self._scope, event)
