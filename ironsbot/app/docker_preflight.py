# SPDX-License-Identifier: MIT
from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from ironsbot.app.private_extensions import PrivateExtensionInstaller
from ironsbot.config.loader import (
    ConfigFileNotFoundError,
    TOMLDecodeError,
    load_settings,
)
from ironsbot.integrations.docker.client import DockerClient
from ironsbot.integrations.docker.deployment import STATE_FILE, boot_is_supervised
from ironsbot.services.operations.docker_preflight import (
    DockerStartupPreflightAction,
)

if TYPE_CHECKING:
    from ironsbot.config.models.operations import (
        DockerUpdateConfig,
        PrivateExtensionsConfig,
    )
    from ironsbot.config.models.settings import Settings
    from ironsbot.services.operations.docker_update import DockerUpdateService

MISSING_CONFIG_EXIT_CODE = 2
PRIVATE_EXTENSION_PREFLIGHT_TIMEOUT_SECONDS = 20.0
logger = logging.getLogger(__name__)


async def run_background_image_update(service: DockerUpdateService) -> None:
    if boot_is_supervised(
        Path("data") / STATE_FILE, instance_id=os.environ.get("HOSTNAME", "")
    ):
        return
    logger.info("Starting background Docker image check after application startup")
    result = await service.run_startup_update()
    if result is not None:
        logger.info(
            "Background Docker image check finished: ok=%s up_to_date=%s handed_off=%s",
            result.ok,
            result.up_to_date,
            bool(result.updater_container_id),
        )


async def run_private_extensions_preflight(
    config: PrivateExtensionsConfig,
    docker_update: DockerUpdateConfig,
) -> None:
    if not config.enabled:
        return
    await PrivateExtensionInstaller(
        config,
        docker_update,
        DockerClient(),
    ).install()


async def run_startup_preflight(settings: Settings) -> DockerStartupPreflightAction:
    try:
        async with asyncio.timeout(PRIVATE_EXTENSION_PREFLIGHT_TIMEOUT_SECONDS):
            await run_private_extensions_preflight(
                settings.operations.private_extensions,
                settings.operations.docker_update,
            )
    except TimeoutError:
        logger.warning("Private extension refresh timed out; using installed package")
    return DockerStartupPreflightAction.CONTINUE


def main() -> int:
    try:
        settings = load_settings()
    except ConfigFileNotFoundError as error:
        sys.stderr.write(f"{error}\n")
        return MISSING_CONFIG_EXIT_CODE
    except (TOMLDecodeError, ValidationError, TypeError, ValueError) as error:
        sys.stderr.write(f"IronsBot 配置文件格式或字段错误：{error}\n")
        return MISSING_CONFIG_EXIT_CODE
    action = asyncio.run(run_startup_preflight(settings))
    return int(action)


if __name__ == "__main__":  # pragma: no cover - exercised by the Docker entrypoint
    raise SystemExit(main())
