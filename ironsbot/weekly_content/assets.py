# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate published weekly thumbnails before handing their bytes to HTMLKit."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from .index import NewContentItem

_PINNED_SOURCE = re.compile(
    r"([A-Za-z0-9_-]+/[A-Za-z0-9_.-]+)@([0-9a-f]{40}):"
    r"([A-Za-z0-9._/-]+)(?:#blob:([0-9a-f]{40}))?"
)
_SHA256 = re.compile(r"[0-9a-f]{64}")
_KINDS = {
    "pet": "pet_head",
    "peak_pool": "pet_head",
    "peak_expert_pool": "pet_head",
    "peak_master_pool": "pet_head",
    "pet_skin": "pet_body",
    "mintmark": "mintmark",
    "suit": "suit",
    "equip": "equip",
    "mount": "mount",
}


def thumbnail_key(item: NewContentItem) -> tuple[str, str] | None:
    kind = _KINDS.get(item.category)
    key = (
        item.payload.get("resource_id")
        if item.category == "pet_skin"
        else item.entity_id
    )
    if kind is None or type(key) is not int or key <= 0:
        return None
    return kind, str(key)


@dataclass(frozen=True, slots=True)
class PinnedThumbnail:
    url: str
    sha256: str
    git_blob: str

    @classmethod
    def from_manifest(cls, source: str, sha256: str) -> PinnedThumbnail | None:
        match = _PINNED_SOURCE.fullmatch(source)
        if match is None:
            return None
        repo, commit, path, blob = match.groups(default="")
        if (
            any(
                part in {"", ".", ".."} for part in (*repo.split("/"), *path.split("/"))
            )
            or not path.endswith(".png")
            or (sha256 and _SHA256.fullmatch(sha256) is None)
            or not (sha256 or blob)
        ):
            return None
        return cls(
            f"https://raw.githubusercontent.com/{repo}/{commit}/{quote(path)}",
            sha256,
            blob,
        )

    def matches(self, data: bytes) -> bool:
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            return False
        if self.sha256:
            return hashlib.sha256(data).hexdigest() == self.sha256
        header = f"blob {len(data)}\0".encode("ascii")
        return (
            hashlib.sha1(header + data, usedforsecurity=False).hexdigest()
            == self.git_blob
        )
