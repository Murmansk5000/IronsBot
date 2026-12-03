# SPDX-License-Identifier: MIT
from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import text
from sqlmodel import Session, create_engine

from ironsbot.integrations.seer_data.pet_display_data import (
    _is_related_note,
    load_pet_derived_display_data,
)
from ironsbot.services.seer.pet_info_views import PetSoulmarkSnapshot
from ironsbot.services.seer.rendering.analyze_description import (
    format_analyze_description,
)
from ironsbot.services.seer.rendering.pet_effect_presentation import (
    assign_special_effect_colors,
)
from ironsbot.services.seer.rendering.pet_info_presentation import (
    _format_soulmark_description,
)

EXPECTED_LIUMANGZHEN_HIGHLIGHT_COUNT = 2

SARMON_PET_ID = 3549
SARMON_STATUS_ID = 188
BASE_SOULMARK_ID = 9
UPGRADED_SOULMARK_ID = 10
SOULMARK_ICON_ID = 32
UPGRADED_ICON_ID = 33


def _create_published_fact_tables(session: Session) -> None:
    session.execute(
        text(
            """
            CREATE TABLE pet_special_effect (
                pet_id INTEGER NOT NULL, effect_key TEXT NOT NULL,
                glossary_id INTEGER, status_id INTEGER, display_in_pet_info INTEGER,
                sort_id INTEGER,
                name TEXT NOT NULL, description TEXT,
                PRIMARY KEY (pet_id, effect_key)
            )
            """
        )
    )
    session.execute(
        text("""
        CREATE TABLE pet_special_effect_icon (
            pet_id INTEGER, effect_key TEXT, icon_kind TEXT, icon_asset_key TEXT,
            status_id INTEGER, variant_value INTEGER
        )
    """)
    )
    session.execute(
        text("""
        CREATE TABLE pet_special_effect_icon_candidate (
            pet_id INTEGER, effect_key TEXT, status_id INTEGER, icon_asset_key TEXT
        )
    """)
    )
    session.execute(
        text(
            """
            CREATE TABLE pet_soulmark_display_addition (
                pet_id INTEGER NOT NULL, display_id INTEGER NOT NULL,
                description TEXT NOT NULL, analyze_description TEXT,
                formatting_adjustment TEXT, intensified INTEGER NOT NULL,
                intensified_to_id INTEGER, is_adv INTEGER NOT NULL,
                pve_effective INTEGER, tags_json TEXT NOT NULL,
                display_order INTEGER NOT NULL, source TEXT NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (pet_id, display_id)
            )
            """
        )
    )
    session.execute(
        text(
            """
            CREATE TABLE pet_special_effect_source (
                pet_id INTEGER NOT NULL, effect_key TEXT NOT NULL,
                source_kind TEXT NOT NULL, source_id INTEGER NOT NULL,
                resolution_rule TEXT NOT NULL, source_detail TEXT
            )
            """
        )
    )
    session.execute(
        text(
            """
            CREATE TABLE pet_soulmark_display (
                pet_id INTEGER NOT NULL, soulmark_id INTEGER NOT NULL,
                display_order INTEGER NOT NULL, display_kind TEXT NOT NULL,
                PRIMARY KEY (pet_id, soulmark_id)
            )
            """
        )
    )
    session.execute(
        text(
            """
            CREATE TABLE soulmark_icon (
                pet_id INTEGER NOT NULL, soulmark_id INTEGER NOT NULL,
                icon_id INTEGER NOT NULL, icon_png BLOB,
                icon_png_available INTEGER NOT NULL, icon_png_content_type TEXT
            )
            """
        )
    )


def test_related_note_flag_requires_explicit_supplemental_provenance() -> None:
    supplemental = {
        "source_kind": "glossary_link",
        "resolution_rule": "profile_glossary_enumeration",
    }
    assert _is_related_note([supplemental])
    assert not _is_related_note([])
    assert not _is_related_note(
        [{"source_kind": "glossary_link", "resolution_rule": "glossary_link"}]
    )
    assert not _is_related_note([supplemental, {"source_kind": "pet_glossary"}])


def test_published_effect_facts_keep_sarmon_links_and_prebuilt_icons() -> None:
    engine = create_engine("sqlite://")
    with Session(engine) as session:
        _create_published_fact_tables(session)
        session.execute(
            text(
                """
                INSERT INTO pet_special_effect VALUES
                (3549, 'glossary:535', 535, NULL, 1, 535, '八方圻', '八方圻说明'),
                (3549, 'glossary:533', 533, 188, 1, 533, '四象门', '四象门说明'),
                (3549, 'glossary:534', 534, NULL, 1, 534, '六芒阵', '六芒阵说明')
                """
            )
        )
        session.execute(
            text("""
            INSERT INTO pet_special_effect_icon VALUES
            (3549, 'glossary:533', 'sign_buff', '188_1', 188, 1),
            (3549, 'glossary:534', 'sign_buff', '188_2', 188, 2),
            (3549, 'glossary:535', 'sign_buff', '188_3', 188, 3)
        """)
        )
        session.execute(
            text(
                """
                INSERT INTO pet_special_effect_source VALUES
                (3549, 'glossary:533', 'skill', 17448, 'highlight_exact', '繁苍解道'),
                (3549, 'glossary:534', 'glossary_link', 533, 'official_link', NULL),
                (3549, 'glossary:535', 'glossary_link', 533, 'official_link', NULL)
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO pet_soulmark_display VALUES
                (3549, 10, 2, 'intensified'), (3549, 9, 1, 'base')
                """
            )
        )
        session.execute(
            text(
                """
                INSERT INTO soulmark_icon VALUES
                (3549, 9, 32, :png, 1, 'image/png'),
                (3549, 10, 33, NULL, 0, 'image/png')
                """
            ),
            {"png": b"published-png"},
        )
        session.commit()
        display = load_pet_derived_display_data(
            session,
            pet_id=SARMON_PET_ID,
            soulmark_ids=(BASE_SOULMARK_ID, UPGRADED_SOULMARK_ID),
        )

    assert [effect.name for effect in display.special_effects] == [
        "四象门",
        "六芒阵",
        "八方圻",
    ]
    assert display.special_effects[0].status_id == SARMON_STATUS_ID
    assert [effect.icon_references for effect in display.special_effects] == [
        (("sign_buff", "188_1"),),
        (("sign_buff", "188_2"),),
        (("sign_buff", "188_3"),),
    ]
    assert display.special_effects[0].sources == ("技能·繁苍解道",)
    assert [effect.effect_key for effect in display.special_effects] == [
        "glossary:533",
        "glossary:534",
        "glossary:535",
    ]
    assert [effect.parent_effect_keys for effect in display.special_effects] == [
        (),
        ("glossary:533",),
        ("glossary:533",),
    ]
    assert display.soulmark_order_by_id == {
        BASE_SOULMARK_ID: 1,
        UPGRADED_SOULMARK_ID: 2,
    }
    assert display.soulmark_display_kind_by_id == {
        BASE_SOULMARK_ID: "base",
        UPGRADED_SOULMARK_ID: "intensified",
    }
    icon = display.soulmark_icon_by_id[BASE_SOULMARK_ID]
    assert (icon.icon_id, icon.png) == (SOULMARK_ICON_ID, b"published-png")
    assert display.soulmark_icon_by_id[UPGRADED_SOULMARK_ID].icon_id == (
        UPGRADED_ICON_ID
    )
    assert display.soulmark_icon_by_id[UPGRADED_SOULMARK_ID].png is None


def test_shared_child_keeps_each_parent_once_without_name_inference() -> None:
    engine = create_engine("sqlite://")
    with Session(engine) as session:
        _create_published_fact_tables(session)
        session.execute(
            text("""
            INSERT INTO pet_special_effect VALUES
            (1, 'a', 10, NULL, 1, 10, 'Same name', 'A'),
            (1, 'b', 20, NULL, 1, 20, 'Same name', 'B'),
            (1, 'child', 30, NULL, 1, 30, 'Child', 'C')
        """)
        )
        session.execute(
            text("""
            INSERT INTO pet_special_effect_source VALUES
            (1, 'child', 'glossary_link', 10, 'glossary_link', NULL),
            (1, 'child', 'glossary_link', 10, 'other_evidence', NULL),
            (1, 'child', 'glossary_link', 20, 'glossary_link', NULL),
            (1, 'child', 'pet_glossary', 30, 'direct_pet_glossary', NULL)
        """)
        )
        display = load_pet_derived_display_data(session, pet_id=1, soulmark_ids=())
    assert [effect.effect_key for effect in display.special_effects] == [
        "a",
        "b",
        "child",
    ]
    assert display.special_effects[-1].effect_key == "child"
    assert display.special_effects[-1].parent_effect_keys == ("a", "b")
    assert "官方关联词条" in display.special_effects[-1].sources


def test_cyclic_parent_facts_preserve_edges_and_ignore_self_links() -> None:
    engine = create_engine("sqlite://")
    with Session(engine) as session:
        _create_published_fact_tables(session)
        session.execute(
            text("""
            INSERT INTO pet_special_effect VALUES
            (1, 'a', 10, NULL, 1, 10, 'A', 'A'),
            (1, 'b', 20, NULL, 1, 20, 'B', 'B')
        """)
        )
        session.execute(
            text("""
            INSERT INTO pet_special_effect_source VALUES
            (1, 'a', 'glossary_link', 20, 'glossary_link', NULL),
            (1, 'b', 'glossary_link', 10, 'glossary_link', NULL),
            (1, 'a', 'glossary_link', 10, 'glossary_link', NULL)
        """)
        )
        display = load_pet_derived_display_data(session, pet_id=1, soulmark_ids=())
    assert [
        (effect.effect_key, effect.parent_effect_keys)
        for effect in display.special_effects
    ] == [("a", ("b",)), ("b", ("a",))]


def test_status_without_published_icon_is_not_used_as_an_asset_key() -> None:
    engine = create_engine("sqlite://")
    with Session(engine) as session:
        _create_published_fact_tables(session)
        session.execute(
            text(
                "INSERT INTO pet_special_effect VALUES "
                "(3549, 'unresolved', 533, 188, 1, 533, '四象门', '说明')"
            )
        )
        session.commit()
        display = load_pet_derived_display_data(
            session,
            pet_id=SARMON_PET_ID,
            soulmark_ids=(),
        )

    assert display.special_effects[0].icon_references == ()
    assert display.special_effects[0].status_id == SARMON_STATUS_ID


def test_effect_colors_reuse_official_highlights_with_default() -> None:
    effects: list[dict[str, Any]] = [
        {"name": "支援"},
        {"name": "蓝色词条"},
        {"name": "无色词条"},
    ]

    assign_special_effect_colors(
        effects,  # type: ignore[arg-type]
        ("[color=#57c975]支援[/color]", "[color=#52a5f2]蓝色词条[/color]"),
    )

    assert [effect["color"] for effect in effects] == [
        "#57c975",
        "#52a5f2",
        "#f35555",
    ]


def test_malformed_published_soulmark_tags_are_not_treated_as_empty() -> None:
    engine = create_engine("sqlite://")
    with Session(engine) as session:
        _create_published_fact_tables(session)
        session.execute(
            text(
                """
                INSERT INTO pet_soulmark_display_addition VALUES
                (3549, 1, '说明', NULL, NULL, 0, NULL, 0, NULL,
                 '{invalid', 1, 'test', 0)
                """
            )
        )
        session.commit()

        with pytest.raises(ValueError):
            load_pet_derived_display_data(
                session,
                pet_id=SARMON_PET_ID,
                soulmark_ids=(),
            )


def test_presentation_formats_plain_mentions_and_unity_soulmark_markup() -> None:
    rendered = format_analyze_description(
        "六芒阵与八方圻，六芒阵再次出现",
        {"六芒阵": "#f35555", "八方圻": "#f35555"},
    )
    assert (
        rendered.count('style="color:#f35555">六芒阵</b>')
        == EXPECTED_LIUMANGZHEN_HIGHLIGHT_COUNT
    )
    assert rendered.count('style="color:#f35555">八方圻</b>') == 1

    soulmark = PetSoulmarkSnapshot(
        id=2,
        desc="plain description",
        analyze_desc=None,
        formatting_adjustment=(
            "<indent=0><sprite=0><indent=16>获得"
            "<color=#FFF779>不破诛罚</color>\r\n"
            "<indent=16><sprite=3><indent=32>并"
            "<color=#64F9FA>恢复</color><b>体力</b>"
        ),
        intensified=False,
        intensified_to_id=None,
        is_adv=False,
        pve_effective=False,
        tags=(),
    )
    description = _format_soulmark_description(soulmark, {})

    assert 'style="color:#FFF779">不破诛罚</b>' in description
    assert 'style="color:#64F9FA">恢复</b>' in description
    assert "<indent=" not in description
    assert "<sprite=" not in description
