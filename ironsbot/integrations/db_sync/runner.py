# SPDX-License-Identifier: MIT
from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
from anyio import Path as AsyncPath
from anyio import to_thread
from sqlalchemy.exc import SQLAlchemyError

from ironsbot.config.models.operations import SEERAPI_DATA_RELEASE
from ironsbot.core.time import now
from ironsbot.integrations.db_sync.github_actions import (
    WorkflowRunResult,
    trigger_and_wait_workflow,
)
from ironsbot.integrations.db_sync.models import SyncEntry, SyncStatus, VersionInfo
from ironsbot.integrations.db_sync.storage import (
    _fetch_remote_timestamp,
    _file_timestamp,
    _fingerprint_content,
    _fingerprint_file,
    _normalize_fingerprint,
    _valid_local_baseline,
    _validate_fingerprint,
    _write_bytes_atomic,
)
from ironsbot.services.operations.data_update import (
    DataUpdate,
    DataVersion,
    valid_official_version,
)

from . import formatting as sync_formatting
from . import remote_build as sync_remote_build
from .transport import (
    download_response,
    request_host,
    retry_connection,
    transport_summary,
)

logger = logging.getLogger(__name__)
OFFICIAL_URL = f"{SEERAPI_DATA_RELEASE}/seerapi-data-latest/seerapi-data.sqlite"
OFFICIAL_DIGEST_URL = (
    f"{SEERAPI_DATA_RELEASE}/seerapi-data-latest/seerapi-data-verified.sha256"
)


def _cache_marker(path: str) -> Path:
    return Path(path + ".verified")


def _trusted_cache(path: str) -> bool:
    try:
        return _cache_marker(path).read_text(
            encoding="ascii"
        ).strip() == _fingerprint_file(path)
    except (OSError, UnicodeError):
        return False


def _mark_cache(path: str, digest: str) -> None:
    _write_bytes_atomic(str(_cache_marker(path)), (digest + "\n").encode("ascii"))


MISSING_REQUIRED_FINGERPRINT = "Verified database publication fingerprint is missing"


def _require_publication_fingerprint(fingerprint: str | None) -> None:
    if fingerprint is None:
        raise ValueError(MISSING_REQUIRED_FINGERPRINT)


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping
    from datetime import datetime

    from ironsbot.config.models.operations import DataSourceConfig
    from ironsbot.integrations.db_registry import DatabaseManager
    from ironsbot.integrations.db_sync.models import GetFingerprintFn
    from ironsbot.runtime.cache_paths import CachePaths


@dataclass(slots=True)
class DatabaseSync:
    databases: DatabaseManager
    cache_paths: CachePaths | None = None
    registered_syncs: dict[str, SyncEntry] = field(default_factory=dict)
    registered_local_databases: dict[str, str] = field(default_factory=dict)
    prepared_databases: set[str] = field(default_factory=set)
    fingerprints: dict[str, str] = field(default_factory=dict)
    last_sync_statuses: dict[str, SyncStatus] = field(default_factory=dict)
    remote_build_results: dict[str, WorkflowRunResult] = field(default_factory=dict)
    describe_database: Callable[[str], DataVersion] | None = None
    on_updated: Callable[[DataUpdate], Awaitable[None]] | None = None
    _reported_updates: set[str] = field(default_factory=set)
    _sync_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    _sync_all_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def register(
        self, name: str, source: DataSourceConfig, *, require_fingerprint: bool = False
    ) -> None:
        fingerprint_url = source.fingerprint_url
        if (
            name == "seerapi"
            and source.url == OFFICIAL_URL
            and fingerprint_url == OFFICIAL_URL + ".sha256"
        ):
            fingerprint_url = OFFICIAL_DIGEST_URL
        if name == "seerapi" and (
            source.url != OFFICIAL_URL or fingerprint_url != OFFICIAL_DIGEST_URL
        ):
            message = (
                "SeerAPI requires the official latest database and verified checksum"
            )
            raise ValueError(message)
        if source.url:
            self.registered_syncs[name] = SyncEntry(
                sync_url=source.url,
                sync_interval_minutes=source.interval_minutes,
                get_fingerprint=self._fingerprint_getter(fingerprint_url),
                local_path=source.local_path,
                remote_build=source.remote_build,
                sync_interval_second=source.interval_second,
                require_fingerprint=require_fingerprint or name == "seerapi",
            )
            return
        self.registered_local_databases[name] = source.local_path

    def has_databases(self) -> bool:
        return bool(self.registered_syncs or self.registered_local_databases)

    def remote_names(self) -> tuple[str, ...]:
        return tuple(self.registered_syncs)

    def remote_build_names(self) -> tuple[str, ...]:
        return tuple(
            name
            for name, entry in self.registered_syncs.items()
            if entry.remote_build is not None and entry.remote_build.enabled
        )

    def schedules(self) -> tuple[tuple[str, int, int], ...]:
        return tuple(
            (name, entry.sync_interval_minutes, entry.sync_interval_second)
            for name, entry in self.registered_syncs.items()
        )

    def is_running(self) -> bool:
        return self._sync_all_lock.locked() or any(
            self._lock(name).locked() for name in self.registered_syncs
        )

    def prepare_all(self) -> None:
        for name in self.registered_syncs:
            self._prepare_remote_database(name)
        for name, file_path in self.registered_local_databases.items():
            self._prepare_local_database(name, file_path)

    def load_all_cached(self) -> None:
        for name in self.registered_syncs:
            self.load_cached_database(name)

    def load_failed_cached(self, results: dict[str, bool]) -> dict[str, bool]:
        return {
            name: self.load_cached_database(name)
            for name, ok in results.items()
            if not ok
        }

    async def sync_database(  # noqa: C901, PLR0911, PLR0912, PLR0915
        self,
        name: str,
    ) -> bool:
        entry = self.registered_syncs.get(name)
        if entry is None:
            return False

        async with self._lock(name):
            local_before = VersionInfo(
                fingerprint=(
                    _fingerprint_file(entry.local_path)
                    if entry.local_path is not None
                    else None
                ),
                timestamp=(
                    _file_timestamp(entry.local_path)
                    if entry.local_path is not None
                    else None
                ),
            )
            remote = VersionInfo()
            tmp_path: AsyncPath | None = None
            previous = self._describe(name, local_before.fingerprint)

            try:
                async with httpx.AsyncClient(
                    follow_redirects=True,
                    timeout=httpx.Timeout(30.0, read=120.0),
                ) as client:
                    fingerprint: str | None = None
                    if entry.get_fingerprint is not None:
                        try:
                            fingerprint = _normalize_fingerprint(
                                await entry.get_fingerprint(client)
                            )
                        except Exception as error:
                            if entry.require_fingerprint:
                                if isinstance(error, httpx.HTTPError):
                                    raise
                                message = "Unreadable publication fingerprint"
                                raise ValueError(message) from error
                            logger.warning(
                                "数据库 '%s' 指纹检查失败，将继续执行同步：%s",
                                name,
                                transport_summary(error)
                                if isinstance(error, httpx.HTTPError)
                                else type(error).__name__,
                            )

                    if entry.require_fingerprint:
                        _require_publication_fingerprint(fingerprint)
                    remote = VersionInfo(fingerprint=fingerprint)
                    if self._load_matching_local_cache(
                        name,
                        entry,
                        local_before,
                        remote,
                        fingerprint,
                    ):
                        return True
                    if (
                        fingerprint is not None
                        and fingerprint == self.fingerprints.get(name)
                        and not entry.local_path
                    ):
                        logger.debug(
                            f"数据库 '{name}' 指纹未变化 ({fingerprint})，跳过同步"
                        )
                        self.last_sync_statuses[name] = SyncStatus(
                            ok=True,
                            skipped=True,
                            local_before=local_before,
                            remote=remote,
                            message="内存版本与远端一致，无需更新",
                        )
                        return True

                    remote = VersionInfo(
                        fingerprint=fingerprint,
                        timestamp=await _fetch_remote_timestamp(client, entry.sync_url),
                    )
                    logger.info(f"开始从 {entry.sync_url} 同步数据库 '{name}'...")
                    content = bytearray()
                    async with download_response(client, entry.sync_url) as response:
                        response.raise_for_status()
                        async for chunk in response.aiter_bytes(chunk_size=8192):
                            content.extend(chunk)

                content_bytes = bytes(content)
                content_fingerprint = _fingerprint_content(content_bytes)
                if name == "seerapi":
                    _validate_fingerprint(fingerprint, content_fingerprint)
                download_directory: str | None = None
                if self.cache_paths is not None:
                    downloads_path = self.cache_paths.downloads_dir()
                    downloads_path.mkdir(parents=True, exist_ok=True)
                    download_directory = str(downloads_path)
                fd, tmp_name = tempfile.mkstemp(
                    suffix=".sqlite",
                    dir=download_directory,
                )
                os.close(fd)
                tmp_path = AsyncPath(tmp_name)
                await tmp_path.write_bytes(content_bytes)
                self.databases.load_from_file(name, str(tmp_path))
                notify_update = (
                    name in {"seerapi", "aliases"}
                    and self.on_updated is not None
                    and entry.local_path is not None
                    and local_before.fingerprint is not None
                    and (
                        name == "seerapi"
                        or content_fingerprint != local_before.fingerprint
                    )
                    and await to_thread.run_sync(
                        _valid_local_baseline, entry.local_path
                    )
                )
                cache_saved, local_timestamp_after = await self._save_local_cache(
                    name,
                    entry,
                    content_bytes,
                    local_before,
                )
                self.fingerprints[name] = fingerprint or content_fingerprint
                if remote.fingerprint is None:
                    remote = VersionInfo(
                        fingerprint=content_fingerprint,
                        timestamp=remote.timestamp,
                    )

                size_mb = len(content) / (1024 * 1024)
                logger.info(
                    f"数据库 '{name}' 已同步到内存，源文件大小: {size_mb:.2f} MB"
                )
                self.last_sync_statuses[name] = SyncStatus(
                    ok=cache_saved,
                    skipped=False,
                    local_before=local_before,
                    remote=remote,
                    message=(
                        "已更新" if cache_saved else "已加载到内存，但本地缓存写入失败"
                    ),
                )
                if local_timestamp_after is not None:
                    logger.debug(
                        f"数据库 '{name}' 本地缓存写入时间: "
                        f"{local_timestamp_after.isoformat()}"
                    )
                if notify_update and cache_saved and self.on_updated is not None:
                    try:
                        event = DataUpdate(
                            source=name,
                            before=previous,
                            after=self._describe(name, content_fingerprint),
                            completed_at=now(),
                        )
                        old, new = (
                            event.before.official_version,
                            event.after.official_version,
                        )
                        if name == "seerapi" and (
                            old is None
                            or new is None
                            or not valid_official_version(old)
                            or not valid_official_version(new)
                        ):
                            logger.info(
                                "SeerAPI notice skipped: no valid official version pair"
                            )
                        elif name != "seerapi" or (
                            old is not None and new is not None and new > old
                        ):
                            self._reported_updates.add(name)
                            await self.on_updated(event)
                    except Exception:
                        logger.exception(
                            "Data update notification failed: source=%s", name
                        )
            except httpx.HTTPStatusError as error:
                logger.warning(
                    f"数据库 '{name}' 同步失败（HTTP {error.response.status_code}）："
                    f"host={request_host(error)}"
                )
                return self._fail(
                    name,
                    local_before,
                    remote,
                    f"HTTP {error.response.status_code}",
                )
            except httpx.TransportError as error:
                message = transport_summary(error)
                logger.warning(f"数据库 '{name}' 同步失败（网络连接错误）：{message}")
                return self._fail(name, local_before, remote, message)
            except httpx.HTTPError as error:
                message = transport_summary(error)
                logger.warning(
                    f"数据库 '{name}' 同步失败（HTTP 客户端错误）：{message}"
                )
                return self._fail(name, local_before, remote, message)
            except ValueError as error:
                message = f"{type(error).__name__}: {error}".rstrip(": ")
                logger.exception(f"数据库 '{name}' 同步失败（发布契约或导入错误）")
                return self._fail(name, local_before, remote, message)
            except (OSError, sqlite3.Error, SQLAlchemyError):
                logger.exception(f"数据库 '{name}' 同步失败（文件或导入错误）")
                return self._fail(name, local_before, remote, "文件或导入错误")
            else:
                return cache_saved
            finally:
                if tmp_path is not None:
                    await tmp_path.unlink(missing_ok=True)

    async def run_sync_database(self, name: str) -> bool:
        if self._sync_all_lock.locked():
            logger.info(f"数据库全量同步正在运行，跳过 '{name}' 本次定时同步")
            return False
        if self._lock(name).locked():
            logger.info(f"数据库 '{name}' 正在同步，跳过本次触发")
            return False
        return await self.sync_database(name)

    async def check_all_databases(self) -> tuple[bool, dict[str, SyncStatus]]:
        """Compare local files to remote fingerprints without downloading data."""

        if self.is_running():
            logger.info("database sync is running; skipping manual update check")
            return False, {}
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(15.0, read=30.0),
        ) as client:
            statuses = {
                name: await self._check_database_fingerprint(name, entry, client)
                for name, entry in self.registered_syncs.items()
            }
        return True, statuses

    async def run_sync_all_databases(
        self,
        *,
        github_token: str,
        trigger_remote_build: bool = False,
        force_remote_build: bool = False,
    ) -> tuple[bool, dict[str, bool]]:
        if self._sync_all_lock.locked():
            logger.info("数据库全量同步正在运行，跳过本次手动触发")
            return False, {}

        async with self._sync_all_lock:
            busy_names = [
                name for name in self.registered_syncs if self._lock(name).locked()
            ]
            if busy_names:
                logger.info(
                    f"数据库同步正在运行，跳过本次手动触发: {', '.join(busy_names)}"
                )
                return False, {}
            return True, await self._sync_all(
                github_token=github_token,
                trigger_remote_build=trigger_remote_build,
                force_remote_build=force_remote_build,
            )

    def load_cached_database(self, name: str) -> bool:
        entry = self.registered_syncs.get(name)
        if entry is None or not entry.local_path or not Path(entry.local_path).exists():
            return False
        if name == "seerapi" and not _trusted_cache(entry.local_path):
            logger.warning("SeerAPI local cache has no matching verified provenance")
            return False
        try:
            self.databases.load_from_file(name, entry.local_path)
            logger.info(f"已从本地缓存加载数据库 '{name}': {entry.local_path}")
        except (OSError, ValueError, sqlite3.Error, SQLAlchemyError):
            logger.exception(f"数据库 '{name}' 本地缓存加载失败: {entry.local_path}")
            return False
        return True

    def _prepare_remote_database(self, name: str) -> None:
        if name in self.prepared_databases:
            return
        if name != "seerapi":
            self.databases.register(name)
        self.prepared_databases.add(name)

    def _prepare_local_database(self, name: str, file_path: str) -> None:
        if name in self.prepared_databases:
            return
        if not Path(file_path).exists():
            logger.warning(f"本地文件 '{file_path}' 不存在，跳过注册 {name}")
            return
        self.databases.register(name)
        self.databases.load_from_file(name, file_path)
        self.prepared_databases.add(name)
        logger.info(f"已从本地文件 '{file_path}' 加载数据库 '{name}'（无自动同步）")

    def format_remote_build_failures(self, failed_names: list[str]) -> str:
        return sync_formatting.format_remote_build_failures(
            failed_names,
            self.remote_build_results,
        )

    def format_local_versions(self, names: tuple[str, ...]) -> str:
        versions: dict[str, VersionInfo | None] = {}
        for name in names:
            entry = self.registered_syncs.get(name)
            local_path = entry.local_path if entry is not None else None
            if local_path is None or not Path(local_path).exists():
                versions[name] = None
                continue
            versions[name] = VersionInfo(
                fingerprint=self.fingerprints.get(name),
                timestamp=_file_timestamp(local_path),
            )
        return sync_formatting.format_local_versions(versions)

    def format_sync_statuses(self, results: dict[str, bool]) -> str:
        return sync_formatting.format_sync_statuses(results, self.last_sync_statuses)

    def format_sync_check_statuses(self, statuses: Mapping[str, object]) -> str:
        return sync_formatting.format_sync_check_statuses(statuses)

    def format_startup_failure(
        self, fallbacks: dict[str, bool], *, error_id: str
    ) -> str:
        lines = ["启动数据同步失败："]
        for name, restored in fallbacks.items():
            status = self.last_sync_statuses.get(name)
            build = self.remote_build_results.get(name)
            build_failed = build is not None and not build.ok
            detail = status.message if status else ""
            reason = (
                "远程构建失败"
                if build_failed
                else sync_formatting.summarize_sync_failure(detail)
            )
            logger.warning(
                "Startup data sync failed: error_id=%s database=%s local_reused=%s "
                "status=%r remote_build=%r",
                error_id,
                name,
                restored,
                status,
                build if build_failed else None,
            )
            state = "继续使用本地库" if restored else "未能加载本地库"
            label = {"seerapi": "SeerAPI", "aliases": "别名库"}.get(name, name)
            lines.append(f"{label}：{reason}；{state}。")
        lines.append(f"错误编号：{error_id}")
        return "\n".join(lines)

    def format_sync_result_notice(
        self,
        results: dict[str, bool],
        *,
        title_prefix: str = "数据更新",
    ) -> str:
        if title_prefix == "启动数据同步":
            results = {
                name: ok
                for name, ok in results.items()
                if name not in self._reported_updates
            }
            if not results:
                return ""
        return sync_formatting.format_sync_result_notice(
            results,
            sync_statuses=self.last_sync_statuses,
            remote_build_results=self.remote_build_results,
            title_prefix=title_prefix,
        )

    def skipped_names(self, results: dict[str, bool]) -> list[str]:
        return [
            name
            for name, ok in results.items()
            if ok and self.last_sync_statuses.get(name, SyncStatus(ok=True)).skipped
        ]

    async def _check_database_fingerprint(
        self,
        name: str,
        entry: SyncEntry,
        client: httpx.AsyncClient,
    ) -> SyncStatus:
        local = VersionInfo(
            fingerprint=(
                _fingerprint_file(entry.local_path)
                if entry.local_path is not None
                else None
            ),
            timestamp=(
                _file_timestamp(entry.local_path)
                if entry.local_path is not None
                else None
            ),
        )
        if entry.get_fingerprint is None:
            return SyncStatus(
                ok=False,
                local_before=local,
                message="未配置远端指纹，无法进行只读更新检查",
            )
        try:
            fingerprint = _normalize_fingerprint(await entry.get_fingerprint(client))
        except Exception as error:  # noqa: BLE001 - check sources independently
            logger.warning("could not check remote database fingerprint: %s", name)
            return SyncStatus(
                ok=False,
                local_before=local,
                message=(
                    transport_summary(error)
                    if isinstance(error, httpx.HTTPError)
                    else type(error).__name__
                ),
            )
        if fingerprint is None:
            return SyncStatus(
                ok=False,
                local_before=local,
                message="远端指纹为空或格式无效",
            )
        remote = VersionInfo(fingerprint=fingerprint)
        return SyncStatus(
            ok=True,
            skipped=local.fingerprint == fingerprint,
            local_before=local,
            remote=remote,
            message=(
                "本地缓存与已发布数据一致"
                if local.fingerprint == fingerprint
                else "远端已发布新数据"
            ),
        )

    def _lock(self, name: str) -> asyncio.Lock:
        return self._sync_locks.setdefault(name, asyncio.Lock())

    def _describe(self, name: str, fingerprint: str | None) -> DataVersion:
        if self.describe_database is not None:
            try:
                description = self.describe_database(name)
                if description.version != "unknown":
                    return description
            except Exception:  # noqa: BLE001 - optional metadata cannot block syncing
                logger.warning(
                    "Data version description unavailable: source=%s",
                    name,
                    exc_info=True,
                )
        return DataVersion(fingerprint[:12] if fingerprint else "未安装")

    @staticmethod
    def _fingerprint_getter(url: str) -> GetFingerprintFn | None:
        if not url:
            return None

        async def get_fingerprint(client: httpx.AsyncClient) -> str:
            response = await retry_connection(
                lambda: client.get(url), url=url, stage="fingerprint"
            )
            response.raise_for_status()
            return response.text

        return get_fingerprint

    def _load_matching_local_cache(
        self,
        name: str,
        entry: SyncEntry,
        local: VersionInfo,
        remote: VersionInfo,
        fingerprint: str | None,
    ) -> bool:
        if (
            fingerprint is None
            or local.fingerprint is None
            or fingerprint != local.fingerprint
            or not entry.local_path
        ):
            return False
        logger.info(f"数据库 '{name}' 本地缓存已是最新 ({fingerprint[:12]})，跳过下载")
        self.databases.load_from_file(name, entry.local_path)
        if name == "seerapi":
            _mark_cache(entry.local_path, fingerprint)
        self.fingerprints[name] = fingerprint
        self.last_sync_statuses[name] = SyncStatus(
            ok=True,
            skipped=True,
            local_before=local,
            remote=remote,
            message="本地与远端一致，无需更新",
        )
        return True

    async def _save_local_cache(
        self,
        name: str,
        entry: SyncEntry,
        content: bytes,
        local: VersionInfo,
    ) -> tuple[bool, datetime | None]:
        if not entry.local_path:
            return True, local.timestamp
        try:
            await to_thread.run_sync(_write_bytes_atomic, entry.local_path, content)
            if name == "seerapi":
                await to_thread.run_sync(
                    _mark_cache, entry.local_path, _fingerprint_content(content)
                )
            return True, _file_timestamp(entry.local_path)
        except OSError:
            logger.exception(f"数据库 '{name}' 本地缓存写入失败: {entry.local_path}")
            return False, local.timestamp

    async def _sync_all(
        self,
        *,
        github_token: str,
        trigger_remote_build: bool,
        force_remote_build: bool,
    ) -> dict[str, bool]:
        results: dict[str, bool] = {}
        if trigger_remote_build:
            self.remote_build_results.clear()
        for name, entry in self.registered_syncs.items():
            if trigger_remote_build and not await self._run_remote_build(
                name,
                entry,
                github_token,
                force=force_remote_build,
            ):
                results[name] = False
                continue
            results[name] = await self.sync_database(name)
        return results

    async def _run_remote_build(
        self,
        name: str,
        entry: SyncEntry,
        github_token: str,
        *,
        force: bool,
    ) -> bool:
        token = github_token.strip()
        return await sync_remote_build.run_remote_build(
            name=name,
            config=entry.remote_build,
            token=token,
            results=self.remote_build_results,
            trigger_workflow=lambda step: trigger_and_wait_workflow(step, token=token),
            force=force,
        )

    def _fail(
        self,
        name: str,
        local: VersionInfo,
        remote: VersionInfo,
        message: str,
    ) -> bool:
        self.last_sync_statuses[name] = SyncStatus(
            ok=False,
            local_before=local,
            remote=remote,
            message=message,
        )
        return False
