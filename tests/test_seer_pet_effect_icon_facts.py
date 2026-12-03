from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from ironsbot.integrations.seer_data.pet_display_data import (
    _build_effect_views,
    _load_effect_icon_rows,
)

if TYPE_CHECKING:
    from ironsbot.services.seer.pet_info_views import PetEffectIconReference


def test_verified_status_parent_with_independent_provenance() -> None:
    parent: dict[str, object] = {
        "effect_key": "s:222",
        "name": "container",
        "description": None,
        "glossary_id": None,
        "status_id": 222,
        "sort_id": 605,
        "display_in_pet_info": 1,
    }
    child = {
        **parent,
        "effect_key": "g:1",
        "glossary_id": 1,
        "status_id": None,
        "sort_id": None,
    }
    edge = {
        "source_kind": "status_branch_parent",
        "source_id": 222,
        "resolution_rule": "verified_red_branch_member",
    }
    skill = {"source_kind": "skill", "source_id": 1, "resolution_rule": "direct"}
    views = _build_effect_views([parent, child], {"g:1": [edge, skill]}, {})
    assert (views[0].sort_id, views[1].sort_id) == (605, None)
    assert views[0].icon_references == ()
    assert views[1].parent_effect_keys == ("s:222",)
    assert views[1].related_note_only
    assert "技能 1" in views[1].sources
    another_edge = {**edge, "source_id": 223}
    ambiguous = _build_effect_views(
        [parent, child], {"g:1": [edge, another_edge, skill]}, {}
    )
    assert ambiguous[1].parent_effect_keys == ("s:222", "s:223")
    bad_edge = {**edge, "resolution_rule": "unverified"}
    assert not _build_effect_views([parent, child], {"g:1": [bad_edge]}, {})[
        1
    ].related_note_only


def test_branch_order_is_read_only_from_verified_source_detail() -> None:
    row = {
        "effect_key": "g:1",
        "name": "x",
        "description": None,
        "glossary_id": 1,
        "status_id": None,
        "display_in_pet_info": 1,
    }
    edge = {
        "source_kind": "status_branch_parent",
        "source_id": 42,
        "resolution_rule": "verified_red_branch_member",
        "source_detail": '{"variant_value": 3}',
    }
    view = _build_effect_views([row], {"g:1": [edge]}, {})[0]
    assert view.parent_variant_values == (("s:42", 3),)
    for detail in ("{}", '{"variant_value": true}', "invalid"):
        view = _build_effect_views(
            [row], {"g:1": [{**edge, "source_detail": detail}]}, {}
        )[0]
        assert view.parent_variant_values == ()


def test_hidden_verified_parent_is_title_only_and_requires_visible_branch() -> None:
    parent = {
        "effect_key": "s:151",
        "name": "态",
        "description": "hidden text",
        "glossary_id": None,
        "status_id": 151,
        "display_in_pet_info": 0,
    }
    child = {
        **parent,
        "effect_key": "g:478",
        "name": "怀生菩怜态",
        "description": "visible text",
        "glossary_id": 478,
        "status_id": None,
        "display_in_pet_info": 1,
    }
    other = {**child, "effect_key": "g:479", "name": "拒赦怒威态", "glossary_id": 479}
    edge = {
        "source_kind": "status_branch_parent",
        "source_id": 151,
        "resolution_rule": "verified_red_branch_member",
        "source_detail": '{"variant_value":2}',
    }
    hidden_source = {
        "source_kind": "skill",
        "source_id": 9,
        "resolution_rule": "direct",
    }
    views = _build_effect_views(
        [parent, child, other],
        {"s:151": [hidden_source], "g:478": [edge], "g:479": [edge]},
        {"s:151": [("sign_buff", "151")]},
    )
    assert [view.name for view in views] == ["态", "怀生菩怜态", "拒赦怒威态"]
    assert views[0].description is None and views[0].sources == ()
    assert views[0].icon_references == () and views[0].parent_effect_keys == ()
    assert all(view.parent_effect_keys == ("s:151",) for view in views[1:])
    assert [view.name for view in _build_effect_views([parent, child], {}, {})] == [
        "怀生菩怜态"
    ]
    bad = {**edge, "resolution_rule": "unverified"}
    assert len(_build_effect_views([parent, child], {"g:478": [bad]}, {})) == 1
    hidden_child = {**child, "display_in_pet_info": 0}
    assert _build_effect_views([parent, hidden_child], {"g:478": [edge]}, {}) == ()
    glossary_parent = {**parent, "effect_key": "g:151", "glossary_id": 151}
    glossary_edge = {**edge, "source_kind": "glossary_link"}
    assert (
        len(
            _build_effect_views(
                [glossary_parent, child], {"g:478": [glossary_edge]}, {}
            )
        )
        == 1
    )


def test_only_first_available_verified_parent_is_promoted() -> None:
    parent = {
        "effect_key": "s:1",
        "name": "first",
        "description": None,
        "glossary_id": None,
        "status_id": 1,
        "display_in_pet_info": 0,
    }
    second = {**parent, "effect_key": "s:2", "name": "second", "status_id": 2}
    child = {
        **parent,
        "effect_key": "g:3",
        "name": "child",
        "glossary_id": 3,
        "status_id": None,
        "display_in_pet_info": 1,
    }
    edge = {
        "source_kind": "status_branch_parent",
        "source_id": 1,
        "resolution_rule": "verified_red_branch_member",
    }
    views = _build_effect_views(
        [parent, second, child], {"g:3": [edge, {**edge, "source_id": 2}]}, {}
    )
    assert [view.name for view in views] == ["first", "child"]


def test_verified_explicit_parent_key_and_fallback() -> None:
    parent = {
        "effect_key": "g:591",
        "name": "谋死",
        "description": "original",
        "glossary_id": 591,
        "status_id": None,
        "display_in_pet_info": 1,
    }
    hidden = {
        **parent,
        "effect_key": "s:223",
        "glossary_id": None,
        "status_id": 223,
        "display_in_pet_info": 0,
    }
    child = {**parent, "effect_key": "g:592", "name": "branch", "glossary_id": 592}
    edge = {
        "source_kind": "status_branch_parent",
        "source_id": 223,
        "resolution_rule": "verified_red_branch_member",
        "source_detail": '{"parent_effect_key":"g:591","variant_value":2}',
    }
    views = _build_effect_views([parent, hidden, child], {"g:592": [edge]}, {})
    assert [view.effect_key for view in views] == ["g:591", "g:592"]
    assert views[0].description == "original"
    assert views[1].parent_effect_keys == ("g:591",)
    assert views[1].parent_variant_values == (("g:591", 2),)
    for detail in (
        "{}",
        "invalid",
        '{"parent_effect_key":"g:999"}',
        '{"parent_effect_key":"g:591 "}',
        '{"parent_effect_key":591}',
    ):
        result = _build_effect_views(
            [parent, hidden, child], {"g:592": [{**edge, "source_detail": detail}]}, {}
        )
        assert [view.effect_key for view in result] == ["g:591", "s:223", "g:592"]
        assert result[-1].parent_effect_keys == ("s:223",)
        assert result[1].description is None
    untrusted = {**edge, "resolution_rule": "unverified"}
    assert (
        _build_effect_views([parent, hidden, child], {"g:592": [untrusted]}, {})[
            -1
        ].parent_effect_keys
        == ()
    )


def test_icon_rows_sort_numerically_and_do_not_guess_missing_refs() -> None:
    engine = create_engine("sqlite://")
    with Session(engine) as session:
        session.execute(
            text("""
            CREATE TABLE pet_special_effect_icon_candidate (
                pet_id INTEGER, effect_key TEXT, status_id INTEGER, icon_asset_key TEXT
            )
        """)
        )
        session.execute(
            text("""
            INSERT INTO pet_special_effect_icon_candidate VALUES
            (1, 'g:2', 20, '20'), (1, 'g:2', 3, '3'),
            (1, 'g:2', 1, NULL), (2, 'g:2', 2, '2')
        """)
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
            INSERT INTO pet_special_effect_icon VALUES
              (1, 'g:1', 'abnormal', '4', NULL, NULL),
              (1, 'g:1', 'sign_buff', '20', 20, NULL),
              (1, 'g:1', 'sign_buff', '3_10', 3, 10),
              (1, 'g:1', 'sign_buff', '3_2', 3, 2),
              (2, 'g:1', 'sign_buff', '1', 1, NULL)
        """)
        )
        icon_rows = _load_effect_icon_rows(session, 1)
    row = {
        "effect_key": "g:1",
        "name": "Known",
        "description": None,
        "glossary_id": 1,
        "status_id": None,
        "display_in_pet_info": 1,
    }
    views = _build_effect_views(
        [
            row,
            {**row, "effect_key": "s:7", "status_id": 7},
            {**row, "effect_key": "g:2"},
            {**row, "display_in_pet_info": 0},
        ],
        {},
        icon_rows,
    )
    assert [view.icon_references for view in views] == [
        (
            ("sign_buff", "3_2"),
            ("sign_buff", "3_10"),
            ("sign_buff", "20"),
            ("abnormal", "4"),
        ),
        (),
        (("sign_buff", "3"), ("sign_buff", "20")),
    ]
    assert views[-1].status_id is None


def test_effect_panel_provenance_can_coexist_with_multiple_icons() -> None:
    references: list[PetEffectIconReference] = [
        ("sign_buff", "137"),
        ("abnormal", "39"),
    ]
    facts = _build_effect_views(
        [
            {
                "effect_key": "s:137",
                "name": "英雄之诫",
                "description": "效果说明",
                "glossary_id": None,
                "status_id": 137,
                "display_in_pet_info": 1,
            }
        ],
        {"s:137": [{"source_kind": "pet_effect_panel", "source_id": 1152}]},
        {"s:137": references},
    )
    assert facts[0].icon_references == tuple(references)
    assert facts[0].sources == ("客户端效果面板",)


@pytest.mark.parametrize(
    ("source_kind", "label"),
    [
        ("client_status_display", "客户端条件显示"),
        ("client_status_variant", "客户端状态分支"),
    ],
)
def test_client_status_source_is_not_labelled_as_skill_or_ownership(
    source_kind: str, label: str
) -> None:
    facts = _build_effect_views(
        [
            {
                "effect_key": "s:161",
                "name": "群芳加护",
                "description": "效果说明",
                "glossary_id": None,
                "status_id": 161,
                "display_in_pet_info": 1,
            }
        ],
        {"s:161": [{"source_kind": source_kind, "source_id": 161}]},
        {},
    )
    assert facts[0].sources == (label,)


@pytest.mark.parametrize("flag", [False, 0, True, 1])
def test_producer_visibility_filters_before_icon_views(flag: object) -> None:
    row: dict[str, object] = {
        "effect_key": "s:999",
        "name": "arbitrary container",
        "description": None,
        "glossary_id": None,
        "status_id": 999,
        "display_in_pet_info": flag,
    }
    child = {
        **row,
        "effect_key": "g:2",
        "name": "actual form",
        "glossary_id": 2,
        "status_id": None,
        "display_in_pet_info": 1,
    }
    views = _build_effect_views([row, child], {}, {"g:2": [("sign_buff", "999")]})
    assert [v.name for v in views] == (
        ["actual form"]
        if flag in (False, 0)
        else ["arbitrary container", "actual form"]
    )
    assert views[-1].icon_references == (("sign_buff", "999"),)


@pytest.mark.parametrize("flag", [None, "0", "false", 2, -1])
def test_malformed_present_visibility_is_not_silently_interpreted(flag: object) -> None:
    with pytest.raises(ValueError, match="display_in_pet_info"):
        _build_effect_views([{"display_in_pet_info": flag}], {}, {})
