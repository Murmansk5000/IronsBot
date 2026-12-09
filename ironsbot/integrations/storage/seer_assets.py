# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared verified cache for Seer image assets."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ironsbot.services.seer.asset_diagnostics import (
    AssetProgress,
    asset_source,
    asset_stage,
    asset_wait,
    current_asset_progress,
    safe_asset_identity,
    shared_asset_progress,
)
from ironsbot.services.seer.images import (
    ImageKind,
    ImageSourceError,
    ImageSourceStatusError,
)
from ironsbot.services.seer.render_pipeline import current_render

from .verified_file_cache import VerifiedFileCache

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from ironsbot.config.models.seer import RenderConfig
    from ironsbot.core.tasks import TaskSpawner
    from ironsbot.services.seer.images import SeerImageRequestSource, SeerImageSource


_NEGATIVE_STATUS_CODES = frozenset({404, 410})
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SeerAssetStoreLimits:
    memory_max_size_bytes: int
    disk_max_size_bytes: int
    max_network_concurrent: int
    negative_ttl_seconds: float


@dataclass(frozen=True, slots=True)
class _SharedAsset:
    task: asyncio.Task[bytes]
    progress: AssetProgress


class SeerAssetStore:
    """Cache image fetches with bounded memory, verified disk, and singleflight."""

    def __init__(
        self,
        source: SeerImageRequestSource,
        cache_dir: Path,
        limits: SeerAssetStoreLimits,
        *,
        spawn: TaskSpawner,
    ) -> None:
        self._source = source
        self._spawn = spawn
        self._memory = _MemoryAssetCache(limits.memory_max_size_bytes)
        self._disk = VerifiedFileCache(cache_dir, limits.disk_max_size_bytes)
        self._network = asyncio.Semaphore(limits.max_network_concurrent)
        self._negative_ttl_seconds = limits.negative_ttl_seconds
        self._negative: dict[str, float] = {}
        self._inflight: dict[str, _SharedAsset] = {}

    async def fetch(
        self,
        kind: ImageKind,
        key: str,
        *,
        fallback: bool = True,
    ) -> bytes:
        return await self._fetch_from(self._source, kind, key, fallback=fallback)

    def bind(self, source: SeerImageRequestSource) -> SeerImageSource:
        """Reuse storage and concurrency limits with an immutable request source."""
        return _BoundAssetSource(self, source)

    async def _fetch_from(
        self,
        source: SeerImageRequestSource,
        kind: ImageKind,
        key: str,
        *,
        fallback: bool,
    ) -> bytes:
        request = source.prepare(kind, key, fallback=fallback)
        cache_key = _cache_key(
            "prepared-image-v3-decoded",
            request.identity,
            kind,
            key,
        )
        started = time.monotonic()
        try:
            data, route = await self._get_or_fetch(
                cache_key, request.fetch, request.flight_policy
            )
        except ImageSourceError:
            if request.fallback is None:
                raise
            return request.fallback()
        if kind in {"pet_body", "pet_head", "mintmark"}:
            render = current_render.get()
            logger.info(
                "Seer asset ready: render=%s kind=%s key=%s source=%s elapsed=%.3fs",
                render.trace_id if render is not None else "-",
                *safe_asset_identity(kind, key),
                route,
                time.monotonic() - started,
            )
        return data

    async def _get_or_fetch(
        self,
        cache_key: str,
        fetch: Callable[[], Awaitable[bytes]],
        flight_policy: str,
    ) -> tuple[bytes, str]:
        if (asset := self._memory.get(cache_key)) is not None:
            return asset, "memory-cache"
        if self._is_negative(cache_key):
            asset_stage("缺失缓存")
            raise ImageSourceStatusError(404, "cached missing image")
        return await self._await_shared_fetch(cache_key, fetch, flight_policy)

    async def _await_shared_fetch(
        self,
        cache_key: str,
        fetch: Callable[[], Awaitable[bytes]],
        flight_policy: str,
    ) -> tuple[bytes, str]:
        flight_key = f"{cache_key}:{flight_policy}" if flight_policy else cache_key
        shared = self._inflight.get(flight_key)
        if shared is None:
            progress = AssetProgress(cache_key[:12])
            token = shared_asset_progress.set(progress)
            waiter_token = asset_wait.set(None)
            try:
                task = self._spawn(
                    self._load_or_fetch(cache_key, fetch),
                    name=f"seer-asset:{cache_key}",
                )
            finally:
                asset_wait.reset(waiter_token)
                shared_asset_progress.reset(token)
            shared = _SharedAsset(task, progress)
            self._inflight[flight_key] = shared
            task.add_done_callback(lambda done: self._finish_fetch(flight_key, done))
        if (waiter := asset_wait.get()) is not None:
            waiter.progress = shared.progress
            waiter.task = shared.task
        return await asyncio.shield(shared.task), shared.progress.source

    def _finish_fetch(self, cache_key: str, task: asyncio.Task[bytes]) -> None:
        shared = self._inflight.get(cache_key)
        if shared is not None and shared.task is task:
            self._inflight.pop(cache_key)
        if not task.cancelled():
            task.exception()

    async def _load_or_fetch(
        self,
        cache_key: str,
        fetch: Callable[[], Awaitable[bytes]],
    ) -> bytes:
        asset_stage("磁盘缓存读取")
        if (asset := await asyncio.to_thread(self._disk.get, cache_key)) is not None:
            if (progress := current_asset_progress()) is not None:
                progress.source = "disk-cache"
            self._memory.put(cache_key, asset)
            return asset
        return await self._fetch_and_store(cache_key, fetch)

    async def _fetch_and_store(
        self,
        cache_key: str,
        fetch: Callable[[], Awaitable[bytes]],
    ) -> bytes:
        try:
            asset_stage("下载名额排队")
            async with self._network:
                asset_stage("上游请求")
                token = asset_source.set("unknown")
                try:
                    asset = await fetch()
                    if (progress := current_asset_progress()) is not None:
                        progress.source = asset_source.get()
                finally:
                    asset_source.reset(token)
        except ImageSourceStatusError as error:
            if error.status_code in _NEGATIVE_STATUS_CODES:
                self._negative[cache_key] = (
                    time.monotonic() + self._negative_ttl_seconds
                )
            raise
        except ImageSourceError:
            raise
        if not asset:
            raise ImageSourceError("图片响应为空")
        self._negative.pop(cache_key, None)
        self._memory.put(cache_key, asset)
        asset_stage("缓存写入")
        await asyncio.to_thread(self._disk.put, cache_key, asset)
        return asset

    def _is_negative(self, cache_key: str) -> bool:
        expires_at = self._negative.get(cache_key)
        if expires_at is None:
            return False
        if expires_at > time.monotonic():
            return True
        self._negative.pop(cache_key, None)
        return False


@dataclass(frozen=True, slots=True)
class _BoundAssetSource:
    store: SeerAssetStore
    source: SeerImageRequestSource

    async def fetch(self, kind: ImageKind, key: str, *, fallback: bool = True) -> bytes:
        return await self.store._fetch_from(self.source, kind, key, fallback=fallback)


class _MemoryAssetCache:
    def __init__(self, max_size_bytes: int) -> None:
        self._max_size_bytes = max_size_bytes
        self._size_bytes = 0
        self._entries: OrderedDict[str, bytes] = OrderedDict()

    def get(self, key: str) -> bytes | None:
        value = self._entries.pop(key, None)
        if value is not None:
            self._entries[key] = value
        return value

    def put(self, key: str, value: bytes) -> None:
        previous = self._entries.pop(key, None)
        if previous is not None:
            self._size_bytes -= len(previous)
        if len(value) > self._max_size_bytes:
            return
        self._entries[key] = value
        self._size_bytes += len(value)
        while self._size_bytes > self._max_size_bytes:
            _key, evicted = self._entries.popitem(last=False)
            self._size_bytes -= len(evicted)


def _cache_key(*parts: str) -> str:
    encoded = "\0".join(parts).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_seer_asset_store(
    source: SeerImageRequestSource,
    cache_dir: Path,
    render_config: RenderConfig,
    *,
    spawn: TaskSpawner,
) -> SeerAssetStore:
    """Build the shared Seer image asset port from application configuration."""
    return SeerAssetStore(
        source,
        cache_dir,
        SeerAssetStoreLimits(
            memory_max_size_bytes=(
                render_config.asset_memory_max_size_mb * 1024 * 1024
            ),
            disk_max_size_bytes=(render_config.asset_cache_max_size_mb * 1024 * 1024),
            max_network_concurrent=render_config.asset_fetch_max_concurrent,
            negative_ttl_seconds=render_config.asset_negative_ttl_seconds,
        ),
        spawn=spawn,
    )
