# SPDX-License-Identifier: MIT
"""Application use cases composed from Docker daemon and registry protocols."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING
from urllib.parse import quote

import httpx
from anyio import Path as AsyncPath

from ironsbot.services.operations.docker_models import (
    DockerImageArchive,
    DockerImageArchiveRequest,
    DockerImageCheckResult,
    DockerImageInfo,
    DockerUpdateRequest,
    DockerUpdateResult,
)

from .daemon import (
    HTTP_NOT_FOUND,
    create_archive_container,
    inspect_container_image_id,
    inspect_image_info,
    inspect_image_info_if_present,
    inspect_remote_image_digest,
    pull_docker_image,
    read_container_archive,
    remove_container_quietly,
    remove_image_if_unused,
    remove_stale_repository_images,
    remove_stopped_watchtower_containers,
)
from .deployment_launch import launch_supervisor
from .http import raise_for_docker_status
from .metadata import (
    github_repo_from_image_labels,
    resolve_github_main_revision,
    resolve_image_commit_summary,
)
from .registry import inspect_remote_image_info

RESTART_CONTAINER_STOP_TIMEOUT_SECONDS = 3
logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from pathlib import Path


class DockerClient:
    """Run IronsBot's Docker maintenance use cases over the local daemon."""

    async def socket_exists(self, socket_path: str) -> bool:
        return await AsyncPath(socket_path).exists()

    async def restart_container(
        self,
        *,
        container_name: str,
        socket_path: str,
        timeout_seconds: float,
    ) -> None:
        if not await self.socket_exists(socket_path):
            message = f"Docker socket not found: {socket_path}"
            raise RuntimeError(message)

        logger.warning("admin requested docker container restart: %s", container_name)
        transport = httpx.AsyncHTTPTransport(uds=socket_path)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://docker",
            timeout=httpx.Timeout(timeout_seconds),
        ) as client:
            response = await client.post(
                f"/containers/{quote(container_name, safe='')}/restart",
                params={"t": RESTART_CONTAINER_STOP_TIMEOUT_SECONDS},
            )
            raise_for_docker_status(response)

    async def container_uses_image(
        self,
        *,
        container_name: str,
        expected_image_id: str,
        socket_path: str,
        timeout_seconds: float,
    ) -> bool:
        if not await self.socket_exists(socket_path):
            return False
        transport = httpx.AsyncHTTPTransport(uds=socket_path)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://docker",
            timeout=httpx.Timeout(timeout_seconds),
        ) as client:
            current_image_id = await inspect_container_image_id(client, container_name)
        return current_image_id == expected_image_id

    async def remove_container(
        self,
        *,
        container_id: str,
        socket_path: str,
        timeout_seconds: float,
    ) -> None:
        if not await self.socket_exists(socket_path):
            message = f"Docker socket not found: {socket_path}"
            raise RuntimeError(message)
        transport = httpx.AsyncHTTPTransport(uds=socket_path)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://docker",
            timeout=httpx.Timeout(timeout_seconds),
        ) as client:
            response = await client.delete(
                f"/containers/{quote(container_id, safe='')}",
                params={"force": "true"},
            )
            if response.status_code == HTTP_NOT_FOUND:
                return
            raise_for_docker_status(response)

    async def remove_image_if_unused(
        self,
        *,
        image_id: str,
        socket_path: str,
        timeout_seconds: float,
    ) -> bool:
        if not await self.socket_exists(socket_path):
            message = f"Docker socket not found: {socket_path}"
            raise RuntimeError(message)
        transport = httpx.AsyncHTTPTransport(uds=socket_path)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://docker",
            timeout=httpx.Timeout(timeout_seconds),
        ) as client:
            return await remove_image_if_unused(client, image_id)

    async def remove_stale_images(
        self,
        *,
        repository_image: str,
        current_image_id: str,
        socket_path: str,
        timeout_seconds: float,
    ) -> tuple[int, int]:
        if not await self.socket_exists(socket_path):
            message = f"Docker socket not found: {socket_path}"
            raise RuntimeError(message)
        transport = httpx.AsyncHTTPTransport(uds=socket_path)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://docker",
            timeout=httpx.Timeout(timeout_seconds),
        ) as client:
            current_image = await inspect_image_info(client, current_image_id)
            return await remove_stale_repository_images(
                client,
                repository_image=repository_image,
                current_image=current_image,
            )

    async def start_update(self, request: DockerUpdateRequest) -> DockerUpdateResult:
        logger.warning(
            "admin requested docker self update: container=%s, watchtower=%s",
            request.container_name,
            request.watchtower.image,
        )
        if not await self.socket_exists(request.socket_path):
            logger.warning(
                "docker self update failed: socket not found: %s",
                request.socket_path,
            )
            return DockerUpdateResult(
                ok=False,
                missing_socket=True,
                message=f"Docker socket not found: {request.socket_path}",
            )

        transport = httpx.AsyncHTTPTransport(uds=request.socket_path)
        try:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://docker",
                timeout=httpx.Timeout(request.timeout_seconds),
            ) as client:
                async with asyncio.timeout(request.preparation_timeout_seconds):
                    current_image_id = await inspect_container_image_id(
                        client, request.container_name
                    )
                    current_image = await inspect_image_info(client, current_image_id)
                    target_image = await pull_docker_image(
                        client,
                        request.image,
                        registry_credentials=request.registry_credentials,
                    )
                    current_commit = await resolve_image_commit_summary(current_image)
                    target_commit = await resolve_image_commit_summary(target_image)
                try:
                    removed_updaters = (
                        await remove_stopped_watchtower_containers(client)
                        if request.preparation_timeout_seconds is None
                        else 0
                    )
                except Exception:  # noqa: BLE001 - cleanup must not block updates
                    logger.warning(
                        "could not clean stopped Watchtower updater containers",
                        exc_info=True,
                    )
                else:
                    if removed_updaters:
                        logger.info(
                            "stopped Watchtower updater cleanup completed: removed=%s",
                            removed_updaters,
                        )
                if current_image.image_id == target_image.image_id:
                    return DockerUpdateResult(
                        ok=True,
                        up_to_date=True,
                        current_image_id=current_image.image_id,
                        current_image_created=current_image.created,
                        current_image_commit=current_commit,
                        target_image_id=target_image.image_id,
                        target_image_created=target_image.created,
                        target_image_commit=target_commit,
                    )

                updater_id = await launch_supervisor(
                    client,
                    container_name=request.container_name,
                    image=target_image.image_id,
                    repository_image=request.image,
                    socket_path=request.socket_path,
                )
                logger.warning(
                    "Supervised deployment started: container=%s updater=%s target=%s",
                    request.container_name,
                    updater_id,
                    target_image.image_id,
                )
        except TimeoutError:
            logger.warning("Docker update preparation exceeded its total deadline")
            return DockerUpdateResult(
                ok=False, message="Docker update preparation timed out"
            )
        except Exception as error:
            logger.exception("docker self update failed")
            return DockerUpdateResult(ok=False, message=str(error))

        return DockerUpdateResult(
            ok=True,
            updater_container_id=updater_id,
            current_image_id=current_image.image_id,
            current_image_created=current_image.created,
            current_image_commit=current_commit,
            target_image_id=target_image.image_id,
            target_image_created=target_image.created,
            target_image_commit=target_commit,
        )

    @staticmethod
    async def _cleanup_stale_images(
        client: httpx.AsyncClient,
        *,
        repository_image: str,
        current_image: DockerImageInfo,
    ) -> None:
        if not current_image.labels.get("org.opencontainers.image.source", "").strip():
            return
        try:
            removed, retained = await remove_stale_repository_images(
                client,
                repository_image=repository_image,
                current_image=current_image,
            )
        except Exception:  # noqa: BLE001 - cleanup must not block startup
            logger.warning(
                "could not clean stale IronsBot images",
                exc_info=True,
            )
            return
        if removed or retained:
            logger.info(
                "stale IronsBot image cleanup completed: removed=%s retained=%s",
                removed,
                retained,
            )

    async def check_update(
        self,
        request: DockerUpdateRequest,
    ) -> DockerImageCheckResult:
        """Compare the running image to the registry without pulling it."""

        logger.warning(
            "admin requested docker image check: container=%s, image=%s",
            request.container_name,
            request.image,
        )
        if not await self.socket_exists(request.socket_path):
            return DockerImageCheckResult(
                ok=False,
                missing_socket=True,
                message=f"Docker socket not found: {request.socket_path}",
            )

        transport = httpx.AsyncHTTPTransport(uds=request.socket_path)
        try:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://docker",
                timeout=httpx.Timeout(request.timeout_seconds),
            ) as client:
                current_image_id = await inspect_container_image_id(
                    client,
                    request.container_name,
                )
                current_image = await inspect_image_info(client, current_image_id)
                remote_digest = await inspect_remote_image_digest(
                    client,
                    request.image,
                    registry_credentials=request.registry_credentials,
                )
                current_commit = await resolve_image_commit_summary(
                    current_image,
                )
            try:
                remote_image = await inspect_remote_image_info(
                    request.image,
                    registry_credentials=request.registry_credentials,
                )
                remote_commit = await resolve_image_commit_summary(
                    remote_image,
                )
            except Exception as error:  # noqa: BLE001 - digest remains useful
                logger.warning(
                    "docker image metadata inspection failed: image=%s error=%s",
                    request.image,
                    error,
                )
                remote_image = DockerImageInfo(image_id="")
                remote_commit = ""
            remote_repo = github_repo_from_image_labels(remote_image.labels)
            current_repo = github_repo_from_image_labels(current_image.labels)
            source_repo = remote_repo or current_repo
            github_main_revision = ""
            github_main_error = ""
            if source_repo is None:
                github_main_error = "镜像缺少可识别的 GitHub 源码仓库标签。"
            else:
                try:
                    github_main_revision = await resolve_github_main_revision(
                        source_repo
                    )
                except Exception as error:  # noqa: BLE001 - optional check
                    logger.warning(
                        "GitHub main revision check failed: repo=%s/%s type=%s",
                        source_repo[0],
                        source_repo[1],
                        type(error).__name__,
                    )
                    github_main_error = f"{type(error).__name__}"
        except Exception as error:
            logger.exception("docker image check failed")
            return DockerImageCheckResult(ok=False, message=str(error))

        return DockerImageCheckResult(
            ok=True,
            up_to_date=remote_digest
            in {
                value.rsplit("@", maxsplit=1)[-1]
                for value in current_image.repo_digests
                if "@" in value
            },
            current_image_id=current_image.image_id,
            current_image_created=current_image.created,
            current_image_commit=current_commit,
            current_image_revision=(
                current_image.labels.get(
                    "org.opencontainers.image.revision", ""
                ).strip()
                if current_repo == source_repo
                else ""
            ),
            remote_digest=remote_digest,
            remote_image_id=remote_image.image_id,
            remote_image_created=remote_image.created,
            remote_image_commit=remote_commit,
            remote_image_revision=(
                remote_image.labels.get("org.opencontainers.image.revision", "").strip()
                if remote_repo == source_repo
                else ""
            ),
            github_main_revision=github_main_revision,
            github_main_error=github_main_error,
        )

    async def fetch_image_archive(
        self,
        request: DockerImageArchiveRequest,
    ) -> DockerImageArchive:
        """Pull an image and read one directory without running its command."""

        if not await self.socket_exists(request.socket_path):
            message = f"Docker socket not found: {request.socket_path}"
            raise RuntimeError(message)

        transport = httpx.AsyncHTTPTransport(uds=request.socket_path)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://docker",
            timeout=httpx.Timeout(request.timeout_seconds),
        ) as client:
            previous_image = await inspect_image_info_if_present(client, request.image)
            image = await pull_docker_image(
                client,
                request.image,
                registry_credentials=request.registry_credentials,
            )
            container_id = await create_archive_container(client, image.image_id)
            try:
                content = await read_container_archive(
                    client,
                    container_id,
                    request.archive_path,
                )
            finally:
                await remove_container_quietly(client, container_id)
            if previous_image is not None and previous_image.image_id != image.image_id:
                try:
                    removed = await remove_image_if_unused(
                        client,
                        previous_image.image_id,
                    )
                    if not removed:
                        logger.info(
                            "previous private extension image is still referenced; "
                            "retaining it: image_id=%s",
                            previous_image.image_id[:19],
                        )
                except Exception:  # noqa: BLE001 - archive remains valid
                    logger.warning(
                        "could not remove previous private extension image: "
                        "image_id=%s",
                        previous_image.image_id[:19],
                        exc_info=True,
                    )
        return DockerImageArchive(image=image, content=content)

    async def save_image_archive(
        self,
        request: DockerImageArchiveRequest,
        destination: Path,
        *,
        max_bytes: int,
    ) -> None:
        """Stream a directory from an already resolved image, without running it."""
        if not request.image.startswith("sha256:"):
            message = "Tool archives require an immutable Docker image ID"
            raise ValueError(message)
        transport = httpx.AsyncHTTPTransport(uds=request.socket_path)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://docker",
            timeout=httpx.Timeout(request.timeout_seconds),
        ) as client:
            image = await inspect_image_info(client, request.image)
            if image.image_id != request.image:
                message = "Tool archive image identity changed"
                raise RuntimeError(message)
            container_id = await create_archive_container(client, image.image_id)
            try:
                async with client.stream(
                    "GET",
                    f"/containers/{quote(container_id, safe='')}/archive",
                    params={"path": request.archive_path},
                ) as response:
                    response.raise_for_status()
                    total = 0
                    async with await AsyncPath(destination).open("xb") as output:
                        async for chunk in response.aiter_bytes(64 * 1024):
                            total += len(chunk)
                            if total > max_bytes:
                                message = "Tool archive exceeds the download budget"
                                raise ValueError(message)  # noqa: TRY301 - unlink partial file
                            await output.write(chunk)
            except BaseException:
                await AsyncPath(destination).unlink(missing_ok=True)
                raise
            finally:
                await remove_container_quietly(client, container_id)
