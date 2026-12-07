# SPDX-License-Identifier: MIT
# ruff: noqa: ASYNC240
import hashlib
import sqlite3
from pathlib import Path

import httpx
import pytest
from test_seer_database_version import _create_release

from ironsbot.config.models.operations import DataSourceConfig
from ironsbot.integrations.db_registry import DatabaseManager
from ironsbot.integrations.db_sync import runner
from ironsbot.integrations.db_sync.runner import (
    OFFICIAL_DIGEST_URL,
    OFFICIAL_URL,
    DatabaseSync,
)
from ironsbot.integrations.seer_data.database import SeerDatabase


@pytest.mark.asyncio
async def test_official_feed_cache_failures_and_recovery(  # noqa: PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "release.sqlite"
    engine, _ = _create_release(source, ("pet_info",))
    engine.dispose()
    original = source.read_bytes()
    state = {
        "content": original,
        "digest": hashlib.sha256(original).hexdigest(),
        "offline": True,
    }
    client = httpx.AsyncClient

    def respond(request: httpx.Request) -> httpx.Response:
        if state["offline"]:
            raise httpx.ConnectError("offline", request=request)
        if request.method == "HEAD":
            return httpx.Response(200, request=request)
        if str(request.url) == OFFICIAL_DIGEST_URL:
            return httpx.Response(200, text=state["digest"], request=request)
        return httpx.Response(200, content=state["content"], request=request)

    monkeypatch.setattr(
        runner.httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs),
    )
    config = DataSourceConfig(
        url=OFFICIAL_URL,
        fingerprint_url=OFFICIAL_DIGEST_URL,
        local_path=str(tmp_path / "cache.sqlite"),
    )

    def start():
        manager = DatabaseManager()
        database = SeerDatabase(manager, merge_connected_mintmarks=True)
        sync = DatabaseSync(manager)
        sync.register("seerapi", config, require_fingerprint=True)
        sync.prepare_all()
        return manager, database, sync

    manager, database, sync = start()
    assert not await sync.sync_database("seerapi")
    assert not sync.load_cached_database("seerapi")
    assert database.render_asset_snapshot() is None
    state["offline"] = False
    assert await sync.sync_database("seerapi")
    assert database.render_asset_snapshot() is not None
    assert Path(config.local_path + ".verified").exists()
    manager.close()

    manager, database, sync = start()
    state["offline"] = True
    assert not await sync.sync_database("seerapi")
    assert sync.load_cached_database("seerapi")
    assert database.render_asset_snapshot() is not None
    state["offline"] = False
    state["digest"] = "0" * 64
    assert not await sync.sync_database("seerapi")
    assert database.render_asset_snapshot() is not None
    assert Path(config.local_path).read_bytes() == original
    state["content"] = b"not a sqlite database"
    state["digest"] = hashlib.sha256(state["content"]).hexdigest()
    assert not await sync.sync_database("seerapi")
    assert Path(config.local_path).read_bytes() == original
    broken = tmp_path / "missing-table.sqlite"
    broken.write_bytes(original)
    with sqlite3.connect(broken) as connection:
        connection.execute("DROP TABLE peak_cost_pool")
    state["content"] = broken.read_bytes()
    state["digest"] = hashlib.sha256(state["content"]).hexdigest()
    assert not await sync.sync_database("seerapi")
    assert Path(config.local_path).read_bytes() == original
    with sqlite3.connect(source) as connection:
        connection.execute(
            "UPDATE seerapi_metadata SET value='assets-v2' "
            "WHERE key='render_asset_manifest_revision'"
        )
    state["content"] = source.read_bytes()
    state["digest"] = hashlib.sha256(state["content"]).hexdigest()
    assert await sync.sync_database("seerapi")
    assert database.render_asset_snapshot().manifest_revision == "assets-v2"
    assert Path(config.local_path).read_bytes() == state["content"]
    manager.close()
    Path(config.local_path).write_bytes(b"tampered")
    manager, database, sync = start()
    assert not sync.load_cached_database("seerapi")
    assert database.render_asset_snapshot() is None
    manager.close()
