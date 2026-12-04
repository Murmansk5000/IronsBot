# SPDX-License-Identifier: MIT
"""Pixel evidence derived only from checksum-verified published PNG files."""

from __future__ import annotations

import hashlib
from io import BytesIO
from types import MappingProxyType

from PIL import Image

# Keys identify the published Git object, never a pet or a mirror URL.
# See docs/specs/2026-12-04-pet-info-asset-deadline.md for provenance.
PUBLISHED_PORTRAIT_PIXELS = MappingProxyType(
    {
        "43e579e876d844bdb77e602b9124d15f6b9e118b": (
            (1444, 1356),
            "468e56eeaa46ef2f3410da505862dc55388c3f7156d146693150d0cd5cc51d80",
        ),
        "6db865117d3ee57cc10b2cb156b1d02a7e133e56": (
            (1548, 1284),
            "4307e76377bb976f852eb17931ccebc7858f42069c6887bec27b85ad57da76b6",
        ),
    }
)


def matches_published_portrait_pixels(data: bytes, expected_blob: str) -> bool:
    if (evidence := PUBLISHED_PORTRAIT_PIXELS.get(expected_blob)) is None:
        return False
    size, digest = evidence
    try:
        with Image.open(BytesIO(data)) as image:
            return (
                image.format == "PNG"
                and image.size == size
                and getattr(image, "n_frames", 1) == 1
                and not {
                    "icc_profile",
                    "gamma",
                    "srgb",
                    "chromaticity",
                    "exif",
                }.intersection(image.info)
                and hashlib.sha256(image.convert("RGBA").tobytes()).hexdigest()
                == digest
            )
    except (OSError, ValueError, Image.DecompressionBombError):
        return False
