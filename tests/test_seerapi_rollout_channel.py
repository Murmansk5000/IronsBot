# SPDX-License-Identifier: MIT
from unittest.mock import AsyncMock, Mock

import pytest

from ironsbot.app.operations_composition import start_data_sync_resource
from ironsbot.config.models.operations import DataSourceConfig, DataSyncConfig
from ironsbot.integrations.db_registry import DatabaseManager
from ironsbot.integrations.db_sync.runner import (
    OFFICIAL_DIGEST_URL,
    OFFICIAL_URL,
    DatabaseSync,
)


def test_default_source_is_the_official_current_feed() -> None:
    source = DataSyncConfig().sources["seerapi"]
    assert (source.url, source.fingerprint_url) == (OFFICIAL_URL, OFFICIAL_DIGEST_URL)
    DatabaseSync(DatabaseManager()).register(
        "seerapi", source, require_fingerprint=True
    )


@pytest.mark.parametrize(
    "url,digest",
    [
        ("https://example.invalid/db", OFFICIAL_DIGEST_URL),
        (OFFICIAL_URL, "https://example.invalid/digest"),
        ("", ""),
    ],
)
def test_other_runtime_sources_are_rejected(url: str, digest: str) -> None:
    source = DataSourceConfig(
        url=url, fingerprint_url=digest, local_path="cache.sqlite"
    )
    with pytest.raises(ValueError, match="official latest"):
        DatabaseSync(DatabaseManager()).register(
            "seerapi", source, require_fingerprint=True
        )


@pytest.mark.parametrize("loaded", [False, True])
@pytest.mark.asyncio
async def test_startup_requires_verified_data(*, loaded: bool) -> None:
    service = Mock(startup=AsyncMock(return_value="status"))
    notice, database = Mock(), Mock()
    database.render_asset_snapshot.return_value = object() if loaded else None
    if loaded:
        await start_data_sync_resource(service, notice, Mock(), database)
        notice.add.assert_called_once()
    else:
        with pytest.raises(RuntimeError, match="No verified SeerAPI"):
            await start_data_sync_resource(service, notice, Mock(), database)
