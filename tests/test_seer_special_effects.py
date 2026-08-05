# SPDX-License-Identifier: MIT
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from jinja2 import Environment, FileSystemLoader

from ironsbot.services.seer.render_paths import (
    CUSTOM_PET_INFO_TEMPLATE_PATH,
    SHARED_TEMPLATE_PATH,
)
from ironsbot.services.seer.rendering.custom_pet_info import (
    _extract_soulmark,
    _format_analyze_desc,
)
EXPECTED_SOULMARK_COUNT = 2
REPEATED_EFFECT_COUNT = 2


def _template() -> Any:
    environment = Environment(
        loader=FileSystemLoader([CUSTOM_PET_INFO_TEMPLATE_PATH, SHARED_TEMPLATE_PATH])
    )
    return environment.get_template("template.html.j2")


def _template_context(**overrides: Any) -> dict[str, Any]:
    context: dict[str, Any] = {
        "pet_name": "test-pet",
        "pet_id": 1,
        "pet_gender_id": 0,
        "pet_gender_icon": "gender.png",
        "pet_type_id": 1,
        "pet_type_name": "test-type",
        "pet_head_img": "head.png",
        "pet_body_img": "body.png",
        "type_icons": {1: "type.png", "prop": "prop.png"},
        "pet_introduction": "",
        "stats": {
            "atk": 1,
            "def_": 1,
            "sp_atk": 1,
            "sp_def": 1,
            "spd": 1,
            "hp": 1,
            "total": 6,
        },
        "advance_stats": None,
        "base_soulmarks": [],
        "upgraded_soulmarks": [],
        "pet_partner": None,
        "skill_marks": [],
        "fifth_skills": [],
        "advanced_skills": [],
        "special_skills": [],
        "level_skills": [],
    }
    context.update(overrides)
    return context


def _soulmark(description: str, *, intensified: bool) -> dict[str, Any]:
    return {
        "id": 1,
        "desc": description,
        "intensified": intensified,
        "intensified_to_id": None,
        "is_adv": False,
        "pve_effective": None,
        "tags": [],
        "icon_id": None,
        "icon_asset_url": None,
        "icon": None,
    }


def test_plain_effect_mentions_are_highlighted_every_time() -> None:
    rendered = _format_analyze_desc(
        "六芒阵与八方圻，六芒阵再次出现",
        {"六芒阵": "#f35555", "八方圻": "#f35555"},
    )

    assert rendered.count('style="color:#f35555">六芒阵</b>') == REPEATED_EFFECT_COUNT
    assert rendered.count('style="color:#f35555">八方圻</b>') == 1


def test_soulmark_does_not_repeat_glossary_descriptions() -> None:
    soulmark = SimpleNamespace(
        id=1,
        analyze_desc="[color=#f35555]direct-effect[/color]",
        desc="direct-effect",
        intensified=False,
        intensified_to_id=None,
        is_adv=False,
        pve_effective=False,
        tag=[],
    )

    rendered = _extract_soulmark([cast("Any", soulmark)])

    assert "glossaries" not in rendered[0]


def test_soulmark_formatting_description_keeps_official_yellow() -> None:
    soulmark = SimpleNamespace(
        id=1,
        analyze_desc="",
        desc="plain description",
        desc_formatting_adjustment=(
            "<indent=0><sprite=0><indent=16>获得"
            "<color=#FFF779>不破诛罚</color>\r\n"
            "<indent=16><sprite=3><indent=32>并"
            "<color=#64F9FA>恢复</color><b>体力</b>"
        ),
        intensified=False,
        intensified_to_id=None,
        is_adv=False,
        pve_effective=False,
        tag=[],
    )

    rendered = _extract_soulmark([cast("Any", soulmark)])

    assert 'style="color:#FFF779">不破诛罚</b>' in rendered[0]["desc"]
    assert 'style="color:#64F9FA">恢复</b>' in rendered[0]["desc"]
    assert "<indent=" not in rendered[0]["desc"]
    assert "<sprite=" not in rendered[0]["desc"]
    assert "<b>" not in rendered[0]["desc"]


def test_soulmark_prefers_analyze_description_over_long_formatting() -> None:
    soulmark = SimpleNamespace(
        id=1,
        analyze_desc="[color=#f35555]短版机制[/color]",
        desc="plain description",
        desc_formatting_adjustment=(
            "<indent=0><sprite=0><indent=16><color=#FFF779>很长的U端机制</color>"
        ),
        intensified=False,
        intensified_to_id=None,
        is_adv=False,
        pve_effective=False,
        tag=[],
    )

    rendered = _extract_soulmark([cast("Any", soulmark)])

    assert "短版机制" in rendered[0]["desc"]
    assert "很长的U端机制" not in rendered[0]["desc"]


def test_partner_upgrade_template_places_partner_header_once() -> None:
    html = _template().render(
        **_template_context(
            base_soulmarks=[_soulmark("base", intensified=False)],
            upgraded_soulmarks=[_soulmark("upgraded", intensified=True)],
            pet_partner={
                "name": "partner-upgrade",
                "cost_item": {
                    "id": 1,
                    "name": "contract-item",
                    "quantity": 8,
                    "icon": None,
                    "prices": [],
                },
                "skill": {
                    "id": 2,
                    "name": "partner-skill",
                    "activation_item": {
                        "id": 3,
                        "name": "skill-item",
                        "quantity": 1,
                        "icon": None,
                        "prices": [],
                    },
                },
            },
        )
    )

    assert html.count('class="sm-item"') == EXPECTED_SOULMARK_COUNT
    assert html.count('class="sm-upgrade-title"') == 1
    assert html.index("base") < html.index("partner-upgrade") < html.index("upgraded")
    assert "contract-item" in html
    assert "skill-item" in html
