# SPDX-License-Identifier: MIT
"""Reusable asynchronous image collage orchestration."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence

DEFAULT_MAX_IMAGES = 18
DEFAULT_MAX_SOURCE_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_OUTPUT_SIDE = 12_000
DEFAULT_MAX_OUTPUT_PIXELS = 40_000_000
DEFAULT_DOWNLOAD_CONCURRENCY = 4
MIN_COLLAGE_IMAGES = 2
_LOGGER = logging.getLogger(__name__)
_ImageSource = str | bytes
_DownloadedAsset = tuple[_ImageSource, bytes | None, bool | None]
_PreparedGroup = tuple[tuple[tuple[_ImageSource, bytes], ...], bool | None]


@dataclass(frozen=True, slots=True)
class PreparedImage:
    """One ordered image output, either composed bytes or an original URL."""

    url: str | None = None
    content: bytes | None = None
    content_type: str = "image/png"
    filename: str = "dynamic.png"
    degradation_reason: str | None = None

    def __post_init__(self) -> None:
        if (self.url is None) == (self.content is None):
            raise ValueError(  # noqa: TRY003
                "prepared images require exactly one source"
            )


class ImageCollageError(RuntimeError):
    """Raised when a complete collage cannot be produced safely."""

    retryable: bool = False

    @property
    def diagnostic_code(self) -> str:
        known = {
            "image download failed": "download_failed",
            "invalid image response content type": "invalid_content_type",
            "image response is empty": "empty_response",
            "image exceeds source byte limit": "source_too_large",
            "image dimensions are invalid": "invalid_dimensions",
            "animated image cannot be collaged": "unsupported_animation",
            "image decoding failed": "decode_failed",
            "image collage rendering failed": "compose_failed",
        }
        return known.get(str(self), "collage_error")

    @classmethod
    def invalid_count(cls, count: int, maximum: int) -> ImageCollageError:
        return cls(f"image count {count} is outside 2..{maximum}")

    @classmethod
    def download_failed(cls) -> ImageCollageError:
        return cls("image download failed")

    @classmethod
    def invalid_content_type(cls) -> ImageCollageError:
        return cls("invalid image response content type")

    @classmethod
    def empty_response(cls) -> ImageCollageError:
        return cls("image response is empty")

    @classmethod
    def source_too_large(cls) -> ImageCollageError:
        return cls("image exceeds source byte limit")

    @classmethod
    def invalid_dimensions(cls) -> ImageCollageError:
        return cls("image dimensions are invalid")

    @classmethod
    def animated(cls) -> ImageCollageError:
        return cls("animated image cannot be collaged")

    @classmethod
    def decode_failed(cls) -> ImageCollageError:
        return cls("image decoding failed")

    @classmethod
    def render_failed(cls) -> ImageCollageError:
        return cls("image collage rendering failed")


class ImageCollageRenderer(Protocol):
    def __call__(
        self,
        image_bytes: Sequence[bytes],
        *,
        max_side: int,
        max_pixels: int,
        horizontal: bool = False,
    ) -> bytes: ...


class AnimatedCollageRenderer(Protocol):
    def __call__(self, image_bytes: Sequence[bytes]) -> bytes: ...


class ImageInspector(Protocol):
    def __call__(self, image_bytes: bytes) -> bool: ...


@dataclass(frozen=True, slots=True)
class ImageCollageService:
    """Download an ordered image set and compose it without blocking the loop."""

    fetch_image: Callable[[str, int], Awaitable[bytes]]
    render: ImageCollageRenderer
    render_animation: AnimatedCollageRenderer | None = None
    inspect_animation: ImageInspector | None = None
    max_images: int = DEFAULT_MAX_IMAGES
    max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES
    max_output_side: int = DEFAULT_MAX_OUTPUT_SIDE
    max_output_pixels: int = DEFAULT_MAX_OUTPUT_PIXELS
    download_concurrency: int = DEFAULT_DOWNLOAD_CONCURRENCY

    async def compose_urls(self, urls: Sequence[str]) -> bytes:
        normalized = tuple(url.strip() for url in urls if url.strip())
        self._validate_count(len(normalized))
        semaphore = asyncio.Semaphore(self.download_concurrency)

        async def fetch(url: str) -> bytes:
            async with semaphore:
                return await self.fetch_image(url, self.max_source_bytes)

        images = await asyncio.gather(*(fetch(url) for url in normalized))
        return await self.compose_bytes(images)

    async def compose_bytes(
        self, images: Sequence[bytes], *, horizontal: bool = False
    ) -> bytes:
        self._validate_count(len(images))
        layout = {"horizontal": True} if horizontal else {}
        return await asyncio.to_thread(
            self.render,
            tuple(images),
            max_side=self.max_output_side,
            max_pixels=self.max_output_pixels,
            **layout,
        )

    async def prepare_urls(self, urls: Sequence[str]) -> tuple[PreparedImage, ...]:
        """Compose consecutive media groups while preserving failed originals."""

        normalized = tuple(dict.fromkeys(url.strip() for url in urls if url.strip()))
        if not normalized:
            return ()
        return await self._prepare_assets(await self._download_assets(normalized))

    async def prepare_bytes(
        self,
        images: Sequence[bytes],
        *,
        horizontal: bool = False,
        avoid_growth: bool = False,
    ) -> tuple[PreparedImage, ...]:
        """Prepare downloaded images with the same fallback as URL inputs."""
        assets: list[_DownloadedAsset] = []
        for content in images:
            try:
                if len(content) > self.max_source_bytes:
                    raise ImageCollageError.source_too_large()
                animated = await asyncio.to_thread(self._is_animated, content)
            except ImageCollageError:
                _LOGGER.warning("Image inspection unavailable; using original image")
                animated = None
            assets.append((content, content, animated))
        return await self._prepare_assets(
            assets, horizontal=horizontal, avoid_growth=avoid_growth
        )

    async def _prepare_assets(
        self,
        assets: Sequence[_DownloadedAsset],
        *,
        horizontal: bool = False,
        avoid_growth: bool = False,
    ) -> tuple[PreparedImage, ...]:
        outputs: list[PreparedImage] = []
        for group, animated in _partition_groups(assets):
            outputs.extend(
                await self._prepare_group(
                    group,
                    animated=animated,
                    horizontal=horizontal,
                    avoid_growth=avoid_growth,
                )
            )
        return tuple(outputs)

    async def iter_prepared_urls(
        self, urls: Sequence[str]
    ) -> AsyncGenerator[PreparedImage, None]:
        """Yield independently composed media groups as soon as each is ready."""

        normalized = tuple(dict.fromkeys(url.strip() for url in urls if url.strip()))
        if not normalized:
            return
        assets = await self._download_assets(normalized)
        tasks = [
            asyncio.ensure_future(self._prepare_group(items, animated=animated))
            for items, animated in _partition_groups(assets)
        ]
        try:
            for completed in asyncio.as_completed(tasks):
                for image in await completed:
                    yield image
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def _download_assets(
        self,
        urls: Sequence[str],
    ) -> tuple[_DownloadedAsset, ...]:
        semaphore = asyncio.Semaphore(self.download_concurrency)

        async def fetch(url: str) -> bytes | None:
            try:
                async with semaphore:
                    return await self.fetch_image(url, self.max_source_bytes)
            except ImageCollageError:
                return None

        downloaded = await asyncio.gather(*(fetch(url) for url in urls))
        seen_content: set[str] = set()
        assets: list[_DownloadedAsset] = []
        for url, content in zip(urls, downloaded, strict=True):
            if content is None:
                assets.append((url, None, None))
                continue
            digest = hashlib.sha256(content).hexdigest()
            if digest in seen_content:
                continue
            seen_content.add(digest)
            try:
                animated = await asyncio.to_thread(self._is_animated, content)
            except ImageCollageError:
                assets.append((url, None, None))
                continue
            assets.append((url, content, animated))
        return tuple(assets)

    async def _prepare_group(
        self,
        group: Sequence[tuple[_ImageSource, bytes]],
        *,
        animated: bool | None,
        horizontal: bool = False,
        avoid_growth: bool = False,
    ) -> tuple[PreparedImage, ...]:
        if animated is None or len(group) == 1:
            return (_original_image(group[0][0]),)
        if len(group) > self.max_images:
            return tuple(
                replace(_original_image(source), degradation_reason="image_count_limit")
                for source, _content in group
            )
        started = time.monotonic()
        try:
            content = (
                await self._compose_animation([item[1] for item in group])
                if animated
                else await self.compose_bytes(
                    [item[1] for item in group], horizontal=horizontal
                )
            )
        except ImageCollageError as error:
            _LOGGER.warning(
                "Image collage fallback: phase=compose reason=%s "
                "images=%d bytes=%d elapsed=%.3f",
                error.diagnostic_code,
                len(group),
                sum(len(part) for _, part in group),
                time.monotonic() - started,
            )
            return tuple(
                replace(
                    _original_image(source), degradation_reason=error.diagnostic_code
                )
                for source, _content in group
            )
        if avoid_growth:
            original_bytes = sum(len(part) for _, part in group)
            use_originals = len(content) > original_bytes
            _LOGGER.info(
                "Image collage size: originals_mib=%.2f collage_mib=%.2f selection=%s",
                original_bytes / (1024**2),
                len(content) / (1024**2),
                "originals" if use_originals else "collage",
            )
            if use_originals:
                return tuple(_original_image(source) for source, _ in group)
        return (
            PreparedImage(
                content=content,
                content_type="image/gif" if animated else "image/png",
                filename="dynamic.gif" if animated else "dynamic.png",
            ),
        )

    def _is_animated(self, content: bytes) -> bool:
        if self.inspect_animation is None:
            return False
        return self.inspect_animation(content)

    async def _compose_animation(self, images: Sequence[bytes]) -> bytes:
        if self.render_animation is None:
            raise ImageCollageError.animated()
        return await asyncio.to_thread(self.render_animation, tuple(images))

    def _validate_count(self, count: int) -> None:
        if not MIN_COLLAGE_IMAGES <= count <= self.max_images:
            raise ImageCollageError.invalid_count(count, self.max_images)


def _original_image(source: _ImageSource) -> PreparedImage:
    if isinstance(source, str):
        return PreparedImage(url=source)
    content_type = "image/png"
    filename = "dynamic.png"
    if source.startswith((b"GIF87a", b"GIF89a")):
        content_type, filename = "image/gif", "dynamic.gif"
    elif source.startswith(b"\xff\xd8\xff"):
        content_type, filename = "image/jpeg", "dynamic.jpg"
    elif source.startswith(b"RIFF") and source[8:12] == b"WEBP":
        content_type, filename = "image/webp", "dynamic.webp"
    return PreparedImage(content=source, content_type=content_type, filename=filename)


def _partition_groups(assets: Sequence[_DownloadedAsset]) -> tuple[_PreparedGroup, ...]:
    groups: list[_PreparedGroup] = []
    group: list[tuple[_ImageSource, bytes]] = []
    group_animated: bool | None = None

    def flush() -> None:
        nonlocal group, group_animated
        if group:
            groups.append((tuple(group), group_animated))
        group = []
        group_animated = None

    for url, content, animated in assets:
        if content is None or animated is None:
            flush()
            groups.append((((url, b""),), None))
            continue
        if group_animated is not None and animated != group_animated:
            flush()
        group_animated = animated
        group.append((url, content))
    flush()
    return tuple(groups)
