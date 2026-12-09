# SPDX-License-Identifier: MIT
"""Official bundles must be shared and authenticated before decoding."""

import asyncio
import hashlib
from dataclasses import replace

import httpx
import pytest

from ironsbot.app.lifecycle import TaskOwner
from ironsbot.integrations.http import official_seer_assets as assets
from ironsbot.services.seer.images import ImageSourceError


@pytest.mark.asyncio
async def test_bundle_shared_across_keys_and_waiter_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match = assets.official_texture("pet_body", "1400224")
    neighbor = assets.official_texture("pet_body", "1400207")
    assert match and neighbor
    real, first = match
    _, second = neighbor
    content = b"fixture"
    bundle = replace(
        real, size=len(content), sha256=hashlib.sha256(content).hexdigest()
    )
    monkeypatch.setitem(assets._CATALOG, bundle, (first, second))
    monkeypatch.setattr(
        assets,
        "_decode",
        lambda _, entries: {item.path: item.path.encode() for item in entries},
    )
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        started.set()
        await release.wait()
        return httpx.Response(200, content=content)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        source = assets.OfficialSeerAssets(client, spawn=TaskOwner().create)
        abandoned = asyncio.create_task(source.fetch(bundle, first))
        await started.wait()
        abandoned.cancel()
        with pytest.raises(asyncio.CancelledError):
            await abandoned
        release.set()
        assert await source.fetch(bundle, second) == second.path.encode()
        assert await source.fetch(bundle, first) == first.path.encode()
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"x", b"x" * 128])
async def test_invalid_bundle_never_reaches_decoder(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    match = assets.official_texture("mintmark", "10001")
    assert match
    original, texture = match
    bundle = replace(original, size=1)

    def forbidden(*_args: object) -> None:
        pytest.fail("unverified bundle reached the decoder")

    monkeypatch.setattr(assets, "_decode", forbidden)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    ) as client:
        with pytest.raises(ImageSourceError):
            await assets.OfficialSeerAssets(client, spawn=TaskOwner().create).fetch(
                bundle, texture
            )
