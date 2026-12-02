# SPDX-License-Identifier: MIT
"""Prepare mirrored pet body PNGs without repeating successful conversions."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from hashlib import sha256
from io import BytesIO
from typing import TYPE_CHECKING

from PIL import Image

if TYPE_CHECKING:
    from ironsbot.core.tasks import TaskSpawner

_TRANSFORM_VERSION = "mirrored-png-v1"
_MAX_CACHE_BYTES = 32 * 1024**2


def flip_pet_body(data: bytes) -> bytes:
    with (
        Image.open(BytesIO(data)) as source,
        source.transpose(Image.Transpose.FLIP_LEFT_RIGHT) as flipped,
    ):
        output = BytesIO()
        flipped.save(output, format="PNG", compress_level=1)
        return output.getvalue()


class PetBodyPreparer:
    """Application-owned, byte-bounded cache of successful transformations."""

    def __init__(
        self, *, spawn: TaskSpawner, max_cache_bytes: int = _MAX_CACHE_BYTES
    ) -> None:
        self._spawn = spawn
        self._limit = max_cache_bytes
        self._slots = asyncio.Semaphore(2)
        self._cache: OrderedDict[str, bytes] = OrderedDict()
        self._inflight: dict[str, asyncio.Task[bytes]] = {}
        self._size = 0

    @property
    def cached_bytes(self) -> int:
        return self._size

    async def prepare(self, data: bytes) -> bytes:
        key = f"{_TRANSFORM_VERSION}:{sha256(data).hexdigest()}"
        if (cached := self._cache.get(key)) is not None:
            self._cache.move_to_end(key)
            return cached
        task = self._inflight.get(key)
        if task is None:
            task = self._spawn(self._transform(key, data), name=f"pet-body:{key[-12:]}")
            self._inflight[key] = task
            task.add_done_callback(lambda done: self._finish(key, done))
        return await asyncio.shield(task)

    def _finish(self, key: str, task: asyncio.Task[bytes]) -> None:
        if self._inflight.get(key) is task:
            self._inflight.pop(key)
        if not task.cancelled():
            task.exception()

    async def _transform(self, key: str, data: bytes) -> bytes:
        async with self._slots:
            prepared = await asyncio.to_thread(flip_pet_body, data)
        if len(prepared) <= self._limit:
            while self._size + len(prepared) > self._limit:
                _, evicted = self._cache.popitem(last=False)
                self._size -= len(evicted)
            self._cache[key] = prepared
            self._size += len(prepared)
        return prepared
