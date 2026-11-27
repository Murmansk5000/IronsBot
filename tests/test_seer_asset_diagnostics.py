# SPDX-License-Identifier: MIT
from __future__ import annotations

import asyncio
import logging
from threading import Event
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock

import httpx
import pytest

from ironsbot.app.lifecycle import TaskOwner
from ironsbot.integrations.http.seer_images import HttpSeerImageSource
from ironsbot.integrations.storage.seer_assets import (
    SeerAssetStore,
    SeerAssetStoreLimits,
)
from ironsbot.integrations.storage.verified_file_cache import VerifiedFileCache
from ironsbot.services.seer.image_failure_notice import AdminImageFailureReporter
from ironsbot.services.seer.render_assets import RenderAssetSession
from ironsbot.services.seer.render_coordinator import RenderCoordinator
from ironsbot.services.seer.render_pipeline import RenderRequest
from tests.test_image_getter import PNG_DATA, _asset_snapshot
from tests.test_seer_asset_store import FakeImageSource

if TYPE_CHECKING:
    from pathlib import Path


async def _renderer(*_args: Any, **_kwargs: Any) -> bytes:
    return PNG_DATA


def _store(source: Any, directory: Path, owner: TaskOwner) -> SeerAssetStore:
    return SeerAssetStore(
        source,
        directory,
        SeerAssetStoreLimits(1024**2, 1024**2, 1, 30),
        spawn=owner.create,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "stage"), [("get", "磁盘缓存读取"), ("put", "缓存写入")]
)
async def test_waiting_for_disk_reports_the_actual_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    stage: str,
) -> None:
    owner = TaskOwner()
    source = FakeImageSource(result=PNG_DATA)
    store = _store(source, tmp_path, owner)
    assets = RenderAssetSession(store, cast("Any", None))
    release = Event()
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    original = getattr(VerifiedFileCache, method)

    def blocked(cache: VerifiedFileCache, *args: Any) -> Any:
        loop.call_soon_threadsafe(entered.set)
        release.wait(5)
        return original(cache, *args)

    monkeypatch.setattr(VerifiedFileCache, method, blocked)
    try:
        result = await RenderCoordinator(_renderer, 0.15).execute(
            RenderRequest("pet", "文字兜底"), lambda: assets.fetch("pet_head", "123")
        )
        assert entered.is_set()
        assert result.status == "failed" and "文字兜底" in result.fallback_text
        assert len(result.asset_diagnostics) == 1
        diagnostic = result.asset_diagnostics[0]
        assert f"阶段={stage}" in diagnostic
        assert "pet_head/123" in diagnostic and "后台仍运行=是" in diagnostic
        assert owner.tasks and all(not task.cancelled() for task in owner.tasks)
    finally:
        release.set()
        await asyncio.gather(*owner.tasks)


@pytest.mark.asyncio
async def test_shared_download_and_queue_are_reported_per_render(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    owner = TaskOwner()
    source = FakeImageSource(result=PNG_DATA)
    source.release = asyncio.Event()
    store = _store(source, tmp_path, owner)
    assets = RenderAssetSession(store, cast("Any", None))
    first = asyncio.create_task(
        RenderCoordinator(_renderer, 0.16).execute(
            RenderRequest("first"), lambda: assets.fetch("pet_head", "123")
        )
    )
    await asyncio.wait_for(source.started.wait(), timeout=2)

    async def prepare() -> bytes:
        first_asset, _ = await asyncio.gather(
            assets.fetch("pet_head", "123"), assets.fetch("pet_body", "123")
        )
        return first_asset

    try:
        second, original = await asyncio.gather(
            RenderCoordinator(_renderer, 0.2).execute(RenderRequest("second"), prepare),
            first,
        )
        assert second.trace_id != original.trace_id
        assert len(second.asset_diagnostics) == 2  # noqa: PLR2004
        diagnostic = next(
            line for line in second.asset_diagnostics if "pet_head" in line
        )
        digest = diagnostic.split("共享任务=")[1].split("，")[0]
        assert digest in original.asset_diagnostics[0]
        assert "阶段=上游请求" in diagnostic
        assert any("阶段=下载名额排队" in line for line in second.asset_diagnostics)
        assert original.trace_id in caplog.text and second.trace_id in caplog.text
        assert source.calls == 1
    finally:
        source.release.set()
        await asyncio.gather(*owner.tasks)
    caplog.clear()
    assert await assets.fetch("pet_head", "123") == PNG_DATA
    assert not any(record.levelno >= logging.WARNING for record in caplog.records)


@pytest.mark.asyncio
async def test_upstream_attempts_and_notice_exclude_sensitive_details(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        secret = "https://account:credential@example.test/asset?signature=secret"
        if calls == 1:
            raise httpx.ConnectTimeout(secret, request=request)
        if calls == 2:  # noqa: PLR2004
            raise httpx.ReadTimeout(secret, request=request)
        if calls == 3:  # noqa: PLR2004
            return httpx.Response(200, content=b"secret response content")
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        source = HttpSeerImageSource(
            cast("Any", SimpleNamespace(cache=client)),
            asset_snapshot_getter=_asset_snapshot,
        )
        owner = TaskOwner()
        assets = RenderAssetSession(_store(source, tmp_path, owner), cast("Any", None))
        result = await RenderCoordinator(_renderer, 2).execute(
            RenderRequest("items"), lambda: assets.fetch("item", "123")
        )
    assert result.status == "degraded"
    notices = AsyncMock()
    await AdminImageFailureReporter(notices).report_batch(
        tuple((kind, key, error) for (kind, key), error in assets.failures.items())
    )
    notice = notices.send.await_args.args[0]
    for output in (caplog.text, notice):
        for value in (
            "#1 github-raw",
            "#2 jsdelivr",
            "连接超时",
            "读取超时",
            "校验失败",
            "HTTP 404",
            "item/123",
            "s",
            result.trace_id,
        ):
            assert value in output
        assert "https://" not in output
        assert "secret" not in output and "credential" not in output
    assert sum("Render asset issues" in msg for msg in caplog.messages) == 1
