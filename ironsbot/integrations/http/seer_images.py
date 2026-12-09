# SPDX-License-Identifier: MIT
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from contextlib import contextmanager
from functools import partial
from time import monotonic
from typing import TYPE_CHECKING, TypeVar
from urllib.parse import urlsplit

from httpx import (
    AsyncClient,
    ConnectError,
    ConnectTimeout,
    HTTPStatusError,
    NetworkError,
    ReadTimeout,
    RemoteProtocolError,
    RequestError,
    TimeoutException,
    codes,
)

from ironsbot.services.seer.asset_diagnostics import (
    AssetAttempt,
    asset_source,
    asset_stage,
    current_asset_progress,
    pet_info_portrait_fetch,
)
from ironsbot.services.seer.images import (
    ImageSourceError,
    ImageSourceStatusError,
    MissingImageRepositoryError,
    PreparedImageRequest,
    RetryableImageSourceError,
    is_retryable_image_error,
    placeholder_image,
    validate_image_data,
)
from ironsbot.services.seer.render_pipeline import render_step

from .official_seer_assets import official_texture

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from httpx import Response

    from ironsbot.integrations.http.clients import HttpClients
    from ironsbot.services.seer.images import (
        AssetRepositoryKind,
        ImageKind,
        PublishedRenderAssetSnapshot,
    )

    from .official_seer_assets import Bundle, OfficialSeerAssets, Texture

_PINNED_ASSET_PATHS: dict[ImageKind, tuple[tuple[AssetRepositoryKind, str], ...]] = {
    "abnormal": (
        ("battle_effect", "newseer/assets/art/ui/assets/battleeffect/abnormal/{}.png"),
    ),
    "autocard_chip": (("default", "newseer/assets/game/ui/autocard/s2chip/{}.png"),),
    "autocard_card": (("default", "newseer/assets/art/autocard/texture/cards/{}.png"),),
    "autocard_role": (
        ("default", "newseer/assets/art/autocard/texture/roles/card/{}.png"),
    ),
    "battle_effect": (
        (
            "battle_effect",
            "newseer/assets/art/ui/assets/battleeffect/abnormal/{}.png",
        ),
    ),
    "common": (("default", "newseer/assets/art/ui/common/{}.png"),),
    "element_type": (("element_type", "newseer/assets/art/ui/assets/pettype/{}.png"),),
    "equip": (("equip", "newseer/assets/art/ui/assets/item/cloth/prev/{}.png"),),
    "item": (
        ("item", "newseer/assets/art/ui/assets/item/doodle/icon/{}.png"),
        ("item", "newseer/assets/art/ui/assets/item/petitem/icon/{}.png"),
        ("item", "newseer/assets/art/ui/assets/item/skillstone/icon/{}.png"),
        ("item", "newseer/assets/art/ui/assets/item/throw/icon/{}.png"),
        ("item", "newseer/assets/art/ui/assets/item/userinfo/icon/{}.png"),
    ),
    "mintmark": (("mintmark", "newseer/assets/art/ui/assets/countermark/icon/{}.png"),),
    "mount": (
        ("default", "newseer/assets/art/ui/assets/item/cloth/prev/{}.png"),
        ("default", "newseer/assets/art/ui/assets/item/cloth/icon/{}.png"),
        ("mount", "mount/{}.png"),
    ),
    "pet_body": (("pet_body", "newseer/assets/art/ui/assets/pet/body/{}.png"),),
    "pet_head": (("pet_head", "newseer/assets/art/ui/assets/pet/head/{}.png"),),
    "sign_buff": (
        ("sign_buff", "newseer/assets/art/ui/assets/battleeffect/signbuff/{}.png"),
    ),
    "soulmark_icon": (("default", "newseer/assets/art/ui/assets/effecticon/{}.png"),),
    "suit": (("suit", "newseer/assets/art/ui/assets/item/cloth/suiticon/{}.png"),),
    "title": (("title", "newseer/assets/art/ui/assets/achieve/title/{}.png"),),
}
_PINNED_ASSET_ROOTS = (
    "https://raw.githubusercontent.com/{repository}/{revision}/",
    "https://cdn.jsdelivr.net/gh/{repository}@{revision}/",
)
_T = TypeVar("_T")
_MISSING_IMAGE_STATUSES = frozenset({404, 410})
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_LFS_POINTER = re.compile(
    rb"version https://git-lfs.github.com/spec/v1\r?\n"
    rb"oid sha256:([0-9a-f]{64})\r?\nsize ([0-9]+)\r?\n?"
)
_AUDITED_PRIMARY_REPOSITORY = "Murmansk-Seer/seer-unity-assets"
_CNB_SUIT_REPOSITORY = "HurryWang/seer-unity-suit-assets"
_CNB_SUIT_REF = "main"
_CNB_BODY_REPOSITORY = "HurryWang/seer-unity-img-assets"
_CNB_BODY_REF = "master"
_CNB_INVALID_IMAGE_MESSAGE = "CNB 素材不是 PNG 图片"
_CNB_INVALID_LFS_POINTER_MESSAGE = "CNB 立绘 LFS 指针格式无效"
_CNB_MISSING_LFS_URL_MESSAGE = "CNB 立绘 LFS 下载地址缺失"
_CNB_INVALID_LFS_URL_MESSAGE = "CNB 立绘 LFS 下载地址无效"
_CNB_INVALID_LFS_HOST_MESSAGE = "CNB 立绘 LFS 下载域名无效"
_CNB_LFS_CHECKSUM_MESSAGE = "CNB 立绘 LFS 校验失败"
_CNB_BLOB_MISMATCH_MESSAGE = "CNB 素材与当前发布版本不一致"
_PUBLISHED_BLOB_MISMATCH_MESSAGE = "立绘与发布 Git blob 不一致"
_CNB_FALLBACK_PATHS: dict[ImageKind, tuple[str, str, str]] = {
    "battle_effect": (
        _CNB_SUIT_REPOSITORY,
        _CNB_SUIT_REF,
        "battleeffect_abnormal/{}.png",
    ),
    "mintmark": (
        _CNB_SUIT_REPOSITORY,
        _CNB_SUIT_REF,
        "countermark_icon/{}.png",
    ),
    "pet_body": (_CNB_BODY_REPOSITORY, _CNB_BODY_REF, "pet_body/{}.png"),
    "pet_head": (
        _CNB_SUIT_REPOSITORY,
        _CNB_SUIT_REF,
        "defaultpackage_assets_art_ui_assets_pet_head/{}.png",
    ),
    "sign_buff": (
        _CNB_SUIT_REPOSITORY,
        _CNB_SUIT_REF,
        "battleeffect_signbuff/{}.png",
    ),
    "soulmark_icon": (
        _CNB_SUIT_REPOSITORY,
        _CNB_SUIT_REF,
        "effecticon/{}.png",
    ),
    "suit": (
        _CNB_SUIT_REPOSITORY,
        _CNB_SUIT_REF,
        "defaultpackage_assets_art_ui_assets_item_cloth_suiticon/{}.png",
    ),
}
_LOGGER = logging.getLogger(__name__)
_PET_INFO_SOURCE_TIMEOUT_SECONDS = 10.0
_PET_INFO_BLOB_HEDGE_SECONDS = 2.0
_PET_INFO_BLOB_TIMEOUT_SECONDS = 25.0
_PET_INFO_BLOB_MAX_BYTES = 12 * 1024 * 1024
_PET_INFO_BLOB_MIN_PART_BYTES = 256 * 1024
_PET_INFO_BLOB_MAX_PARTS = 8
_BLOB_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")
_BLOB_RANGE_ERROR = "发布立绘下载区间不一致"
_BLOB_SIZE_ERROR = "发布立绘超过下载大小限制"
_VERIFIED_CDN_ROOT = "https://fastly.jsdelivr.net/gh/"


class HttpSeerImageSource:
    def __init__(
        self,
        clients: HttpClients,
        *,
        asset_snapshot_getter: Callable[[], PublishedRenderAssetSnapshot | None],
        asset_blob_getter: Callable[
            [ImageKind, str, PublishedRenderAssetSnapshot], str | None
        ]
        | None = None,
        official_assets: OfficialSeerAssets | None = None,
    ) -> None:
        self._clients = clients
        self._official = official_assets
        self._asset_snapshot_getter = asset_snapshot_getter
        self._asset_blob_getter = asset_blob_getter

    async def fetch(
        self,
        kind: ImageKind,
        key: str,
        *,
        fallback: bool = True,
    ) -> bytes:
        request = self.prepare(kind, key, fallback=fallback)
        try:
            return await request.fetch()
        except ImageSourceError:
            if request.fallback is None:
                raise
            return request.fallback()

    def prepare(
        self,
        kind: ImageKind,
        key: str,
        *,
        fallback: bool,
    ) -> PreparedImageRequest:
        snapshot = self._asset_snapshot_getter()
        if snapshot is None:
            raise ImageSourceError("当前数据版本缺少已验证的渲染素材清单")
        urls = self._urls_for(kind, key, snapshot)
        cnb_url = self._cnb_url_for(kind, key, snapshot)
        bounded = kind == "pet_body" and pet_info_portrait_fetch.get()
        identity = snapshot.cache_identity
        official = official_texture(kind, key)
        blob = (
            self._asset_blob_getter(kind, key, snapshot)
            if self._asset_blob_getter is not None
            and (kind == "pet_body" or official is not None)
            else None
        )
        if blob and kind == "pet_body":
            identity = f"{identity}:blob:{blob}"
        fetch = partial(
            self._fetch_urls,
            kind,
            key,
            snapshot,
            urls,
            cnb_url,
            bounded=bounded,
        )
        operation = (
            partial(self._fetch_pet_info_portrait, key, snapshot, fetch)
            if bounded and cnb_url is not None
            else fetch
        )
        if (
            self._official is not None
            and official is not None
            and blob == official[1].blob
        ):
            operation = partial(self._with_official_source, operation, *official)
        return PreparedImageRequest(
            identity=identity,
            fetch=operation,
            fallback=partial(placeholder_image, kind) if fallback else None,
            flight_policy="pet-info" if bounded else "",
        )

    async def _with_official_source(
        self, primary: Callable[[], Awaitable[bytes]], bundle: Bundle, texture: Texture
    ) -> bytes:
        async def read(
            operation: Callable[[], Awaitable[bytes]],
        ) -> bytes | ImageSourceError:
            try:
                return await operation()
            except ImageSourceError as error:
                return error

        async def backup() -> bytes:
            with _asset_attempt("official-unity"):
                assert self._official is not None
                return await self._official.fetch(bundle, texture)

        async with asyncio.TaskGroup() as group:
            original = group.create_task(_capture_asset_source(read(primary)))
            done, _ = await asyncio.wait(
                [original], timeout=_PET_INFO_BLOB_HEDGE_SECONDS
            )
            if done:
                result, route = original.result()
                if isinstance(result, bytes):
                    asset_source.set(route)
                    return result
            official = group.create_task(_capture_asset_source(read(backup)))
            try:
                for attempt in asyncio.as_completed((original, official)):
                    result, route = await attempt
                    if isinstance(result, bytes):
                        asset_source.set(route)
                        return result
            finally:
                original.cancel()
                official.cancel()
        error, _ = original.result()
        assert isinstance(error, ImageSourceError)
        raise error

    async def _fetch_pet_info_portrait(
        self,
        key: str,
        snapshot: PublishedRenderAssetSnapshot,
        fetch: Callable[[], Awaitable[bytes]],
    ) -> bytes:
        if (
            self._asset_blob_getter is None
            or not (digest := self._asset_blob_getter("pet_body", key, snapshot))
            or not re.fullmatch(r"[0-9a-f]{40}", digest)
        ):
            return await fetch()

        async def read(
            operation: Callable[[], Awaitable[bytes]],
        ) -> bytes | ImageSourceError:
            try:
                return await operation()
            except ImageSourceError as error:
                return error

        retryable = None
        async with asyncio.TaskGroup() as group:
            primary = group.create_task(_capture_asset_source(read(fetch)))
            done, _ = await asyncio.wait(
                [primary], timeout=_PET_INFO_BLOB_HEDGE_SECONDS
            )
            if done:
                result, route = primary.result()
                if isinstance(result, bytes):
                    asset_source.set(route)
                    return result
            backup = group.create_task(
                _capture_asset_source(read(partial(self._fetch_published_blob, digest)))
            )
            cdn = group.create_task(
                _capture_asset_source(
                    read(
                        partial(
                            self._fetch_verified_portrait_cdn, key, snapshot, digest
                        )
                    )
                )
            )
            try:
                for attempt in asyncio.as_completed((primary, backup, cdn)):
                    result, route = await attempt
                    if isinstance(result, bytes):
                        asset_source.set(route)
                        return result
                    if is_retryable_image_error(result):
                        retryable = result
            finally:
                primary.cancel()
                backup.cancel()
                cdn.cancel()
        if retryable is not None:
            raise retryable
        raise ImageSourceError("立绘各来源均未返回可用素材")

    async def _fetch_verified_portrait_cdn(
        self, key: str, snapshot: PublishedRenderAssetSnapshot, digest: str
    ) -> bytes:
        repository = snapshot.repository_for("pet_body")
        if repository is None or repository.repository != _AUDITED_PRIMARY_REPOSITORY:
            raise ImageSourceError(_PUBLISHED_BLOB_MISMATCH_MESSAGE)
        path = _PINNED_ASSET_PATHS["pet_body"][0][1].format(key)
        pinned_repository = f"{repository.repository}@{repository.revision}"
        url = f"{_VERIFIED_CDN_ROOT}{pinned_repository}/{path}"
        try:
            with _asset_attempt("jsdelivr-fastly"):
                async with (
                    asyncio.timeout(_PET_INFO_BLOB_TIMEOUT_SECONDS),
                    self._clients.seer_mirror_slots,
                ):
                    image = await self._read_published_blob(
                        url, accept="image/png", retry_connection=True
                    )
                _verify_published_png(image, digest)
        except (HTTPStatusError, RequestError, TimeoutError) as error:
            raise _image_source_error(error) from None
        return image

    async def _fetch_published_blob(self, digest: str) -> bytes:
        url = f"https://api.github.com/repos/{_AUDITED_PRIMARY_REPOSITORY}/git/blobs/{digest}"
        try:
            with _asset_attempt("github-blob"):
                async with (
                    asyncio.timeout(_PET_INFO_BLOB_TIMEOUT_SECONDS),
                    self._clients.seer_blob_slots,
                ):
                    image = await self._read_published_blob(url)
                _verify_published_png(image, digest)
        except (HTTPStatusError, RequestError, TimeoutError) as error:
            raise _image_source_error(error) from None
        return image

    async def _read_published_blob(
        self,
        url: str,
        *,
        accept: str = "application/vnd.github.raw+json",
        retry_connection: bool = False,
    ) -> bytes:
        async def read_part(
            start: int, end: int, *, total: int | None = None
        ) -> tuple[bytes, int]:
            try:
                return await self._read_blob_part(
                    url, start, end, accept=accept, total=total
                )
            except (ConnectError, ConnectTimeout):
                if not retry_connection:
                    raise
                _LOGGER.debug("Verified CDN portrait range: retrying connection")
                return await self._read_blob_part(
                    url, start, end, accept=accept, total=total
                )

        first, total = await read_part(0, 0)
        if total == len(first):
            return first
        remaining = total - len(first)
        count = min(
            _PET_INFO_BLOB_MAX_PARTS,
            (remaining + _PET_INFO_BLOB_MIN_PART_BYTES - 1)
            // _PET_INFO_BLOB_MIN_PART_BYTES,
        )
        pieces = await asyncio.gather(
            *(
                read_part(
                    1 + index * remaining // count,
                    (index + 1) * remaining // count,
                    total=total,
                )
                for index in range(count)
            ),
            return_exceptions=True,
        )
        result = bytearray(first)
        for piece in pieces:
            if isinstance(piece, BaseException):
                raise piece
            result.extend(piece[0])
        return bytes(result)

    async def _read_blob_part(
        self,
        url: str,
        start: int,
        end: int,
        *,
        accept: str,
        total: int | None = None,
    ) -> tuple[bytes, int]:
        # HTTP caches need not understand partial content; the assembled image uses
        # the existing manifest-keyed asset cache after verification instead.
        async with self._clients.origin.stream(
            "GET",
            url,
            headers={
                "Accept": accept,
                "Accept-Encoding": "identity",
                "Range": f"bytes={start}-{end}",
            },
            follow_redirects=False,
        ) as response:
            response.raise_for_status()
            if response.status_code == codes.OK and total is None:
                cap = _PET_INFO_BLOB_MAX_BYTES
            else:
                match = _BLOB_RANGE.fullmatch(response.headers.get("Content-Range", ""))
                if (
                    response.status_code != codes.PARTIAL_CONTENT
                    or match is None
                    or (int(match[1]), int(match[2])) != (start, end)
                    or (total is not None and int(match[3]) != total)
                    or not end < int(match[3]) <= _PET_INFO_BLOB_MAX_BYTES
                ):
                    raise ImageSourceError(_BLOB_RANGE_ERROR)
                cap = end - start + 1
                total = int(match[3])
            data = await _read_capped_bytes(response, cap)
            if total is not None and len(data) != cap:
                raise ImageSourceError(_BLOB_RANGE_ERROR)
            return data, total if total is not None else len(data)

    async def _fetch_urls(  # noqa: C901, PLR0912, PLR0913, PLR0915 - source selection
        self,
        kind: ImageKind,
        key: str,
        snapshot: PublishedRenderAssetSnapshot,
        urls: tuple[str, ...],
        cnb_url: str | None,
        *,
        bounded: bool,
    ) -> bytes:
        last_error: ImageSourceError | None = None
        non_missing_error: ImageSourceError | None = None
        retryable: ImageSourceError | None = None
        timeout = _PET_INFO_SOURCE_TIMEOUT_SECONDS if bounded else None
        expected_blob = (
            self._asset_blob_getter(kind, key, snapshot)
            if self._asset_blob_getter is not None and kind == "pet_body"
            else None
        )
        for url in urls:
            try:
                with _asset_attempt(
                    "github-raw"
                    if url.startswith(_PINNED_ASSET_ROOTS[0].split("{")[0])
                    else "jsdelivr"
                ):
                    async with asyncio.timeout(timeout):
                        with render_step("素材请求"):
                            data = await self._get(self._clients.cache, url)
                    asset_stage("校验与解码")
                    with render_step("素材校验与解码"):
                        validate_image_data(data)
                        _verify_expected_blob(data, expected_blob)
            except (  # noqa: PERF203 - alternate upstream after any failed source
                HTTPStatusError,
                RequestError,
                ImageSourceError,
                TimeoutError,
            ) as error:
                last_error = (
                    error
                    if isinstance(error, ImageSourceError)
                    else _image_source_error(error)
                )
                if is_retryable_image_error(last_error):
                    retryable = last_error
                if (
                    not isinstance(last_error, ImageSourceStatusError)
                    or last_error.status_code not in _MISSING_IMAGE_STATUSES
                ):
                    non_missing_error = last_error
            else:
                return data
        # Published alternate URLs are usable only with the authoritative blob.
        alternate_urls = snapshot.fallback_urls.get(kind, {}).get(key, ())
        alternate_blob = (
            self._asset_blob_getter(kind, key, snapshot)
            if alternate_urls and self._asset_blob_getter is not None
            else None
        )
        if alternate_blob:
            for alternate in alternate_urls:
                source = (
                    "cnb" if alternate.startswith("https://cnb.cool/") else "seerh5"
                )
                try:
                    with _asset_attempt(source):
                        async with asyncio.timeout(timeout):
                            data = await self._get(self._clients.cache, alternate)
                        asset_stage("校验与解码")
                        validate_image_data(data)
                        _verify_expected_blob(data, alternate_blob)
                except (
                    HTTPStatusError,
                    RequestError,
                    ImageSourceError,
                    TimeoutError,
                ) as error:
                    failure = (
                        error
                        if isinstance(error, ImageSourceError)
                        else _image_source_error(error)
                    )
                    if is_retryable_image_error(failure):
                        retryable = failure
                    _LOGGER.debug(
                        "%s image fallback failed: kind=%s error_type=%s",
                        source,
                        kind,
                        type(error).__name__,
                    )
                else:
                    return data
        if (
            non_missing_error is not None
            and cnb_url is not None
            and self._asset_blob_getter is not None
            and (expected_blob := self._asset_blob_getter(kind, key, snapshot))
        ):
            try:
                with _asset_attempt("cnb"):
                    async with asyncio.timeout(timeout):
                        data = await self._fetch_cnb(
                            kind,
                            cnb_url,
                            expected_blob,
                        )
                    validate_image_data(data)
            except (
                HTTPStatusError,
                RequestError,
                ImageSourceError,
                TimeoutError,
            ) as error:
                failure = (
                    error
                    if isinstance(error, ImageSourceError)
                    else _image_source_error(error)
                )
                if is_retryable_image_error(failure):
                    retryable = failure
                _LOGGER.debug(
                    "CNB image fallback failed: kind=%s error_type=%s",
                    kind,
                    type(error).__name__,
                )
            else:
                return data
        error = (
            retryable
            or non_missing_error
            or last_error
            or ImageSourceError("所有图片 URL 均请求失败")
        )
        raise error

    def _cnb_url_for(
        self,
        kind: ImageKind,
        key: str,
        snapshot: PublishedRenderAssetSnapshot,
    ) -> str | None:
        source = _CNB_FALLBACK_PATHS.get(kind)
        if source is None:
            return None
        repository_kind = _PINNED_ASSET_PATHS[kind][0][0]
        repository = snapshot.repository_for(repository_kind)
        if repository is None or repository.repository != _AUDITED_PRIMARY_REPOSITORY:
            return None
        cnb_repository, cnb_ref, path = source
        return (
            f"https://cnb.cool/{cnb_repository}/-/git/raw/{cnb_ref}/"
            f"imgs/{path.format(key)}"
        )

    async def _fetch_cnb(
        self,
        kind: ImageKind,
        url: str,
        expected_blob: str,
    ) -> bytes:
        data = await self._get(self._clients.cache, url)
        asset_stage("校验与解码")
        pointer_matches = _git_blob(data) == expected_blob
        if kind == "pet_body" and data.startswith(
            b"version https://git-lfs.github.com"
        ):
            data = await self._fetch_cnb_lfs(data)
        if not pointer_matches and _git_blob(data) != expected_blob:
            raise ImageSourceError(_CNB_BLOB_MISMATCH_MESSAGE)
        if not data.startswith(_PNG_SIGNATURE):
            raise ImageSourceError(_CNB_INVALID_IMAGE_MESSAGE)
        return data

    async def _fetch_cnb_lfs(self, pointer: bytes) -> bytes:
        match = _LFS_POINTER.fullmatch(pointer)
        if match is None:
            raise ImageSourceError(_CNB_INVALID_LFS_POINTER_MESSAGE)
        oid = match.group(1).decode("ascii")
        size = int(match.group(2))
        with _asset_attempt("cnb-lfs-batch"):
            download_url = await self._cnb_lfs_download_url(oid, size)
        with _asset_attempt("cnb-lfs-download"):
            data = await self._get(self._clients.cache, download_url)
            asset_stage("校验与解码")
            if len(data) != size or hashlib.sha256(data).hexdigest() != oid:
                raise ImageSourceError(_CNB_LFS_CHECKSUM_MESSAGE)
        return data

    async def _cnb_lfs_download_url(self, oid: str, size: int) -> str:
        response = await self._clients.cache.post(
            f"https://cnb.cool/{_CNB_BODY_REPOSITORY}.git/info/lfs/objects/batch",
            headers={
                "Accept": "application/vnd.git-lfs+json",
                "Content-Type": "application/vnd.git-lfs+json",
            },
            json={
                "operation": "download",
                "transfers": ["basic"],
                "objects": [{"oid": oid, "size": size}],
            },
        )
        response.raise_for_status()
        asset_stage("校验与解码")
        try:
            payload = response.json()
            download_url = payload["objects"][0]["actions"]["download"]["href"]
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as error:
            raise ImageSourceError(_CNB_MISSING_LFS_URL_MESSAGE) from error
        if not isinstance(download_url, str):
            raise ImageSourceError(_CNB_INVALID_LFS_URL_MESSAGE)
        parsed_url = urlsplit(download_url)
        if parsed_url.scheme != "https" or parsed_url.hostname != "lfs.cnb.cool":
            raise ImageSourceError(_CNB_INVALID_LFS_HOST_MESSAGE)
        return download_url

    def _urls_for(
        self,
        kind: ImageKind,
        key: str,
        snapshot: PublishedRenderAssetSnapshot,
    ) -> tuple[str, ...]:
        urls: list[str] = []
        for repository_kind, path in _PINNED_ASSET_PATHS[kind]:
            repository = snapshot.repository_for(repository_kind)
            if repository is None:
                continue
            roots = (
                root.format(
                    repository=repository.repository,
                    revision=repository.revision,
                )
                for root in _PINNED_ASSET_ROOTS
            )
            urls.extend(f"{root}{path.format(key)}" for root in roots)
        if not urls:
            raise MissingImageRepositoryError(kind)
        return tuple(dict.fromkeys(urls))

    async def _get(
        self,
        client: AsyncClient,
        url: str,
    ) -> bytes:
        response = await client.get(url)
        response.raise_for_status()
        return response.content


async def _capture_asset_source(operation: Awaitable[_T]) -> tuple[_T, str]:
    token = asset_source.set("unknown")
    try:
        return await operation, asset_source.get()
    finally:
        asset_source.reset(token)


def _image_source_error(
    error: HTTPStatusError | RequestError | TimeoutError,
) -> ImageSourceError:
    if isinstance(error, HTTPStatusError):
        return ImageSourceStatusError(
            error.response.status_code,
            f"HTTP {error.response.status_code}",
        )
    if isinstance(
        error, (NetworkError, RemoteProtocolError, TimeoutException, TimeoutError)
    ):
        return RetryableImageSourceError(_attempt_outcome(error))
    return ImageSourceError(_attempt_outcome(error))


def _attempt_outcome(error: BaseException) -> str:
    if isinstance(error, HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    if isinstance(error, ConnectTimeout):
        return "连接超时"
    if isinstance(error, ReadTimeout):
        return "读取超时"
    if isinstance(error, TimeoutError):
        return "单路时限耗尽"
    if isinstance(error, ImageSourceError):
        return "校验失败"
    return type(error).__name__


@contextmanager
def _asset_attempt(source: str) -> Iterator[None]:
    progress = current_asset_progress()
    if progress is None:
        yield
        asset_source.set(source)
        return
    progress.enter("上游请求")
    attempt = AssetAttempt(source)
    progress.attempts.append(attempt)
    try:
        yield
    except BaseException as error:
        attempt.outcome = _attempt_outcome(error)
        raise
    else:
        attempt.outcome = "成功"
        asset_source.set(source)
    finally:
        attempt.elapsed = monotonic() - attempt.started


def _git_blob(data: bytes) -> str:
    return hashlib.sha1(
        f"blob {len(data)}\0".encode() + data, usedforsecurity=False
    ).hexdigest()


def _verify_expected_blob(data: bytes, expected_blob: str | None) -> None:
    if expected_blob is not None and _git_blob(data) != expected_blob:
        raise ImageSourceError(_PUBLISHED_BLOB_MISMATCH_MESSAGE)


async def _read_capped_bytes(response: Response, cap: int) -> bytes:
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > cap:
            raise ImageSourceError(_BLOB_SIZE_ERROR)
        data.extend(chunk)
    return bytes(data)


def _verify_published_png(image: bytes, digest: str) -> None:
    if not image.startswith(_PNG_SIGNATURE) or _git_blob(image) != digest:
        raise ImageSourceError(_PUBLISHED_BLOB_MISMATCH_MESSAGE)
    validate_image_data(image)
