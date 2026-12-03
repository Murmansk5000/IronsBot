# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure presentation helpers for already-resolved pet special effects."""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

from .analyze_description import parse_official_description

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .custom_pet_models import SpecialEffectDict

DEFAULT_EFFECT_COLOR = "#f35555"
_LIST_SEPARATOR = re.compile(r"[/、，,；;]")


def assign_special_effect_colors(
    effects: list[SpecialEffectDict],
    rich_texts: Iterable[str],
) -> None:
    """Reuse the first official rich-text color for each resolved effect.

    The repository supplies all source text before this function runs, keeping
    presentation independent of ORM objects and lazy relationships.
    """
    name_counts = Counter(effect["name"] for effect in effects)
    colors_by_effect: dict[int, str] = {}
    colors_by_id: dict[int, str] = {}
    if name_counts:
        for description in rich_texts:
            for segment in parse_official_description(
                description, merge_segments=False
            ).segments:
                if not segment.colors:
                    continue
                text = segment.text.strip()
                terms = (
                    {text}
                    if segment.id is not None or text in name_counts
                    else {part.strip() for part in _LIST_SEPARATOR.split(text)}
                )
                matches = [
                    index
                    for index, effect in enumerate(effects)
                    if effect["name"] in terms
                    and (
                        effect.get("glossary_id") == segment.id
                        if segment.id is not None
                        else name_counts[effect["name"]] == 1
                    )
                ]
                if segment.id is None or len(matches) == 1:
                    for index in matches:
                        colors = (
                            colors_by_effect if segment.id is None else colors_by_id
                        )
                        colors.setdefault(index, segment.colors[-1])

    for index, effect in enumerate(effects):
        effect["color"] = colors_by_id.get(
            index, colors_by_effect.get(index, DEFAULT_EFFECT_COLOR)
        )
