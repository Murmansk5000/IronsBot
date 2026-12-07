import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from ironsbot.app.lifecycle import TaskOwner
from ironsbot.integrations.storage.maintenance_reopening import SqliteGameRecoveryStore
from ironsbot.services.messaging.admin_notice import AdminNoticeService
from ironsbot.services.operations.headless_maintenance import (
    GameRecoveryService,
    VerifiedGameUnavailable,
)

BASE = datetime(2026, 12, 4, 2, tzinfo=UTC)
MIDPOINT = 5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "break_chain", ["none", "missing", "sparse", "login", "stale", "failed_again"]
)
async def test_recovery_requires_a_continuous_evidence_chain(
    tmp_path: Path, break_chain: str
) -> None:
    now = BASE
    owner = TaskOwner()
    path = tmp_path / "runtime.sqlite"
    notices = Mock(spec=AdminNoticeService)
    send = notices.send_feature_notice = AsyncMock()

    def service(scope: str = "pool") -> GameRecoveryService:
        return GameRecoveryService(
            SqliteGameRecoveryStore(path, spawn=owner.create),
            notices,
            scope=scope,
            now=lambda: now,
        )

    offsets = {
        "missing": (0,),
        "sparse": (0, 10),
        "login": (0, 5, 10),
        "stale": (0, 5, 10),
        "failed_again": (0, 5, 10),
        "none": (0, 5, 10),
    }[break_chain]
    for minutes in offsets:
        now = BASE + timedelta(minutes=minutes)
        await service().observe_unavailable(VerifiedGameUnavailable(now))
        if break_chain == "login" and minutes == MIDPOINT:
            now += timedelta(seconds=1)
            await service().game_logged_in(now)

    now = BASE + timedelta(minutes=11)
    if break_chain == "stale":
        now += timedelta(minutes=6)
    await service().game_logged_in(now)
    now += timedelta(seconds=5)
    await service().game_stable(now - timedelta(seconds=5), now)
    send.assert_not_awaited()

    if break_chain == "failed_again":
        await service().observe_unavailable(VerifiedGameUnavailable(now))
    now += timedelta(seconds=55)
    logged_at = now
    await service().game_logged_in(logged_at)
    now += timedelta(seconds=60)
    await service("other").game_stable(logged_at, now)
    send.assert_not_awaited()
    restarted = service()
    await asyncio.gather(*(restarted.game_stable(logged_at, now) for _ in range(4)))
    if break_chain == "none":
        send.assert_awaited_once()
        assert send.call_args.args == (
            "✅ 赛尔号服务已恢复\n确认时间：2026-12-04 10:13:00（北京时间）",
        )
        assert send.call_args.kwargs["subscription_key"] == "seer_maintenance_notice"
    else:
        send.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_discards_pending_notice_and_previous_outage_evidence(
    tmp_path: Path,
) -> None:
    now = BASE
    owner = TaskOwner()
    path = tmp_path / "runtime.sqlite"
    notices = Mock(spec=AdminNoticeService)
    send = notices.send_feature_notice = AsyncMock(side_effect=RuntimeError)

    def service(scope: str = "pool") -> GameRecoveryService:
        return GameRecoveryService(
            SqliteGameRecoveryStore(path, spawn=owner.create),
            notices,
            scope=scope,
            now=lambda: now,
        )

    for minutes in (0, 5, 10):
        now = BASE + timedelta(minutes=minutes)
        await service().observe_unavailable(VerifiedGameUnavailable(now))
        await service("other").observe_unavailable(VerifiedGameUnavailable(now))
    now += timedelta(seconds=1)
    logged = now
    await service().game_logged_in(logged)
    now += timedelta(seconds=60)
    with pytest.raises(RuntimeError):
        await service().game_stable(logged, now)
    assert send.call_args.kwargs["intent"].discard_on_restart
    send.reset_mock(side_effect=True)
    for scope in ("pool", "other"):
        restarted = service(scope)
        await restarted.start()
        await restarted.game_logged_in(now)
        logged = now
        now += timedelta(seconds=60)
        await restarted.game_stable(logged, now)
    send.assert_not_awaited()
