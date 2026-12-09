# SPDX-License-Identifier: MIT
"""Download only audited official bundles and extract release-equivalent art."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import warnings
from collections import OrderedDict
from dataclasses import dataclass
from io import BytesIO
from threading import Lock
from typing import TYPE_CHECKING

from httpx import HTTPError

from ironsbot.services.seer.asset_diagnostics import asset_stage
from ironsbot.services.seer.images import ImageSourceError

if TYPE_CHECKING:
    from httpx import AsyncClient

    from ironsbot.core.tasks import TaskSpawner

_ROOT = "https://newseer.61.com/Assets/StandaloneWindows64/DefaultPackage/"
_LOGGER = logging.getLogger(__name__)
_UNITY_IMPORT_LOCK = Lock()
_MAX_READY_BUNDLES = 4


@dataclass(frozen=True)
class Bundle:
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Texture:
    path: str
    blob: str
    size: tuple[int, int]
    rgba: str


# DefaultPackage 20261120150210. No mutable manifest or CDN data can add a row.
_CATALOG = {
    Bundle(
        "b6c9b6671cf0cc436908ba2d913624b7",
        36521632,
        "570fb1b7698ec6ddc7dd2e1247c3b2fd04b6eb4e4af4568aaaaa2244c6511151",
    ): (
        Texture(
            "pet/body/1400224",
            "485818959c394a100ad1221154e70ea8ffa3f3e8",
            (936, 724),
            "d11b1e280049d616f2b00abec9c8ed3bac6ccb0a2f02be7e0a4539c748288e15",
        ),
        Texture(
            "pet/body/1400207",
            "2f8f5db284af722e694915d43cc744d0cd9208fd",
            (1412, 928),
            "956e10276683323f0436012c8a8548c5ba932816730658c74c46bc312dae6742",
        ),
    ),
    Bundle(
        "c680ae28821f27e77a0b68a724eeb9aa",
        34553764,
        "28c059202f661c684770b809705f156b39b9a25e03633a9e48681adc682c7d48",
    ): (
        Texture(
            "pet/body/1400280",
            "485818959c394a100ad1221154e70ea8ffa3f3e8",
            (936, 724),
            "d11b1e280049d616f2b00abec9c8ed3bac6ccb0a2f02be7e0a4539c748288e15",
        ),
        Texture(
            "pet/body/1400284",
            "12d0ed550cd82c9af777037610352606f3180e82",
            (1376, 780),
            "c1a72d64bde25be21a76c5e4019a0973dc6114e1473b3afa6c8d5380b4c75858",
        ),
    ),
    Bundle(
        "5b301c15cbfe2704b729622fa39d80f1",
        10060917,
        "e4208db844dc91b5155dc8d313233c49ed0389f8e5e7de536a64e4b8c1934591",
    ): (
        Texture(
            "pet/body/4800",
            "6db865117d3ee57cc10b2cb156b1d02a7e133e56",
            (1548, 1284),
            "4307e76377bb976f852eb17931ccebc7858f42069c6887bec27b85ad57da76b6",
        ),
    ),
    Bundle(
        "4e75aaed29d946d4dac971ec0f31f37c",
        23903190,
        "987ce6e604ebdd85ecec2f230de0fb57ae969ac323551f2075b425a0347560e0",
    ): (
        Texture(
            "pet/body/4444",
            "43e579e876d844bdb77e602b9124d15f6b9e118b",
            (1444, 1356),
            "468e56eeaa46ef2f3410da505862dc55388c3f7156d146693150d0cd5cc51d80",
        ),
    ),
    Bundle(
        "6f395d2e24ff059c9923ff3f156195e7",
        5186626,
        "0d9d28f8c5fdbf89c6bfc08663bc92601a527fb15ab5ce271f385969818d502e",
    ): (
        Texture(
            "pet/head/4444",
            "6167a5571d2d6dd1e2fd402232a152ee5bb8afa6",
            (200, 200),
            "7c43d0e7a15771bfb52b70a7299fdc5986fe953ea98933e297acdfe1ed92cc00",
        ),
    ),
    Bundle(
        "2e95c6719a85c6efb87151d678ebc756",
        4705039,
        "0fe51f83a763d9dddc5607958e5d376f3dace5c39c017c29728afd3768a9c84d",
    ): (
        Texture(
            "pet/head/4800",
            "c4cb81d3677bf4fd29d867ef9909da92341a2502",
            (200, 200),
            "1fbea9a6d00a927b830e4dc94fac8c95c7512da5528042efe27cfd08ec02fe27",
        ),
    ),
    Bundle(
        "bf29a70b827cc4a5035039393de80d64",
        4639069,
        "b18cefed12ba3ea8142e8eba4ea9802c5acd6d4beb002318356906aa81c54375",
    ): (
        Texture(
            "countermark/icon/10001",
            "543979b15b05c63a2bbb448ad633f2800cffaa46",
            (128, 128),
            "66e882271a8c3915cd6ccd66d6e1ab6a8a3bd82aa6bbfa40f1d3acc55bf2431f",
        ),
    ),
}
_BY_PATH = {
    item.path: (bundle, item) for bundle, items in _CATALOG.items() for item in items
}
_PREFIX = {
    "pet_head": "pet/head",
    "pet_body": "pet/body",
    "mintmark": "countermark/icon",
}


def official_texture(kind: str, key: str) -> tuple[Bundle, Texture] | None:
    return _BY_PATH.get(f"{_PREFIX.get(kind)}/{key}")


def _decode(data: bytearray, textures: tuple[Texture, ...]) -> dict[str, bytes]:
    # UnityPy 1.24.2 imports an old stdlib resource helper on Python 3.11.
    with _UNITY_IMPORT_LOCK, warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r"open_binary is deprecated\.",
            category=DeprecationWarning,
            module=r"UnityPy\.helpers\.Tpk",
        )
        import UnityPy
        from UnityPy.classes import Texture2D

    wanted = {f"assets/art/ui/assets/{item.path}.png": item for item in textures}
    result: dict[str, bytes] = {}
    for path, obj in UnityPy.load(bytes(data)).container.items():
        if (item := wanted.get(path.lower())) is None:
            continue
        texture = obj.deref_parse_as_object() if obj.type.name == "Texture2D" else None
        if not isinstance(texture, Texture2D):
            continue
        image = texture.image.convert("RGBA")
        if (
            image.size == item.size
            and hashlib.sha256(image.tobytes()).hexdigest() == item.rgba
        ):
            output = BytesIO()
            image.save(output, format="PNG")
            result[item.path] = output.getvalue()
    return result


class OfficialSeerAssets:
    def __init__(self, client: AsyncClient, *, spawn: TaskSpawner) -> None:
        self._client = client
        self._spawn = spawn
        self._workers = asyncio.Semaphore(2)
        self._pending: dict[Bundle, asyncio.Task[dict[str, bytes]]] = {}
        self._ready: OrderedDict[Bundle, dict[str, bytes]] = OrderedDict()

    async def fetch(self, bundle: Bundle, texture: Texture) -> bytes:
        asset_stage("等待官方资源包校验与解码")
        if bundle in self._ready:
            self._ready.move_to_end(bundle)
            result = self._ready[bundle]
        else:
            task = self._pending.get(bundle)
            if task is None:
                task = self._spawn(self._load(bundle), name="seer-official-bundle")
                self._pending[bundle] = task
            result = await asyncio.shield(task)
        if data := result.get(texture.path):
            return data
        raise ImageSourceError("官方素材包不可用或纹理与发布原图不一致")

    async def _load(self, bundle: Bundle) -> dict[str, bytes]:
        data = bytearray()
        try:
            async with self._workers:
                async with (
                    asyncio.timeout(12),
                    self._client.stream(
                        "GET", _ROOT + bundle.name, follow_redirects=False
                    ) as response,
                ):
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > bundle.size:
                            return {}
                        data.extend(chunk)
                if (
                    len(data) != bundle.size
                    or hashlib.sha256(data).hexdigest() != bundle.sha256
                ):
                    return {}
                try:
                    result = await asyncio.to_thread(_decode, data, _CATALOG[bundle])
                except Exception as error:  # noqa: BLE001 - third-party decoder boundary
                    _LOGGER.warning(
                        "Official bundle decode failed: %s", type(error).__name__
                    )
                    return {}
        except (HTTPError, TimeoutError, OSError, ValueError):
            return {}
        else:
            if result:
                self._ready[bundle] = result
                if len(self._ready) > _MAX_READY_BUNDLES:
                    self._ready.popitem(last=False)
            return result
        finally:
            self._pending.pop(bundle, None)
