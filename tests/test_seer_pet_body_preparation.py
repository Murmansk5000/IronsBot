# SPDX-License-Identifier: MIT

from __future__ import annotations

import asyncio
from io import BytesIO
from threading import Event, Lock
from typing import TYPE_CHECKING

import pytest
from PIL import Image

from ironsbot.integrations.seer_data import pet_body_preparation as body
from ironsbot.integrations.seer_data.pet_info_renderer import _load_render_asset
from ironsbot.services.seer.images import ImageSourceError, placeholder_image
from ironsbot.services.seer.render_assets import RenderAssetSession

if TYPE_CHECKING:
    from pytest import MonkeyPatch

    from ironsbot.services.seer.render_cache import RenderCacheEntry


def _png(color: int) -> bytes:
    with Image.new("RGBA", (2, 1), (color, 0, 12, 61)) as image:
        image.putpixel((1, 0), (74, 0, 16, 0))
        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()


@pytest.mark.asyncio
async def test_reuses_bytes_but_distinguishes_updated_content() -> None:
    preparer = body.PetBodyPreparer(spawn=asyncio.create_task)
    first = await preparer.prepare(_png(1))
    assert await preparer.prepare(_png(1)) is first
    second = await preparer.prepare(_png(2))
    assert second != first
    with Image.open(BytesIO(first)) as image:
        assert image.size == (2, 1)
        assert image.getpixel((0, 0)) == (74, 0, 16, 0)
        assert image.getpixel((1, 0)) == (1, 0, 12, 61)


@pytest.mark.asyncio
async def test_lru_is_bounded_by_encoded_bytes(monkeypatch: MonkeyPatch) -> None:
    seen: list[bytes] = []

    def transform(data: bytes) -> bytes:
        seen.append(data)
        return data

    monkeypatch.setattr(body, "flip_pet_body", transform)
    limit = 4
    preparer = body.PetBodyPreparer(spawn=asyncio.create_task, max_cache_bytes=limit)
    for value in (b"aa", b"bb", b"aa", b"cc", b"aa", b"bb", b"large", b"large"):
        assert await preparer.prepare(value) == value
        assert preparer.cached_bytes <= limit
    assert seen == [b"aa", b"bb", b"cc", b"bb", b"large", b"large"]


@pytest.mark.asyncio
async def test_conversions_share_work_and_survive_a_cancelled_waiter(
    monkeypatch: MonkeyPatch,
) -> None:
    release = Event()
    started = Event()
    lock = Lock()
    launched: list[bytes] = []
    slots = 2

    def transform(data: bytes) -> bytes:
        with lock:
            launched.append(data)
            if len(launched) == slots:
                started.set()
        assert release.wait(5)
        return data

    monkeypatch.setattr(body, "flip_pet_body", transform)
    preparer = body.PetBodyPreparer(spawn=asyncio.create_task)
    first = asyncio.create_task(preparer.prepare(b"one"))
    duplicate = asyncio.create_task(preparer.prepare(b"one"))
    second = asyncio.create_task(preparer.prepare(b"two"))
    third = asyncio.create_task(preparer.prepare(b"three"))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert set(launched) == {b"one", b"two"}
    finally:
        release.set()
        results = await asyncio.gather(
            first, duplicate, second, third, return_exceptions=True
        )
    assert results[1:] == [b"one", b"two", b"three"]
    assert sorted(launched) == [b"one", b"three", b"two"]


@pytest.mark.asyncio
async def test_placeholder_and_corrupt_source_are_not_cached() -> None:
    class MissingSource:
        async def fetch(self, kind: str, key: str, *, fallback: bool = True) -> bytes:
            del kind, key, fallback
            raise ImageSourceError("missing")

    class CorruptSource:
        async def fetch(self, kind: str, key: str, *, fallback: bool = True) -> bytes:
            del kind, key, fallback
            return b"not a png"

    class NoCache:
        def entry(self, category: str, content_key: str) -> RenderCacheEntry:
            pytest.fail(f"unexpected cache access: {category}/{content_key}")

    preparer = body.PetBodyPreparer(spawn=asyncio.create_task)
    session = RenderAssetSession(MissingSource(), cache=NoCache())
    for source in (session, CorruptSource(), CorruptSource()):
        result = await _load_render_asset(
            source, "pet_body", "1", prepare_body=preparer
        )
        assert result.error is not None
        assert result.data == placeholder_image("pet_body")
        assert preparer.cached_bytes == 0
