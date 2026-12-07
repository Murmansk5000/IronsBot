# SPDX-License-Identifier: MIT
"""Compose operations services without coupling them to a chat platform."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from ironsbot.services.seer.external_references import SeerInfoReferences
from ironsbot.app.seerapi_rollout import (
    MISSING_DATABASE,
    MISSING_SOURCE,
    RELEASE_URL,
    paired_release_required,
    seerapi_source_for_release,
)
from ironsbot.integrations.db_sync.runner import DatabaseSync
from ironsbot.integrations.docker.client import DockerClient
from ironsbot.integrations.headless_seer.client import ClientManager
from ironsbot.integrations.http.server_notice import HttpServerNoticeSource
from ironsbot.integrations.process import terminate_bot_process
from ironsbot.integrations.seer_data.database import SeerDatabase
from ironsbot.integrations.storage.maintenance_reopening import (
    SqliteGameRecoveryStore,
)
from ironsbot.services.operations.data_sync import DataSyncService
from ironsbot.services.operations.data_update import DataUpdate, DataVersion
from ironsbot.services.operations.docker_preflight import DockerStartupPreflightStore
from ironsbot.services.operations.docker_update import DockerUpdateService
from ironsbot.services.operations.headless import HeadlessService
from ironsbot.services.operations.headless_activity import HeadlessOperationTracker
from ironsbot.services.operations.headless_session import HeadlessSessionFactory
from ironsbot.services.operations.scheduled_restart import (
    ScheduledRestartService,
    update_image_and_restart,
)
from ironsbot.services.operations.server_status import ServerStatusService
from ironsbot.services.operations.startup import StartupNoticeService

if TYPE_CHECKING:
    from ironsbot.app.lifecycle import TaskOwner
    from ironsbot.config.models.settings import Settings
    from ironsbot.integrations.db_registry import DatabaseManager
    from ironsbot.integrations.http.clients import HttpClients
    from ironsbot.integrations.scheduler.facade import SchedulerFacade
    from ironsbot.runtime.cache_paths import CachePaths
    from ironsbot.services.messaging.admin_notice import AdminNoticeService


@dataclass(frozen=True, slots=True)
class OperationsComponents:
    """Operations services assembled from their infrastructure dependencies."""

    data_sync: DataSyncService
    seer_database: SeerDatabase
    headless: HeadlessService
    headless_sessions: HeadlessSessionFactory
    server_status: ServerStatusService
    docker_update: DockerUpdateService
    scheduled_restart: ScheduledRestartService
    startup_notice: StartupNoticeService


async def start_data_sync_resource(
    service: DataSyncService,
    startup_notice: StartupNoticeService,
    scheduler: SchedulerFacade,
    seer_database: SeerDatabase,
) -> None:
    message = await service.startup(scheduler)
    if paired_release_required() and seer_database.render_asset_snapshot() is None:
        raise RuntimeError(MISSING_DATABASE)
    startup_notice.add("startup_data_sync", "startup data sync notice", message)


def build_operations_components(  # noqa: PLR0913 - application composition boundary
    settings: Settings,
    databases: DatabaseManager,
    cache_paths: CachePaths,
    task_owner: TaskOwner,
    admin_notices: AdminNoticeService,
    http_clients: HttpClients,
) -> OperationsComponents:
    """Build data-sync, headless, and process-management services."""
    database_sync = DatabaseSync(databases, cache_paths=cache_paths)
    sources = settings.operations.data_sync.sources
    if paired_release_required() and "seerapi" not in sources:
        raise RuntimeError(MISSING_SOURCE)
    for name, source in sources.items():
        selected = seerapi_source_for_release(source) if name == "seerapi" else source
        database_sync.register(
            name,
            selected,
            require_fingerprint=name == "seerapi" and selected.url == RELEASE_URL,
        )

    seer_database = SeerDatabase(
        databases,
        merge_connected_mintmarks=settings.seer.mintmark.merge_connected,
    )
    startup_notice = StartupNoticeService(admin_notices)

    async def updated(event: DataUpdate) -> None:
        await startup_notice.publish(
            f"{event.source}_data_updated",
            f"{event.source} data updated",
            event.message(),
            superusers_only=True,
        )

    database_sync.describe_database = lambda name: (
        seer_database.update_description()
        if name == "seerapi"
        else DataVersion("unknown")
    )
    database_sync.on_updated = updated
    headless_operations = HeadlessOperationTracker()
    request_interval_seconds = (
        settings.seer.player.request_protection.base_request_interval_seconds
        if settings.seer.player.request_protection.enabled
        else 0.0
    )
    headless = HeadlessService(
        [
            ClientManager(task_owner.create, operations=headless_operations)
            for _ in settings.headless_accounts
        ],
        settings.operations.headless,
        settings.operations.headless_notice,
        admin_notices,
        accounts=settings.headless_accounts,
        request_interval_seconds=request_interval_seconds,
        spawn=task_owner.create,
        game_recovery=SqliteGameRecoveryStore(
            settings.paths.runtime_state, spawn=task_owner.create
        ),
    )
    headless_sessions = HeadlessSessionFactory(
        lambda: ClientManager(task_owner.create),
        settings.operations.headless,
        request_interval_seconds=request_interval_seconds,
    )
    docker_update = DockerUpdateService(
        settings.operations.docker_update,
        DockerClient(),
        partial(
            terminate_bot_process,
            signal_parent=True,
            reason="admin requested bot restart",
        ),
        handoff_store=DockerStartupPreflightStore(),
    )
    scheduled_process_restart = partial(
        terminate_bot_process,
        signal_parent=settings.operations.restart.signal_parent,
        reason="scheduled bot restart",
    )
    return OperationsComponents(
        data_sync=DataSyncService(settings.operations.data_sync, database_sync),
        seer_database=seer_database,
        headless=headless,
        headless_sessions=headless_sessions,
        server_status=ServerStatusService(
            headless,
            HttpServerNoticeSource(http_clients.origin),
            dedicated_sessions=headless_sessions,
            external_references=SeerInfoReferences(settings.seer.external_references),
        ),
        docker_update=docker_update,
        scheduled_restart=ScheduledRestartService(
            restart_times=(
                tuple(settings.operations.restart.parsed_restart_times)
                if settings.operations.restart.enabled
                else ()
            ),
            grace_seconds=settings.operations.restart.grace_seconds,
            restart_process=partial(
                update_image_and_restart,
                docker_update,
                scheduled_process_restart,
            ),
        ),
        startup_notice=startup_notice,
    )
