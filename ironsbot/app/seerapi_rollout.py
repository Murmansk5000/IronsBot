# SPDX-License-Identifier: MIT
"""Keep independently released SeerAPI contracts in separate channels and caches."""

from __future__ import annotations

from os import environ
from pathlib import Path
from typing import TYPE_CHECKING

from ironsbot.config.models.operations import SEERAPI_DATA_RELEASE

if TYPE_CHECKING:
    from ironsbot.config.models.operations import DataSourceConfig

PAIRED_RELEASE_ENV = "IRONSBOT_PAIRED_SEERAPI"
PAIRED_IMAGE_MARKER = Path("/app/.ironsbot-paired-seerapi")
LEGACY_URL = f"{SEERAPI_DATA_RELEASE}/seerapi-data-latest/seerapi-data.sqlite"
RELEASE_URL = f"{SEERAPI_DATA_RELEASE}/seerapi-data-v4/seerapi-data.sqlite"
VERIFIED_CHECKSUM_URL = (
    f"{SEERAPI_DATA_RELEASE}/seerapi-data-v4/seerapi-v4-verified.sha256"
)
MISSING_SOURCE = "Paired SeerAPI rollout has no configured data source"
MISSING_DATABASE = "Paired SeerAPI v4 database did not load; refusing startup"
CUSTOM_SOURCE = "Paired SeerAPI rollout requires the official v4 release source"
CHECKSUM_CHANNEL_MISMATCH = (
    "SeerAPI URL and checksum are not from the same release channel"
)


def paired_release_required() -> bool:
    return PAIRED_IMAGE_MARKER.is_file() or environ.get(PAIRED_RELEASE_ENV) == "4"


def seerapi_source_for_release(source: DataSourceConfig) -> DataSourceConfig:
    """Redirect only the official source, never an operator's private mirror."""
    if source.url not in (LEGACY_URL, RELEASE_URL):
        if paired_release_required():
            raise RuntimeError(CUSTOM_SOURCE)
        return source
    approved_fingerprints = {"", source.url + ".sha256"}
    if source.url == RELEASE_URL:
        approved_fingerprints.add(VERIFIED_CHECKSUM_URL)
    if source.fingerprint_url not in approved_fingerprints:
        raise RuntimeError(CHECKSUM_CHANNEL_MISMATCH)
    path = Path(source.local_path)
    if source.url == LEGACY_URL or not path.stem.endswith("-v4"):
        path = path.with_stem(path.stem + "-v4")
    return source.model_copy(
        update={
            "url": RELEASE_URL,
            "fingerprint_url": VERIFIED_CHECKSUM_URL,
            "local_path": str(path),
        }
    )
