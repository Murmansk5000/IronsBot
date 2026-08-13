# SPDX-License-Identifier: MIT
"""Read build-time SeerAPI facts needed by the pet information renderer."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ironsbot.services.seer.pet_info_views import (
    PetDerivedDisplayData,
    PetSoulmarkDisplayAddition,
    SoulmarkIconAsset,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def load_pet_derived_display_data(
    session: Session,
    *,
    pet_id: int,
    soulmark_ids: Iterable[int],
) -> PetDerivedDisplayData:
    """Load facts emitted by the SeerAPI build without renderer-side inference."""
    soulmark_display_order, soulmark_display_kinds = _load_soulmark_display_data(
        session,
        pet_id,
    )
    return PetDerivedDisplayData(
        soulmark_display_order=tuple(soulmark_display_order.items()),
        soulmark_icons=tuple(
            _load_soulmark_icons(session, pet_id, soulmark_ids).items()
        ),
        soulmark_display_additions=_load_soulmark_display_additions(session, pet_id),
        soulmark_display_kinds=tuple(soulmark_display_kinds.items()),
    )


def _load_soulmark_display_data(
    session: Session,
    pet_id: int,
) -> tuple[dict[int, int], dict[int, str]]:
    try:
        rows = tuple(
            session.execute(
                text(
                    """
                    SELECT soulmark_id, display_order, display_kind
                    FROM pet_soulmark_display
                    WHERE pet_id = :pet_id
                    ORDER BY display_order, soulmark_id
                    """
                ),
                {"pet_id": pet_id},
            )
        )
    except SQLAlchemyError:
        logger.debug("pet soulmark display facts are unavailable", exc_info=True)
        return {}, {}
    return (
        {int(row[0]): int(row[1]) for row in rows},
        {int(row[0]): str(row[2]) for row in rows},
    )


def _load_soulmark_icons(
    session: Session,
    pet_id: int,
    soulmark_ids: Iterable[int],
) -> dict[int, SoulmarkIconAsset]:
    ids = tuple(
        dict.fromkeys(soulmark_id for soulmark_id in soulmark_ids if soulmark_id > 0)
    )
    if not ids:
        return {}
    placeholders = ", ".join(f":soulmark_{index}" for index, _ in enumerate(ids))
    params: dict[str, int] = {"pet_id": pet_id}
    params.update(
        {f"soulmark_{index}": soulmark_id for index, soulmark_id in enumerate(ids)}
    )
    try:
        rows = session.execute(
            text(
                f"""
                SELECT soulmark_id, icon_id, icon_png, icon_png_content_type
                FROM soulmark_icon
                WHERE pet_id = :pet_id
                  AND soulmark_id IN ({placeholders})
                  AND icon_png_available = 1
                  AND icon_png IS NOT NULL
                ORDER BY soulmark_id, icon_id
                """
            ),
            params,
        ).mappings()
    except SQLAlchemyError:
        logger.debug("pre-rendered soulmark icon facts are unavailable", exc_info=True)
        return {}

    result: dict[int, SoulmarkIconAsset] = {}
    for row in rows:
        raw_png = row["icon_png"]
        png = raw_png.tobytes() if isinstance(raw_png, memoryview) else bytes(raw_png)
        result[int(row["soulmark_id"])] = SoulmarkIconAsset(
            icon_id=int(row["icon_id"]),
            png=png,
            content_type=str(row["icon_png_content_type"] or "image/png"),
        )
    return result


def _load_soulmark_display_additions(
    session: Session,
    pet_id: int,
) -> tuple[PetSoulmarkDisplayAddition, ...]:
    """Load explicit build-time corrections without renderer-side pet branches."""
    try:
        rows = session.execute(
            text(
                """
                SELECT display_id, description, analyze_description,
                       formatting_adjustment, intensified, intensified_to_id,
                       is_adv, pve_effective, tags_json
                FROM pet_soulmark_display_addition
                WHERE pet_id = :pet_id
                ORDER BY display_order, display_id
                """
            ),
            {"pet_id": pet_id},
        ).mappings()
    except SQLAlchemyError:
        logger.debug("soulmark display additions are unavailable", exc_info=True)
        return ()
    return tuple(
        PetSoulmarkDisplayAddition(
            id=int(row["display_id"]),
            desc=str(row["description"]),
            analyze_desc=(
                str(row["analyze_description"])
                if row["analyze_description"] is not None
                else None
            ),
            formatting_adjustment=(
                str(row["formatting_adjustment"])
                if row["formatting_adjustment"] is not None
                else None
            ),
            intensified=bool(row["intensified"]),
            intensified_to_id=(
                int(row["intensified_to_id"])
                if row["intensified_to_id"] is not None
                else None
            ),
            is_adv=bool(row["is_adv"]),
            pve_effective=(
                bool(row["pve_effective"])
                if row["pve_effective"] is not None
                else None
            ),
            tags=_tags_from_json(row["tags_json"]),
        )
        for row in rows
    )


def _tags_from_json(value: object) -> tuple[str, ...]:
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return ()
    return tuple(str(tag) for tag in parsed) if isinstance(parsed, list) else ()
