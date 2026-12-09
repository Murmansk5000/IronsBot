# SPDX-License-Identifier: MIT
from __future__ import annotations

import asyncio
from functools import partial
from typing import TYPE_CHECKING, cast

import pytest

from ironsbot.app.lifecycle import TaskOwner
from ironsbot.integrations.storage.seer_assets import (
    SeerAssetStore,
    SeerAssetStoreLimits,
)
from ironsbot.services.seer.asset_diagnostics import asset_source
from ironsbot.services.seer.images import (
    ImageSourceError,
    ImageSourceStatusError,
    PreparedImageRequest,
)
from ironsbot.services.seer.render_pipeline import RenderExecution, current_render

if TYPE_CHECKING:
    from pathlib import Path

    from ironsbot.services.seer.images import ImageKind, SeerImageRequestSource


SECOND_FETCH_COUNT = 2


@pytest.mark.asyncio
async def test_application_owner_cancels_shared_fetch_after_waiter_leaves(
    tmp_path: Path,
) -> None:
    owner = TaskOwner()
    source = FakeImageSource()
    source.release = asyncio.Event()
    store = SeerAssetStore(
        source,
        tmp_path,
        SeerAssetStoreLimits(1024, 1024 * 1024, 1, 30),
        spawn=owner.create,
    )
    waiter = asyncio.create_task(store.fetch("pet_body", "70"))
    await source.started.wait()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert len(owner.tasks) == 1
    task = next(iter(owner.tasks))
    assert task.get_name().startswith("seer-asset:")
    assert not task.cancelled()
    await owner.cancel_all()
    assert task.cancelled()
    assert not owner.tasks
    # The cancelled flight is removed, so a later request can start again.
    source.release.set()
    assert await store.fetch("pet_body", "70") == b"asset"
    assert source.calls == SECOND_FETCH_COUNT
    await owner.cancel_all()


class FakeImageSource:
    def __init__(
        self,
        *,
        result: bytes = b"asset",
        error: Exception | None = None,
        identity: str = "test",
    ) -> None:
        self.result = result
        self.error = error
        self.identity = identity
        self.calls = 0
        self.started = asyncio.Event()
        self.release: asyncio.Event | None = None

    async def fetch(
        self,
        _kind: str,
        _key: str,
        *,
        fallback: bool = True,
    ) -> bytes:
        del fallback
        self.calls += 1
        self.started.set()
        if self.release is not None:
            await self.release.wait()
        if self.error is not None:
            raise self.error
        asset_source.set("github-raw")
        return self.result

    def prepare(
        self, kind: ImageKind, key: str, *, fallback: bool
    ) -> PreparedImageRequest:
        return PreparedImageRequest(
            self.identity, partial(self.fetch, kind, key, fallback=fallback)
        )


def _store(
    source: FakeImageSource,
    directory: Path,
) -> SeerAssetStore:
    return SeerAssetStore(
        cast("SeerImageRequestSource", source),
        directory,
        SeerAssetStoreLimits(
            memory_max_size_bytes=1024,
            disk_max_size_bytes=1024 * 1024,
            max_network_concurrent=4,
            negative_ttl_seconds=300,
        ),
        spawn=TaskOwner().create,
    )


@pytest.mark.asyncio
async def test_success_logs_original_route_then_cache_hits_without_raw_keys(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="ironsbot.integrations.storage.seer_assets")
    source = FakeImageSource()
    key = "https://host.test/signed?secret=unexpected"
    store = _store(source, tmp_path)
    execution = RenderExecution()
    token = current_render.set(execution)
    try:
        assert await store.fetch("pet_body", key) == b"asset"
        assert await store.fetch("pet_body", key) == b"asset"
        assert await _store(source, tmp_path).fetch("pet_body", key) == b"asset"
    finally:
        current_render.reset(token)
    messages = [record.message for record in caplog.records]
    assert len(messages) == 3  # noqa: PLR2004
    for message, route in zip(
        messages, ("github-raw", "memory-cache", "disk-cache"), strict=True
    ):
        assert f"render={execution.trace_id} kind=pet_body key=ref-" in message
        assert f"source={route}" in message
        assert "unexpected" not in message
    assert source.calls == 1


@pytest.mark.asyncio
async def test_bound_sources_share_singleflight_and_cache(tmp_path: Path) -> None:
    default = FakeImageSource(identity="default")
    old = FakeImageSource(identity="old", result=b"old")
    old.release = asyncio.Event()
    store = _store(default, tmp_path)
    first = store.bind(old)
    second = store.bind(old)
    task = asyncio.create_task(first.fetch("pet_body", "1", fallback=False))
    await old.started.wait()
    follower = asyncio.create_task(second.fetch("pet_body", "1", fallback=False))
    await asyncio.sleep(0)
    old.release.set()
    assert await asyncio.gather(task, follower) == [b"old", b"old"]
    assert old.calls == 1
    assert await second.fetch("pet_body", "1", fallback=False) == b"old"
    assert old.calls == 1
    fresh = FakeImageSource(identity="new", result=b"new")
    assert await store.bind(fresh).fetch("pet_body", "1", fallback=False) == b"new"
    assert fresh.calls == 1
    assert default.calls == 0


@pytest.mark.asyncio
async def test_asset_store_coalesces_concurrent_requests(tmp_path: Path) -> None:
    source = FakeImageSource()
    source.release = asyncio.Event()
    store = _store(source, tmp_path)

    first = asyncio.create_task(store.fetch("pet_body", "1", fallback=False))
    await source.started.wait()
    second = asyncio.create_task(store.fetch("pet_body", "1", fallback=False))
    await asyncio.sleep(0)
    assert source.calls == 1

    source.release.set()

    assert await asyncio.gather(first, second) == [b"asset", b"asset"]
    assert source.calls == 1


@pytest.mark.asyncio
async def test_asset_store_reads_verified_asset_from_disk(tmp_path: Path) -> None:
    initial = FakeImageSource(result=b"persisted")
    assert await _store(initial, tmp_path).fetch("pet_head", "2") == b"persisted"

    restored = FakeImageSource(error=AssertionError("network should not run"))
    assert await _store(restored, tmp_path).fetch("pet_head", "2") == b"persisted"
    assert restored.calls == 0


@pytest.mark.asyncio
async def test_asset_store_does_not_reuse_a_prior_asset_revision(
    tmp_path: Path,
) -> None:
    assert (
        await _store(
            FakeImageSource(result=b"old", identity="assets@old"),
            tmp_path,
        ).fetch("pet_head", "2")
        == b"old"
    )

    refreshed = FakeImageSource(result=b"new", identity="assets@new")
    assert (
        await _store(
            refreshed,
            tmp_path,
        ).fetch("pet_head", "2")
        == b"new"
    )
    assert refreshed.calls == 1


@pytest.mark.asyncio
async def test_asset_store_refetches_corrupt_disk_asset(tmp_path: Path) -> None:
    assert (
        await _store(FakeImageSource(result=b"first"), tmp_path).fetch("pet_head", "3")
        == b"first"
    )
    asset_path = await asyncio.to_thread(lambda: next(tmp_path.glob("*.bin")))
    await asyncio.to_thread(asset_path.write_bytes, b"corrupt")

    source = FakeImageSource(result=b"replacement")
    assert await _store(source, tmp_path).fetch("pet_head", "3") == b"replacement"
    assert source.calls == 1


@pytest.mark.asyncio
async def test_asset_store_only_negative_caches_missing_assets(tmp_path: Path) -> None:
    missing = FakeImageSource(error=ImageSourceStatusError(404, "Not Found"))
    store = _store(missing, tmp_path)

    with pytest.raises(ImageSourceStatusError):
        await store.fetch("item", "404", fallback=False)
    with pytest.raises(ImageSourceStatusError):
        await store.fetch("item", "404", fallback=False)
    assert missing.calls == 1

    transient = FakeImageSource(error=ImageSourceError("connection reset"))
    transient_store = _store(transient, tmp_path)
    with pytest.raises(ImageSourceError):
        await transient_store.fetch("item", "500", fallback=False)
    with pytest.raises(ImageSourceError):
        await transient_store.fetch("item", "500", fallback=False)
    assert transient.calls == SECOND_FETCH_COUNT


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_first", [True, False])
async def test_cancelling_one_waiter_keeps_shared_download(
    tmp_path: Path,
    *,
    cancel_first: bool,
) -> None:
    source = FakeImageSource()
    source.release = asyncio.Event()
    store = _store(source, tmp_path)
    first = asyncio.create_task(store.fetch("pet_body", "1", fallback=False))
    await source.started.wait()
    second = asyncio.create_task(store.fetch("pet_body", "1", fallback=False))
    await asyncio.sleep(0)
    cancelled, survivor = (first, second) if cancel_first else (second, first)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    source.release.set()
    assert await survivor == b"asset"
    assert await store.fetch("pet_body", "1", fallback=False) == b"asset"
    assert source.calls == 1


@pytest.mark.asyncio
async def test_shared_failure_releases_key_for_retry(tmp_path: Path) -> None:
    source = FakeImageSource(error=ImageSourceError())
    source.release = asyncio.Event()
    store = _store(source, tmp_path)
    first = asyncio.create_task(store.fetch("item", "1", fallback=False))
    await source.started.wait()
    second = asyncio.create_task(store.fetch("item", "1", fallback=False))
    await asyncio.sleep(0)
    source.release.set()
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(result, ImageSourceError) for result in results)
    assert source.calls == 1
    source.error = None
    assert await store.fetch("item", "1", fallback=False) == b"asset"
    assert source.calls == SECOND_FETCH_COUNT


@pytest.mark.asyncio
async def test_abandoned_download_remains_shared_until_completion(
    tmp_path: Path,
) -> None:
    source = FakeImageSource()
    source.release = asyncio.Event()
    store = _store(source, tmp_path)
    abandoned = asyncio.create_task(store.fetch("pet_body", "1", fallback=False))
    await source.started.wait()
    abandoned.cancel()
    with pytest.raises(asyncio.CancelledError):
        await abandoned
    replacement = asyncio.create_task(store.fetch("pet_body", "1", fallback=False))
    source.release.set()
    assert await replacement == b"asset"
    assert source.calls == 1
