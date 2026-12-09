# SPDX-License-Identifier: MIT
from __future__ import annotations

import hashlib
import importlib
from typing import TYPE_CHECKING

import httpx
import pytest

from ironsbot.app.lifecycle import TaskOwner
from ironsbot.integrations.http.clients import HttpClients
from ironsbot.integrations.http.seer_images import HttpSeerImageSource, ImageSourceError
from ironsbot.integrations.storage.seer_assets import (
    SeerAssetStore,
    SeerAssetStoreLimits,
)
from ironsbot.services.seer.images import (
    PublishedAssetRepository,
    PublishedRenderAssetSnapshot,
)
from tests.helpers.image_fixtures import png_fixture as _png

if TYPE_CHECKING:
    from pathlib import Path

HTTP_OK = 200
CORRECTED_REVISION = "c0ffee" * 6 + "c0ff"
OLDER_REVISION = "deadbeef" * 5
PNG_DATA = _png("corrected-portrait")
PORTRAIT_URL_TEMPLATE = (
    "https://raw.githubusercontent.com/Murmansk-Seer/seer-unity-assets/"
    "{revision}/newseer/assets/art/ui/assets/pet/body/1289.png"
)
SOURCE_COUNT = 2
REMOVED_MODULES = (
    "ironsbot.integrations.http.mapped_portraits",
    "ironsbot.integrations.http.portrait_package_evidence",
    "ironsbot.integrations.http.portrait_pixel_evidence",
    "ironsbot.integrations.seer_data.portrait_mappings",
    "ironsbot.services.seer.portrait_mapping",
    "ironsbot.services.seer.portrait_package_evidence",
    "ironsbot.services.seer.portrait_pixel_evidence",
)


def _snapshot(revision: str) -> PublishedRenderAssetSnapshot:
    return PublishedRenderAssetSnapshot(
        repositories={
            "default": PublishedAssetRepository(
                "Murmansk-Seer/seer-unity-assets", revision
            )
        },
        manifest_revision="assets-v2",
        scopes=frozenset({"pet_info"}),
    )


def _store(source: HttpSeerImageSource, directory: Path) -> SeerAssetStore:
    return SeerAssetStore(
        source,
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
async def test_pet_body_uses_corrected_snapshot_revision() -> None:
    urls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(HTTP_OK, content=PNG_DATA)

    snapshot = _snapshot(CORRECTED_REVISION)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        source = HttpSeerImageSource(
            HttpClients(cache=client, origin=client),
            asset_snapshot_getter=lambda: snapshot,
        )
        assert await source.fetch("pet_body", "1289") == PNG_DATA
    assert urls == [
        PORTRAIT_URL_TEMPLATE.format(revision=CORRECTED_REVISION),
    ]


@pytest.mark.asyncio
async def test_revision_bump_is_not_served_from_previous_cache(
    tmp_path: Path,
) -> None:
    urls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(HTTP_OK, content=PNG_DATA)

    state = {"snapshot": _snapshot(OLDER_REVISION)}
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        source = HttpSeerImageSource(
            HttpClients(cache=client, origin=client),
            asset_snapshot_getter=lambda: state["snapshot"],
        )
        store = _store(source, tmp_path)
        assert await store.fetch("pet_body", "1289") == PNG_DATA
        state["snapshot"] = _snapshot(CORRECTED_REVISION)
        assert await store.fetch("pet_body", "1289") == PNG_DATA
    assert urls == [
        PORTRAIT_URL_TEMPLATE.format(revision=OLDER_REVISION),
        PORTRAIT_URL_TEMPLATE.format(revision=CORRECTED_REVISION),
    ]


def test_correction_mapping_surface_is_gone() -> None:
    for module in REMOVED_MODULES:
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(module)
    snapshot = PublishedRenderAssetSnapshot(
        repositories={}, manifest_revision="assets-v2", scopes=frozenset()
    )
    assert not hasattr(snapshot, "portrait_mappings")


def _git_blob(data: bytes) -> str:
    """Return the Git blob id encoded by ``data``."""
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


@pytest.mark.asyncio
async def test_wrong_primary_png_is_rejected_and_backup_source_serves() -> None:
    expected = _png("corrected-portrait")
    wrong = _png("official-wrong-portrait")
    urls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        urls.append(url)
        if "raw.githubusercontent" in url:
            return httpx.Response(HTTP_OK, content=wrong)
        return httpx.Response(HTTP_OK, content=expected)

    snapshot = _snapshot(CORRECTED_REVISION)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        source = HttpSeerImageSource(
            HttpClients(cache=client, origin=client),
            asset_snapshot_getter=lambda: snapshot,
            asset_blob_getter=lambda _kind, _key, _snap: _git_blob(expected),
        )
        assert await source.fetch("pet_body", "1289") == expected
    assert len(urls) == SOURCE_COUNT


@pytest.mark.asyncio
async def test_wrong_png_on_every_source_fails_instead_of_serving(
    tmp_path: Path,
) -> None:
    expected = _png("corrected-portrait")
    wrong = _png("official-wrong-portrait")

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTP_OK, content=wrong)

    snapshot = _snapshot(CORRECTED_REVISION)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        source = HttpSeerImageSource(
            HttpClients(cache=client, origin=client),
            asset_snapshot_getter=lambda: snapshot,
            asset_blob_getter=lambda _kind, _key, _snap: _git_blob(expected),
        )
        store = _store(source, tmp_path)
        with pytest.raises(ImageSourceError):
            await store.fetch("pet_body", "1289", fallback=False)
    assert not [path for path in tmp_path.rglob("*") if path.is_file()]  # noqa: ASYNC240
