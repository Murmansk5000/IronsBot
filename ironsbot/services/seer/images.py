# SPDX-License-Identifier: MIT
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import cache
from io import BytesIO
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, Protocol

from PIL import Image, ImageDraw

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)
IMAGE_UNAVAILABLE_MESSAGE = "图片素材获取失败，暂时无法显示。"

ImageKind = Literal[
    "abnormal",
    "autocard_card",
    "autocard_role",
    "autocard_chip",
    "battle_effect",
    "common",
    "element_type",
    "equip",
    "item",
    "mintmark",
    "mount",
    "pet_body",
    "pet_head",
    "sign_buff",
    "soulmark_icon",
    "suit",
    "title",
]
AssetRepositoryKind = ImageKind | Literal["default"]

_PLACEHOLDER_SIZES: dict[ImageKind, int] = {
    "abnormal": 96,
    "autocard_card": 160,
    "autocard_role": 160,
    "autocard_chip": 160,
    "battle_effect": 96,
    "common": 96,
    "element_type": 64,
    "equip": 160,
    "item": 96,
    "mintmark": 96,
    "mount": 160,
    "pet_body": 300,
    "pet_head": 160,
    "sign_buff": 96,
    "soulmark_icon": 96,
    "suit": 160,
    "title": 160,
}

_ASSET_REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ASSET_REVISION_PATTERN = re.compile(r"^[0-9a-f]{40}$")
_FALLBACK_URL_PATTERN = re.compile(
    r"(?:https://cnb\.cool/SeerAPI/seer-unity-assets/-/git/raw/"
    r"[0-9a-f]{40}/newseer/assets/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.png"
    r"|https://seerh5\.61\.com/resource/assets/fightResource/pet/[0-9]+\.png)"
)


@dataclass(frozen=True, slots=True)
class PublishedAssetRepository:
    repository: str
    revision: str


@dataclass(frozen=True, slots=True)
class PublishedRenderAssetSnapshot:
    """Immutable asset trees declared by one loaded SeerAPI release."""

    repositories: Mapping[str, PublishedAssetRepository]
    manifest_revision: str
    scopes: frozenset[str]
    fallback_urls: Mapping[str, Mapping[str, tuple[str, ...]]] = field(
        default_factory=dict
    )

    @property
    def cache_identity(self) -> str:
        repositories = ",".join(
            f"{kind}={source.repository}@{source.revision}"
            for kind, source in sorted(self.repositories.items())
        )
        if not self.fallback_urls:
            return f"{repositories}:{self.manifest_revision}"
        fallbacks = json.dumps(
            {kind: dict(entries) for kind, entries in self.fallback_urls.items()},
            sort_keys=True,
            separators=(",", ":"),
        )
        fingerprint = hashlib.sha256(fallbacks.encode()).hexdigest()
        return f"{repositories}:{self.manifest_revision}:{fingerprint}"

    def repository_for(
        self, kind: AssetRepositoryKind
    ) -> PublishedAssetRepository | None:
        return self.repositories.get(kind, self.repositories.get("default"))


def parse_published_render_asset_snapshot(  # noqa: C901, PLR0911, PLR0912 - strict boundary parser
    metadata: Mapping[str, str],
    *,
    contract_version: str,
) -> PublishedRenderAssetSnapshot | None:
    """Validate the narrow release metadata contract used by image adapters."""

    if metadata.get("render_asset_manifest_contract_version") != contract_version:
        return None
    manifest_revision = metadata.get("render_asset_manifest_revision", "")
    try:
        raw_repositories = json.loads(
            metadata.get("render_asset_manifest_repositories", "")
        )
    except json.JSONDecodeError:
        return None
    if not isinstance(raw_repositories, dict) or not manifest_revision:
        return None
    repositories: dict[str, PublishedAssetRepository] = {}
    for kind, raw_source in raw_repositories.items():
        if not isinstance(kind, str) or not isinstance(raw_source, dict):
            return None
        repository = raw_source.get("repository")
        revision = raw_source.get("revision")
        if (
            not isinstance(repository, str)
            or not isinstance(revision, str)
            or not _ASSET_REPOSITORY_PATTERN.fullmatch(repository)
            or not _ASSET_REVISION_PATTERN.fullmatch(revision)
        ):
            return None
        repositories[kind] = PublishedAssetRepository(repository, revision)
    if "default" not in repositories:
        return None
    try:
        raw_fallbacks = json.loads(metadata.get("render_asset_fallback_urls", "{}"))
    except json.JSONDecodeError:
        return None
    if not isinstance(raw_fallbacks, dict):
        return None
    fallbacks: dict[str, Mapping[str, tuple[str, ...]]] = {}
    for kind, entries in raw_fallbacks.items():
        if kind not in _PLACEHOLDER_SIZES or not isinstance(entries, dict):
            return None
        parsed: dict[str, tuple[str, ...]] = {}
        for key, urls in entries.items():
            if (
                not isinstance(key, str)
                or not key
                or not isinstance(urls, list)
                or not urls
                or any(
                    not isinstance(url, str) or not _FALLBACK_URL_PATTERN.fullmatch(url)
                    for url in urls
                )
            ):
                return None
            parsed[key] = tuple(urls)
        fallbacks[kind] = MappingProxyType(parsed)
    return PublishedRenderAssetSnapshot(
        fallback_urls=MappingProxyType(fallbacks),
        repositories=repositories,
        manifest_revision=manifest_revision,
        scopes=frozenset(),
    )


class ImageSourceError(RuntimeError):
    pass


class RetryableImageSourceError(ImageSourceError):
    """An upstream request may succeed later without changing the asset."""


class ImageSourceStatusError(ImageSourceError):
    """An image request that failed with a concrete HTTP status."""

    def __init__(self, status_code: int, reason: str) -> None:
        super().__init__(f"{status_code} {reason}")
        self.status_code = status_code


def is_retryable_image_error(error: ImageSourceError) -> bool:
    return isinstance(error, RetryableImageSourceError) or (
        isinstance(error, ImageSourceStatusError)
        and error.status_code in {408, 429, 500, 502, 503, 504}
    )


class MissingImageRepositoryError(ImageSourceError):
    def __init__(self, kind: ImageKind) -> None:
        super().__init__(f"当前数据版本未声明 {kind} 素材仓库")


class SeerImageSource(Protocol):
    async def fetch(
        self,
        kind: ImageKind,
        key: str,
        *,
        fallback: bool = True,
    ) -> bytes: ...


@dataclass(frozen=True, slots=True)
class PreparedImageRequest:
    """One immutable source identity paired with its exact download operation."""

    identity: str
    fetch: Callable[[], Awaitable[bytes]]
    # Presentation-only fallback; its bytes must never enter the asset cache.
    fallback: Callable[[], bytes] | None = None
    flight_policy: str = ""


class SeerImageRequestSource(Protocol):
    def prepare(
        self,
        kind: ImageKind,
        key: str,
        *,
        fallback: bool,
    ) -> PreparedImageRequest: ...


@dataclass(frozen=True, slots=True)
class ImageFetchResult:
    data: bytes | None = None
    error: str = ""
    status_code: int | None = None


ImageFailureReporter = Callable[[str, str, ImageSourceError], Awaitable[None]]


async def fetch_optional_image(
    images: SeerImageSource,
    kind: ImageKind,
    key: str,
    report_failure: ImageFailureReporter | None = None,
) -> ImageFetchResult:
    try:
        return ImageFetchResult(data=await images.fetch(kind, key, fallback=False))
    except ImageSourceError as error:
        logger.warning(
            "Seer image source failed: kind=%s key=%s error_type=%s",
            kind,
            key,
            type(error).__name__,
        )
        if report_failure is not None:
            await report_failure(kind, key, error)
        return ImageFetchResult(
            error=IMAGE_UNAVAILABLE_MESSAGE,
            status_code=(
                error.status_code if isinstance(error, ImageSourceStatusError) else None
            ),
        )


@cache
def placeholder_image(kind: ImageKind) -> bytes:
    """Return a presentation-only marker for one unavailable image asset."""

    size = _PLACEHOLDER_SIZES[kind]
    image = Image.new("RGBA", (size, size), (26, 48, 78, 255))
    draw = ImageDraw.Draw(image)
    inset = max(3, size // 16)
    width = max(2, size // 24)
    draw.rectangle(
        (inset, inset, size - inset - 1, size - inset - 1),
        outline=(94, 150, 216, 255),
        width=width,
    )
    draw.line(
        (inset * 2, inset * 2, size - inset * 2, size - inset * 2),
        fill=(94, 150, 216, 255),
        width=width,
    )
    draw.line(
        (size - inset * 2, inset * 2, inset * 2, size - inset * 2),
        fill=(94, 150, 216, 255),
        width=width,
    )
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def validate_image_data(data: bytes) -> None:
    """Reject corrupt responses before they reach the verified asset cache."""
    try:
        with Image.open(BytesIO(data)) as image:
            image.verify()
        with Image.open(BytesIO(data)) as image:
            image.load()
    except (
        OSError,
        ValueError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as error:
        raise ImageSourceError("图片素材解码或校验失败") from error


def to_data_uri(data: bytes, mime_type: str = "image/png") -> str:
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"
