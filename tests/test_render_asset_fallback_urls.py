from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import TYPE_CHECKING

import httpx
import pytest
from sqlalchemy import text
from sqlmodel import Session

from ironsbot.integrations.http.clients import HttpClients
from ironsbot.integrations.http.seer_images import HttpSeerImageSource
from ironsbot.integrations.seer_data.database import _read_publication
from ironsbot.services.seer.images import (
    ImageSourceError,
    parse_published_render_asset_snapshot,
)
from tests.helpers.image_fixtures import png_fixture
from tests.test_seer_database_version import _create_release

if TYPE_CHECKING:
    from pathlib import Path

CNB = (
    "https://cnb.cool/SeerAPI/seer-unity-assets/-/git/raw/"
    + "a" * 40
    + "/newseer/assets/art/ui/assets/pet/body/1287.png"
)
OFFICIAL = "https://seerh5.61.com/resource/assets/fightResource/pet/1287.png"


def _metadata(urls: list) -> dict[str, str]:
    return {
        "render_asset_manifest_contract_version": "3",
        "render_asset_manifest_revision": "v1",
        "render_asset_manifest_repositories": json.dumps(
            {
                "default": {
                    "repository": "Murmansk-Seer/seer-unity-assets",
                    "revision": "a" * 40,
                }
            }
        ),
        "render_asset_fallback_urls": json.dumps({"pet_body": {"1289": urls}}),
    }


def test_metadata_parses_strictly_and_changes_cache_identity() -> None:
    snapshot = parse_published_render_asset_snapshot(
        _metadata([CNB, OFFICIAL]), contract_version="3"
    )
    assert snapshot is not None
    assert snapshot.fallback_urls["pet_body"]["1289"] == (CNB, OFFICIAL)
    assert snapshot.cache_identity != replace(snapshot, fallback_urls={}).cache_identity
    for url in (
        CNB + "?bad=1",
        CNB.replace("cnb.cool", "evil.example"),
        OFFICIAL.replace("https:", "http:"),
        CNB.replace("a" * 40, "main"),
    ):
        assert (
            parse_published_render_asset_snapshot(
                _metadata([url]), contract_version="3"
            )
            is None
        )
    assert (
        parse_published_render_asset_snapshot(_metadata([5]), contract_version="3")
        is None
    )


def test_database_reads_fallback_metadata(tmp_path: Path) -> None:
    engine, _ = _create_release(tmp_path / "release.sqlite", ("pet_info",))
    with Session(engine) as session:
        session.execute(
            text("INSERT INTO seerapi_metadata (key, value) VALUES (:key, :value)"),
            {
                "key": "render_asset_fallback_urls",
                "value": _metadata([CNB])["render_asset_fallback_urls"],
            },
        )
        session.commit()
    assets = _read_publication(engine).assets
    assert assets is not None
    assert assets.fallback_urls["pet_body"]["1289"] == (CNB,)


@pytest.mark.asyncio
@pytest.mark.parametrize("blob_case", ["match", "mismatch", "absent"])
async def test_alternate_requires_authoritative_blob_and_correct_bytes(
    blob_case: str,
) -> None:
    good = png_fixture("expected")
    wrong = png_fixture("wrong")
    expected = hashlib.sha1(b"blob %d\x00" % len(good) + good).hexdigest()
    snapshot = parse_published_render_asset_snapshot(
        _metadata([CNB, OFFICIAL]), contract_version="3"
    )
    assert snapshot is not None
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if str(request.url) == CNB:
            return httpx.Response(200, content=good if blob_case == "match" else wrong)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        source = HttpSeerImageSource(
            HttpClients(cache=client, origin=client),
            asset_snapshot_getter=lambda: snapshot,
            asset_blob_getter=lambda *_: None if blob_case == "absent" else expected,
        )
        if blob_case == "match":
            assert await source.fetch("pet_body", "1289", fallback=False) == good
        else:
            with pytest.raises(ImageSourceError):
                await source.fetch("pet_body", "1289", fallback=False)
    assert "raw.githubusercontent.com" in seen[0] and "cdn.jsdelivr.net" in seen[1]
    assert (CNB in seen) == (blob_case != "absent")
    assert (OFFICIAL in seen) == (blob_case == "mismatch")
