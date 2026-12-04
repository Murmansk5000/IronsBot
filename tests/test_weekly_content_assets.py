# SPDX-License-Identifier: GPL-3.0-or-later
import hashlib

import pytest
from sqlmodel import Session, create_engine

from ironsbot.weekly_content.assets import PinnedThumbnail, thumbnail_key
from ironsbot.weekly_content.index import NewContentItem
from ironsbot.weekly_content.repository import load_weekly_thumbnails

PNG = b"\x89PNG\r\n\x1a\nfixture"
REVISION = "a" * 40
SOURCE = f"example/images@{REVISION}:pet/25.png"


def test_manifest_matches_bytes_and_fixes_github_origin() -> None:
    blob = hashlib.sha1(
        b"blob " + str(len(PNG)).encode("ascii") + b"\0" + PNG, usedforsecurity=False
    ).hexdigest()
    asset = PinnedThumbnail.from_manifest(f"{SOURCE}#blob:{blob}", "")
    assert asset is not None
    assert (
        asset.url
        == f"https://raw.githubusercontent.com/example/images/{REVISION}/pet/25.png"
    )
    assert asset.matches(PNG)
    assert not asset.matches(PNG + b"-edited")


@pytest.mark.parametrize(
    "source",
    [
        "https://example.invalid/image.png",
        f"example/images@{REVISION}:../25.png",
        f"example/images@{REVISION}:pet//25.png",
        "example/images@main:pet/25.png",
    ],
)
def test_manifest_rejects_non_immutable_sources(source: str) -> None:
    assert (
        PinnedThumbnail.from_manifest(source, hashlib.sha256(PNG).hexdigest()) is None
    )


def test_manifest_distinguishes_legacy_from_missing_image() -> None:
    with Session(create_engine("sqlite://")) as session:
        assert load_weekly_thumbnails(session, {("pet_head", "25")}) is None
        connection = session.connection()
        connection.exec_driver_sql(
            "CREATE TABLE render_asset_manifest (asset_kind TEXT, asset_key TEXT, "
            "source TEXT, sha256 TEXT, available INTEGER)"
        )
        connection.exec_driver_sql(
            "INSERT INTO render_asset_manifest VALUES (?, ?, ?, ?, ?)",
            ("pet_head", "25", SOURCE, hashlib.sha256(PNG).hexdigest(), 1),
        )
        assets = load_weekly_thumbnails(
            session, {("pet_head", "25"), ("pet_head", "26")}
        )
        assert assets is not None
        assert set(assets) == {("pet_head", "25")}
        assert assets["pet_head", "25"].matches(PNG)


def test_skin_uses_published_resource_id_only() -> None:
    assert thumbnail_key(NewContentItem("pet_skin", 25, "skin", 0, {})) is None
    assert thumbnail_key(
        NewContentItem("pet_skin", 25, "skin", 0, {"resource_id": 1400025})
    ) == ("pet_body", "1400025")
