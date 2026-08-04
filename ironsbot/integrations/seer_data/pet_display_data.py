# SPDX-License-Identifier: MIT
"""Read build-time SeerAPI facts needed by the pet information renderer."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ironsbot.services.seer.rendering.pet_info_models import (
    PetDerivedDisplayData,
    PetSpecialEffectView,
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
    return PetDerivedDisplayData(
        soulmark_display_order=tuple(
            _load_soulmark_display_order(session, pet_id).items()
        ),
        soulmark_icons=tuple(
            _load_soulmark_icons(session, pet_id, soulmark_ids).items()
        ),
        special_effects=_load_special_effects(session, pet_id),
    )


def _load_special_effects(
    session: Session, pet_id: int
) -> tuple[PetSpecialEffectView, ...]:
    rows = session.execute(
        text(
            """
            SELECT effect_key, name, description
            FROM pet_special_effect
            WHERE pet_id = :pet_id
            ORDER BY sort_id IS NULL, sort_id, effect_key
            """
        ),
        {"pet_id": pet_id},
    )
    return tuple(
        PetSpecialEffectView(str(key), str(name), description)
        for key, name, description in rows
    )


def _load_soulmark_display_order(session: Session, pet_id: int) -> dict[int, int]:
    try:
        rows = session.execute(
            text(
                """
                SELECT soulmark_id, display_order
                FROM pet_soulmark_display
                WHERE pet_id = :pet_id
                ORDER BY display_order, soulmark_id
                """
            ),
            {"pet_id": pet_id},
        )
    except SQLAlchemyError:
        logger.debug("pet soulmark display facts are unavailable", exc_info=True)
        return {}
    return {int(soulmark_id): int(display_order) for soulmark_id, display_order in rows}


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
