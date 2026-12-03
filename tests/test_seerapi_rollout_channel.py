# SPDX-License-Identifier: MIT
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from ironsbot.app import seerapi_rollout
from ironsbot.app.operations_composition import start_data_sync_resource
from ironsbot.app.seerapi_rollout import (
    LEGACY_URL,
    PAIRED_RELEASE_ENV,
    PREVIOUS_CHECKSUM_URL,
    PREVIOUS_URL,
    RELEASE_URL,
    VERIFIED_CHECKSUM_URL,
    paired_release_required,
    seerapi_source_for_release,
)
from ironsbot.config.models.operations import DataSourceConfig


def test_image_marker_is_not_overridden_by_inherited_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker = tmp_path / ".ironsbot-paired-seerapi"
    monkeypatch.setattr(seerapi_rollout, "PAIRED_IMAGE_MARKER", marker)
    monkeypatch.setenv(PAIRED_RELEASE_ENV, "4")
    assert not paired_release_required()
    marker.touch()
    assert paired_release_required()


def test_legacy_channel_preserves_rollback_path() -> None:
    source = DataSourceConfig(
        url=LEGACY_URL,
        fingerprint_url=LEGACY_URL + ".sha256",
        local_path="data/seerapi-data.sqlite",
        interval_minutes=17,
    )
    new = seerapi_source_for_release(source)
    assert source.url == LEGACY_URL
    assert new.url == RELEASE_URL
    assert new.fingerprint_url == VERIFIED_CHECKSUM_URL
    assert Path(new.local_path) == Path("data/seerapi-data-v5.sqlite")
    assert Path(source.local_path) != Path(new.local_path)
    assert new.interval_minutes == source.interval_minutes
    assert seerapi_source_for_release(new) == new


def test_legacy_file_already_named_v4_is_not_reused() -> None:
    source = DataSourceConfig(url=LEGACY_URL, local_path="data/cache-v4.sqlite")
    assert Path(seerapi_source_for_release(source).local_path) != Path(
        source.local_path
    )


def test_explicit_v4_source_switches_channel_without_reusing_its_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PAIRED_RELEASE_ENV, "5")
    source = DataSourceConfig(
        url=PREVIOUS_URL,
        fingerprint_url=PREVIOUS_CHECKSUM_URL,
        local_path="data/seerapi-data-v4.sqlite",
    )
    selected = seerapi_source_for_release(source)
    assert selected.url == RELEASE_URL
    assert selected.fingerprint_url == VERIFIED_CHECKSUM_URL
    assert Path(selected.local_path) != Path(source.local_path)


def test_custom_sources_are_not_silently_overwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = DataSourceConfig(
        url="https://example.invalid/data", local_path="custom.db"
    )
    monkeypatch.delenv(PAIRED_RELEASE_ENV, raising=False)
    assert seerapi_source_for_release(source) is source
    monkeypatch.setenv(PAIRED_RELEASE_ENV, "5")
    with pytest.raises(RuntimeError, match="official v5"):
        seerapi_source_for_release(source)


def test_rejects_cross_channel_fingerprint() -> None:
    source = DataSourceConfig(
        url=RELEASE_URL,
        fingerprint_url=LEGACY_URL + ".sha256",
        local_path="data/cache.sqlite",
    )
    with pytest.raises(RuntimeError, match="same release channel"):
        seerapi_source_for_release(source)


@pytest.mark.parametrize("loaded", [False, True])
@pytest.mark.asyncio
async def test_startup_requires_loaded_v5(
    monkeypatch: pytest.MonkeyPatch, *, loaded: bool
) -> None:
    monkeypatch.setenv(PAIRED_RELEASE_ENV, "5")
    service = Mock(startup=AsyncMock(return_value="status"))
    notice = Mock()
    database = Mock()
    database.render_asset_snapshot.return_value = object() if loaded else None
    if loaded:
        await start_data_sync_resource(service, notice, Mock(), database)
        notice.add.assert_called_once()
    else:
        with pytest.raises(RuntimeError, match="refusing startup"):
            await start_data_sync_resource(service, notice, Mock(), database)
        notice.add.assert_not_called()
