# SPDX-License-Identifier: MIT
"""Resolve optional lineup slots from published Seer data."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from seerapi_models import PetORM, PetSkinORM
from sqlmodel import col, select

from ironsbot.extensions.contracts import (
    PlayerLineupPetSnapshot,
    PlayerLineupSlot,
)
from ironsbot.integrations.seer_data.peak_repository import (
    load_peak_master_pool_snapshots,
    load_peak_pool_snapshots,
)
from ironsbot.integrations.seer_data.pet_forms import (
    SKIN_FORM_STRIDE,
    PetFormCatalog,
    load_pet_forms,
)
from ironsbot.integrations.seer_data.skin_image_resolution import (
    load_skin_image_resolutions,
)
from ironsbot.services.seer.peak import active_peak_pool_limits

if TYPE_CHECKING:
    from ironsbot.services.seer.data import SeerDataReader

logger = logging.getLogger(__name__)


class PublishedPlayerLineupEntryResolver:
    """Enrich private lineup slots without exposing ORM records to extensions."""

    def __init__(
        self,
        data: SeerDataReader,
    ) -> None:
        self._data = data

    def resolve(
        self,
        slots: tuple[PlayerLineupSlot, ...],
    ) -> tuple[PlayerLineupPetSnapshot, ...]:
        pet_ids = {slot.pet_id for slot in slots}
        skin_ids = {
            slot.skin_id % SKIN_FORM_STRIDE
            for slot in slots
            if slot.skin_id % SKIN_FORM_STRIDE > 0
        }
        with self._data.query(
            lambda session: (
                load_peak_pool_snapshots(session, expert=False),
                load_peak_master_pool_snapshots(session),
            )
        ) as (pools, master_pools):
            peak_pool_limits = active_peak_pool_limits(pools)
            master_pool_costs = {
                pet.id: pool.count for pool in master_pools for pet in pool.pets
            }
        with (
            self._data.query(load_pet_forms) as forms,
            self._data.query(
                lambda session: load_skin_image_resolutions(session, skin_ids)
            ) as resolved_skin_images,
            self._data.query(
                lambda session: {
                    pet.id: pet
                    for pet in session.exec(
                        select(PetORM).where(col(PetORM.id).in_(pet_ids))
                    )
                }
            ) as pets_by_id,
            self._data.query(
                lambda session: {
                    skin.id: skin
                    for skin in session.exec(
                        select(PetSkinORM).where(col(PetSkinORM.id).in_(skin_ids))
                    )
                }
            ) as skins_by_id,
        ):
            return tuple(
                PlayerLineupPetSnapshot(
                    pet_id=slot.pet_id,
                    level=slot.level,
                    use_flag=slot.use_flag,
                    name=_pet_name(pets_by_id.get(slot.pet_id)),
                    resource_id=(
                        resource_id := _resource_id(
                            slot,
                            pets_by_id.get(slot.pet_id),
                            skins_by_id.get(slot.skin_id % SKIN_FORM_STRIDE),
                            resolved_skin_images.get(slot.skin_id % SKIN_FORM_STRIDE),
                            forms,
                        )
                    ),
                    type_id=_type_id(pets_by_id.get(slot.pet_id)),
                    peak_pool_limit=peak_pool_limits.get(slot.pet_id),
                    master_pool_cost=master_pool_costs.get(slot.pet_id, 0),
                    complete=(
                        (pet := pets_by_id.get(slot.pet_id)) is not None
                        and bool(pet.name.strip())
                        and pet.resource_id > 0
                        and resource_id > 0
                        and _type_id(pet) > 0
                    ),
                    skin_name=_skin_name(
                        slot, skins_by_id.get(slot.skin_id % SKIN_FORM_STRIDE), forms
                    ),
                )
                for slot in slots
            )


def _pet_name(pet: object | None) -> str:
    return str(getattr(pet, "name", "")).strip() or "未知精灵"


def _skin_name(
    slot: PlayerLineupSlot, skin: object | None, forms: PetFormCatalog
) -> str | None:
    if slot.skin_id <= 0 or skin is None:
        return None
    owner = int(getattr(skin, "pet_id", 0) or 0)
    if not forms.shares_skin(slot.pet_id, owner):
        return None
    return str(getattr(skin, "name", "") or "").strip() or None


def _resource_id(
    slot: PlayerLineupSlot,
    pet: object | None,
    skin: object | None,
    resolution: object | None,
    forms: PetFormCatalog,
) -> int:
    base_resource_id = int(getattr(pet, "resource_id", 0) or 0)
    if slot.skin_id % SKIN_FORM_STRIDE == 0:
        return _form_resource(slot, forms, base_resource_id)
    if skin is None:
        _log_unresolved_skin(slot, "skin not found")
        return 0
    skin_pet_id = int(getattr(skin, "pet_id", 0) or 0)
    if not forms.shares_skin(slot.pet_id, skin_pet_id):
        _log_unresolved_skin(slot, f"skin owner mismatch: {skin_pet_id}")
        return 0
    resolved_head_resource_id = int(getattr(resolution, "head_resource_id", 0) or 0)
    if resolved_head_resource_id > 0:
        return _form_resource(slot, forms, resolved_head_resource_id)
    if getattr(resolution, "head_resolution", None) == "unresolved":
        return _form_resource(slot, forms, 0)
    return _form_resource(slot, forms, int(getattr(skin, "resource_id", 0) or 0))


def _form_resource(slot: PlayerLineupSlot, forms: PetFormCatalog, fallback: int) -> int:
    form_index, skin_id = divmod(slot.skin_id, SKIN_FORM_STRIDE)
    resource = forms.resource(slot.pet_id, slot.skin_id)
    if form_index and resource is None:
        _log_unresolved_skin(slot, "form mapping unavailable; using base portrait")
    logger.debug(
        "lineup portrait resolved: pet_id=%s raw_skin_id=%s skin_id=%s "
        "form_index=%s resource_id=%s",
        slot.pet_id,
        slot.skin_id,
        skin_id,
        form_index,
        resource or fallback,
    )
    return resource or fallback


def _log_unresolved_skin(slot: PlayerLineupSlot, reason: str) -> None:
    logger.warning(
        "lineup skin portrait unresolved: stage=resolve_portrait pet_id=%s "
        "skin_id=%s base_skin_id=%s form_index=%s reason=%s",
        slot.pet_id,
        slot.skin_id,
        slot.skin_id % SKIN_FORM_STRIDE,
        slot.skin_id // SKIN_FORM_STRIDE,
        reason,
    )


def _type_id(pet: object | None) -> int:
    return int(getattr(getattr(pet, "type", None), "id", 0) or 0)
