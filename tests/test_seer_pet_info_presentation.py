# SPDX-License-Identifier: MIT
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

import pytest
from jinja2 import Environment, FileSystemLoader

from ironsbot.services.seer.pet_info_views import (
    PetCoreSnapshot,
    PetDerivedDisplayData,
    PetInfoAssets,
    PetInfoSnapshot,
    PetItemPriceSnapshot,
    PetItemSnapshot,
    PetPartnerSnapshot,
    PetSkillEffectSnapshot,
    PetSkillSnapshot,
    PetSoulmarkDisplayAddition,
    PetSoulmarkSnapshot,
    PetSpecialEffectView,
    PetStatsSnapshot,
)
from ironsbot.services.seer.render_paths import (
    CUSTOM_PET_INFO_TEMPLATE_PATH,
    SHARED_TEMPLATE_PATH,
)
from ironsbot.services.seer.rendering.pet_info_presentation import present_pet_info
from ironsbot.services.seer.rendering.pet_info_renderer import render_pet_info_document

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ironsbot.services.seer.pet_info_views import PetEffectIconReference
    from ironsbot.services.seer.rendering import TemplatePath
    from ironsbot.services.seer.rendering.custom_pet_models import SpecialEffectDict

EXPECTED_RENDER_WIDTH = 1200


@pytest.mark.parametrize("height,weight", [(None, None), (0.0, 0.0), (12.5, 20.0)])
def test_encyclopedia_metadata_follows_introduction(
    height: float | None, weight: float | None
) -> None:
    snapshot = _snapshot()
    name = "很长的精灵名称" * 12
    snapshot = replace(
        snapshot,
        pet=replace(
            snapshot.pet, name=name, height=height, weight=weight, food="  能量果  "
        ),
    )
    document = present_pet_info(snapshot, _assets())
    assert document.templates["pet_height"] == (
        "未知" if height is None else f"{height:g} cm"
    )
    assert document.templates["pet_weight"] == (
        "未知" if weight is None else f"{weight:g} kg"
    )
    environment = Environment(
        loader=FileSystemLoader([CUSTOM_PET_INFO_TEMPLATE_PATH, SHARED_TEMPLATE_PATH])
    )
    rendered = environment.get_template(document.template_name).render(
        document.templates
    )
    assert name in rendered
    assert "喜爱食物：能量果" in rendered
    header = rendered.split('<table class="pet-info-header">', 1)[1].split(
        "</table>", 1
    )[0]
    assert "身高：" not in header and "体重：" not in header
    assert "喜爱食物" not in header
    intro = rendered.split('<div class="intro-meta">', 1)[1].split("</div>", 1)[0]
    assert "身高：" in intro and "体重：" in intro
    assert "喜爱食物：能量果" in intro
    assert "letter-spacing: 0" in rendered
    assert "overflow-wrap: anywhere" in rendered
    assert "scaleX" not in rendered
    assert document.templates["pet_body_img"] == "data:image/png;base64,Ym9keQ=="


@pytest.mark.parametrize("food", [None, "", "  "])
def test_empty_food_does_not_create_introduction(food: str | None) -> None:
    snapshot = _snapshot()
    document = present_pet_info(
        replace(snapshot, pet=replace(snapshot.pet, introduction="", food=food)),
        _assets(),
    )
    environment = Environment(
        loader=FileSystemLoader([CUSTOM_PET_INFO_TEMPLATE_PATH, SHARED_TEMPLATE_PATH])
    )
    rendered = environment.get_template(document.template_name).render(
        document.templates
    )
    assert "喜爱食物" not in rendered
    assert '<div class="sec-title">介绍</div>' not in rendered


@pytest.mark.parametrize("source", ["analyze_desc", "desc", "formatting_adjustment"])
def test_soulmark_boss_validity_is_per_line(source: str) -> None:
    snapshot = _snapshot()
    description = (
        "[sprite name=dot1][color=#f35555]有效段[/color]|"
        "[sprite name=dot4]无效段|[sprite name=dot1]已写（boss无效）|"
        "普通段|[sprite name=dot2]其他标记|[sprite name=dot1]"
    )
    soulmark = replace(snapshot.soulmarks[0], desc="", pve_effective=True)
    soulmark = replace(soulmark, **{source: description})
    document = present_pet_info(replace(snapshot, soulmarks=(soulmark,)), _assets())
    soulmarks = cast("tuple[dict[str, Any], ...]", document.templates["soulmarks"])
    lines = soulmarks[0]["desc"].split("<br>")
    assert lines == [
        '<b style="color:#f35555">有效段</b>（BOSS有效）',
        "无效段（BOSS无效）",
        "已写（boss无效）",
        "普通段",
        "其他标记",
        "",
    ]


def _snapshot(*, partner: PetPartnerSnapshot | None = None) -> PetInfoSnapshot:
    item = PetItemSnapshot(
        id=100,
        name="激活道具",
        quantity=1,
        prices=(PetItemPriceSnapshot("商店", "激活道具", 1, 200, "赛尔豆", 20, None),),
    )
    skill = PetSkillSnapshot(
        id=1,
        name="测试技能",
        type_id=1,
        type_name="普通",
        category_id=3,
        category_name="属性",
        power=0,
        max_pp=5,
        accuracy=100,
        crit_rate=None,
        priority=0,
        must_hit=True,
        info="[color=#57c975]支援[/color]",
        learning_level=1,
        is_special=False,
        is_advanced=False,
        is_fifth=False,
        effects=(PetSkillEffectSnapshot(1, "支援效果", None),),
        friend_effects=(),
        activation_item_id=item.id,
        hide_effect_description=None,
    )
    return PetInfoSnapshot(
        pet=PetCoreSnapshot(1, "测试精灵", 1001, 0, 1, "普通", "介绍"),
        base_stats=PetStatsSnapshot(1, 2, 3, 4, 5, 6),
        advance_stats=None,
        skills=(skill,),
        soulmarks=(
            PetSoulmarkSnapshot(
                id=20,
                desc="强化魂印",
                analyze_desc=None,
                formatting_adjustment=None,
                intensified=True,
                intensified_to_id=None,
                is_adv=False,
                pve_effective=None,
                tags=(),
            ),
            PetSoulmarkSnapshot(
                id=10,
                desc="基础魂印",
                analyze_desc=None,
                formatting_adjustment=None,
                intensified=False,
                intensified_to_id=20,
                is_adv=False,
                pve_effective=None,
                tags=(),
            ),
        ),
        activation_items=(item,),
        partner=partner,
        skill_mintmarks=(),
        display=PetDerivedDisplayData((), ((10, 1), (20, 2)), ()),
        rich_texts=(skill.info or "",),
    )


def _assets() -> PetInfoAssets:
    return PetInfoAssets(
        gender_icon=b"gender",
        pet_head=b"head",
        pet_body=b"body",
        type_icons=((1, b"type"), ("prop", b"prop")),
        mintmark_icons=(),
        item_icons=((100, b"item"), (200, b"currency")),
        special_effect_icons=(),
    )


def test_published_variant_icon_overrides_parent_without_adding_effects() -> None:
    snapshot = _snapshot()
    snapshot = replace(
        snapshot,
        display=replace(
            snapshot.display,
            special_effects=(
                PetSpecialEffectView(
                    "冥妖之悼", "第一条", 544, None, (), (("sign_buff", "191_1"),)
                ),
                PetSpecialEffectView(
                    "幽迹之秘", "第二条", 545, None, (), (("sign_buff", "191_2"),)
                ),
            ),
        ),
    )
    assets = replace(
        _assets(),
        special_effect_icons=(
            (("sign_buff", "191_1"), b"first"),
            (("sign_buff", "191_2"), b"second"),
        ),
    )

    effects = cast(
        "tuple[dict[str, Any], ...]",
        present_pet_info(snapshot, assets).templates["special_effects"],
    )

    assert [effect["name"] for effect in effects] == ["冥妖之悼", "幽迹之秘"]
    assert [effect["icons"] for effect in effects] == [
        ("data:image/png;base64,Zmlyc3Q=",),
        ("data:image/png;base64,c2Vjb25k",),
    ]


def test_icon_kinds_with_same_key_stay_separate() -> None:
    snapshot = _snapshot()
    snapshot = replace(
        snapshot,
        display=replace(
            snapshot.display,
            special_effects=(
                PetSpecialEffectView(
                    "词条", "说明", 1, None, (), (("abnormal", "137"),)
                ),
                PetSpecialEffectView(
                    "状态",
                    "说明",
                    None,
                    137,
                    ("客户端效果面板",),
                    (("sign_buff", "137"),),
                ),
                PetSpecialEffectView("待确认", "保留文字", None, 137, ()),
            ),
        ),
    )
    assets = replace(
        _assets(),
        special_effect_icons=(
            (("abnormal", "137"), b"glossary"),
            (("sign_buff", "137"), b"status"),
        ),
    )
    context = present_pet_info(snapshot, assets).templates
    effects = cast("tuple[dict[str, Any], ...]", context["special_effects"])
    assert {effect["name"]: effect["icons"] for effect in effects} == {
        "词条": ("data:image/png;base64,Z2xvc3Nhcnk=",),
        "状态": ("data:image/png;base64,c3RhdHVz",),
        "待确认": (),
    }
    assert next(effect["desc"] for effect in effects if effect["name"] == "待确认") == (
        "保留文字"
    )
    environment = Environment(
        loader=FileSystemLoader([CUSTOM_PET_INFO_TEMPLATE_PATH, SHARED_TEMPLATE_PATH])
    )
    html = environment.get_template("template.html.j2").render(**context)
    assert '<div class="sec-title">专属效果</div>' in html
    assert "客户端效果面板" not in html


def test_flat_effect_list_keeps_shared_children_and_cycles_once() -> None:
    snapshot = _snapshot()
    facts = (
        PetSpecialEffectView("Parent", "P", 1, None, (), effect_key="p"),
        PetSpecialEffectView(
            "Child",
            "C",
            2,
            None,
            ("官方关联词条",),
            effect_key="c",
            parent_effect_keys=("p", "loop"),
        ),
        PetSpecialEffectView(
            "Loop",
            "L",
            3,
            None,
            (),
            effect_key="loop",
            parent_effect_keys=("c",),
        ),
    )
    snapshot = replace(
        snapshot, display=replace(snapshot.display, special_effects=facts)
    )
    environment = Environment(
        loader=FileSystemLoader([CUSTOM_PET_INFO_TEMPLATE_PATH, SHARED_TEMPLATE_PATH])
    )
    html = environment.get_template("template.html.j2").render(
        **present_pet_info(snapshot, _assets()).templates
    )
    assert "直接效果" not in html
    assert "关联说明" not in html
    assert "关联：" not in html
    effect_section = html.split('<div class="sec-title">专属效果</div>', 1)[1]
    for name in ("Parent", "Child", "Loop"):
        assert html.count(f">{name}</span>") == 1
        assert f">{name}</span>" in effect_section


def test_main_effects_sort_stably_by_sort_id_within_existing_groups() -> None:
    snapshot = _snapshot()
    parent = PetSpecialEffectView(
        "Parent", None, 80, 234, (), effect_key="p", sort_id=605
    )
    related = replace(parent, effect_key="", parent_effect_keys=("p",))
    facts = (
        replace(related, name="Related without ID", sort_id=None, glossary_id=1),
        replace(parent, name="Direct without ID A", sort_id=None, effect_key=""),
        replace(related, name="Related 20", status_id=2, sort_id=20),
        replace(parent, name="Branch Z", sort_id=606, effect_key=""),
        parent,
        replace(parent, name="Branch A", status_id=None, sort_id=606, effect_key=""),
        replace(parent, name="First", status_id=None, sort_id=57, effect_key=""),
        replace(
            parent,
            name="Direct without ID B",
            status_id=None,
            sort_id=None,
            glossary_id=2,
            effect_key="",
        ),
        replace(related, name="Related 2", status_id=20, sort_id=2),
    )
    snapshot = replace(
        snapshot, display=replace(snapshot.display, special_effects=facts)
    )
    document = present_pet_info(snapshot, _assets())
    environment = Environment(
        loader=FileSystemLoader([CUSTOM_PET_INFO_TEMPLATE_PATH, SHARED_TEMPLATE_PATH])
    )
    html = environment.get_template(document.template_name).render(document.templates)
    expected = (
        "First",
        "Parent",
        "Branch Z",
        "Branch A",
        "Direct without ID A",
        "Direct without ID B",
        "Related 2",
        "Related 20",
        "Related without ID",
    )
    positions = [html.index(f">{label}</") for label in expected]
    assert positions == sorted(positions)


def test_multiple_icons_deduplicate_by_reference_and_keep_known_sources() -> None:
    snapshot = _snapshot()
    icons: tuple[PetEffectIconReference, ...] = (
        ("sign_buff", "2"),
        ("sign_buff", "4"),
        ("sign_buff", "9"),
        ("sign_buff", "11"),
    )
    fact = PetSpecialEffectView(
        "First",
        "Description",
        None,
        None,
        ("客户端效果面板", "魂印状态1", "魂印状态2", "技能·技能甲", "技能 7"),
        icon_references=(*icons, icons[0]),
    )
    snapshot = replace(
        snapshot,
        display=replace(
            snapshot.display,
            special_effects=(fact, replace(fact, name="Second", sources=())),
        ),
    )
    assets = replace(
        _assets(),
        special_effect_icons=((icons[0], b"a"), (icons[2], b"a"), (icons[3], b"b")),
    )
    context = present_pet_info(snapshot, assets).templates
    effects = cast("tuple[dict[str, Any], ...]", context["special_effects"])
    assert [effect["icons"] for effect in effects] == [
        (
            "data:image/png;base64,YQ==",
            "data:image/png;base64,YQ==",
            "data:image/png;base64,Yg==",
        ),
    ] * 2
    assert [effect["sources"] for effect in effects] == [["魂印", "技能：技能甲"], []]
    environment = Environment(
        loader=FileSystemLoader([CUSTOM_PET_INFO_TEMPLATE_PATH, SHARED_TEMPLATE_PATH])
    )
    html = environment.get_template("template.html.j2").render(context)
    assert html.count('<div class="special-effect-icons">') == len(effects)
    assert html.count('<img class="special-effect-icon"') == sum(
        len(effect["icons"]) for effect in effects
    )
    assert html.count('class="special-effect-sources"') == 1


@pytest.mark.parametrize(
    ("parent_keys", "note_only", "nested"),
    [
        (("g:1",), True, True),
        (("g:404",), True, False),
        (("g:1", "g:3"), True, True),
        (("g:1",), False, False),
        (("g:2",), True, False),
    ],
)
def test_related_effects_render_once_inside_a_visible_independent_parent(
    parent_keys: tuple[str, ...], *, note_only: bool, nested: bool
) -> None:
    snapshot = _snapshot()
    long_description = "用于检查报告中长篇相关效果说明能够换行" * 30
    effects = (
        PetSpecialEffectView(
            "主效果", "主说明", 1, 100, (), (("sign_buff", "100"),), effect_key="g:1"
        ),
        PetSpecialEffectView(
            "补充条目",
            long_description,
            2,
            None,
            (),
            (("abnormal", "2"),),
            effect_key="g:2",
            parent_effect_keys=parent_keys,
            related_note_only=note_only,
        ),
        PetSpecialEffectView("另一效果", None, 3, None, (), effect_key="g:3"),
    )
    snapshot = replace(
        snapshot, display=replace(snapshot.display, special_effects=effects)
    )
    assets = replace(
        _assets(),
        special_effect_icons=(
            (("sign_buff", "100"), b"main"),
            (("abnormal", "2"), b"child"),
        ),
    )
    context = present_pet_info(snapshot, assets).templates
    environment = Environment(
        loader=FileSystemLoader([CUSTOM_PET_INFO_TEMPLATE_PATH, SHARED_TEMPLATE_PATH])
    )
    html = environment.get_template("template.html.j2").render(context)
    assert html.count("补充条目") == html.count(long_description) == 1
    assert html.count('<div class="special-effect">') == (2 if nested else 3)
    assert ('<div class="related-effects has-icons">' in html) is nested
    assert (
        '<img class="related-effect-icon" src="data:image/png;base64,Y2hpbGQ="' in html
    ) is nested
    if nested:
        parent = html.split('<div class="special-effect">', 1)[1].split(
            '<div class="special-effect">', 1
        )[0]
        assert (
            parent.index("主说明") < parent.index("相关效果") < parent.index("补充条目")
        )
        assert "overflow-wrap: anywhere" in html


def test_branch_order_and_missing_parent_keep_each_fact_once() -> None:
    snapshot = _snapshot()
    parent = PetSpecialEffectView(
        "State", None, None, 20, (), effect_key="s:20", sort_id=100
    )
    first = replace(parent, name="First", effect_key="first", sort_id=1)
    late = PetSpecialEffectView(
        "Same",
        "Late",
        1,
        None,
        (),
        effect_key="g:1",
        parent_effect_keys=("s:missing", "s:20"),
        related_note_only=True,
        parent_variant_values=(("s:20", 3),),
        sort_id=1,
    )
    early = replace(
        late,
        effect_key="g:2",
        description="Early",
        parent_variant_values=(("s:20", 1),),
        sort_id=2,
    )
    orphan = replace(
        late, effect_key="g:3", description="Orphan", parent_effect_keys=("s:hidden",)
    )
    snapshot = replace(
        snapshot,
        display=replace(
            snapshot.display, special_effects=(parent, late, early, orphan, first)
        ),
    )
    context = present_pet_info(snapshot, _assets()).templates
    effects = cast("tuple[SpecialEffectDict, ...]", context["special_effects"])
    assert effects[0]["name"] == "First"
    grouped = next(effect for effect in effects if effect["name"] == "State")
    assert grouped["desc"] is None
    assert "related_effects" in grouped
    assert [item["desc"] for item in grouped["related_effects"]] == ["Early", "Late"]
    assert sum(effect["desc"] == "Orphan" for effect in effects) == 1
    environment = Environment(
        loader=FileSystemLoader([CUSTOM_PET_INFO_TEMPLATE_PATH, SHARED_TEMPLATE_PATH])
    )
    html = environment.get_template("template.html.j2").render(context)
    assert html.count("Early") == html.count("Late") == html.count("Orphan") == 1
    assert '<div class="related-effects has-icons">' not in html
    assert '<div class="related-effect-icons">' not in html


def test_related_icons_are_left_of_bar_and_sorted_without_changing_main_icon() -> None:
    snapshot = _snapshot()
    effects = (
        PetSpecialEffectView(
            "Parent", "Main", 1, 50, (), (("sign_buff", "50"),), effect_key="g:1"
        ),
        PetSpecialEffectView(
            "No icon",
            "Text",
            2,
            None,
            (),
            (("abnormal", "missing"),),
            effect_key="g:2",
            parent_effect_keys=("g:1",),
            related_note_only=True,
        ),
        PetSpecialEffectView(
            "Later",
            "Text",
            3,
            20,
            (),
            (("abnormal", "3"),),
            effect_key="g:3",
            parent_effect_keys=("g:1",),
            related_note_only=True,
        ),
        PetSpecialEffectView(
            "Earlier",
            "Text",
            4,
            10,
            (),
            (("abnormal", "4"),),
            effect_key="g:4",
            parent_effect_keys=("g:1",),
            related_note_only=True,
        ),
    )
    snapshot = replace(
        snapshot, display=replace(snapshot.display, special_effects=effects)
    )
    assets = replace(
        _assets(),
        special_effect_icons=(
            (("sign_buff", "50"), b"main"),
            (("abnormal", "3"), b"later"),
            (("abnormal", "4"), b"earlier"),
        ),
    )
    context = present_pet_info(snapshot, assets).templates
    parent = cast("tuple[SpecialEffectDict, ...]", context["special_effects"])[0]
    assert parent["icons"] == ("data:image/png;base64,bWFpbg==",)
    assert "related_effects" in parent
    children = parent["related_effects"]
    assert [child["name"] for child in children] == [
        "Earlier",
        "Later",
        "No icon",
    ]
    assert children[-1]["icons"] == ()
    environment = Environment(
        loader=FileSystemLoader([CUSTOM_PET_INFO_TEMPLATE_PATH, SHARED_TEMPLATE_PATH])
    )
    html = environment.get_template("template.html.j2").render(context)
    assert html.count('class="special-effect-icon"') == 1
    assert html.count('class="related-effect-icon"') == len(effects) - 2
    assert (
        ".related-effect-icon {\n            display: block;\n"
        "            width: 24px;\n            height: 24px;" in html
    )
    assert ".related-effects.has-icons::before {\n            left: 32px;" in html
    assert ".related-effect-name {\n            font-size: 17px;" in html
    related_css = html.split(".related-effect {", 1)[1].split("}", 1)[0]
    assert "display: flex;" in related_css
    assert "display: grid;" not in related_css
    assert ".related-effect-icons {\n            flex: 0 0 24px;" in html
    assert "font-size: 15.5px;" in html
    assert "font-size: 14px;" in html
    row = html.split('<div class="related-effect">', 1)[1]
    assert row.index('class="related-effect-icons"') < row.index(
        'class="related-effect-body"'
    )
    assert html.index("Earlier") < html.index("Later") < html.index("No icon")
    text_assets = replace(
        assets, special_effect_icons=((("sign_buff", "50"), b"main"),)
    )
    text_html = environment.get_template("template.html.j2").render(
        present_pet_info(snapshot, text_assets).templates
    )
    assert '<div class="related-effects">' in text_html
    assert '<div class="related-effect-icons">' not in text_html


def test_presenter_builds_template_document_from_detached_values() -> None:
    document = present_pet_info(_snapshot(), _assets())

    templates = cast("Mapping[str, Any]", document.templates)
    assert templates["pet_name"] == "测试精灵"
    assert templates["stats"] == {
        "atk": 1,
        "def_": 2,
        "sp_atk": 3,
        "sp_def": 4,
        "spd": 5,
        "hp": 6,
        "total": 21,
    }
    assert [value["id"] for value in templates["soulmarks"]] == [10, 20]
    assert [value["id"] for value in templates["base_soulmarks"]] == [10]
    assert [value["id"] for value in templates["upgraded_soulmarks"]] == [20]
    skill = templates["level_skills"][0]
    assert skill["accuracy"] == "必中"
    assert skill["activation_item"]["icon"].startswith("data:image/png;base64,")


def test_presenter_uses_published_partner_upgrade_kind_for_partitioning() -> None:
    partner = PetPartnerSnapshot(
        group_id=1,
        name="测试羁绊",
        cost_item=PetItemSnapshot(300, "契约徽章", 8),
        before_description="基础魂印",
        after_description="强化魂印",
        skill=None,
    )

    snapshot = _snapshot(partner=partner)
    soulmarks = (
        replace(snapshot.soulmarks[0], intensified=False),
        replace(snapshot.soulmarks[1], intensified=False),
    )
    document = present_pet_info(
        replace(
            snapshot,
            soulmarks=soulmarks,
            display=PetDerivedDisplayData(
                snapshot.display.special_effects,
                snapshot.display.soulmark_display_order,
                snapshot.display.soulmark_icons,
                snapshot.display.soulmark_display_additions,
                ((20, "partner_upgrade"),),
            ),
        ),
        _assets(),
    )
    templates = cast("Mapping[str, Any]", document.templates)

    assert templates["pet_partner"]["name"] == "测试羁绊"
    assert [value["id"] for value in templates["base_soulmarks"]] == [10]
    assert [value["id"] for value in templates["upgraded_soulmarks"]] == [20]


def test_presenter_does_not_infer_partner_upgrade_from_descriptions() -> None:
    partner = PetPartnerSnapshot(
        group_id=1,
        name="测试羁绊",
        cost_item=PetItemSnapshot(300, "契约徽章", 8),
        before_description="基础魂印",
        after_description="强化魂印",
        skill=None,
    )
    snapshot = _snapshot(partner=partner)
    document = present_pet_info(
        replace(
            snapshot,
            soulmarks=tuple(
                replace(soulmark, intensified=False) for soulmark in snapshot.soulmarks
            ),
        ),
        _assets(),
    )
    templates = cast("Mapping[str, Any]", document.templates)

    assert [value["id"] for value in templates["base_soulmarks"]] == [10, 20]
    assert templates["upgraded_soulmarks"] == ()


def test_presenter_uses_published_soulmark_display_additions() -> None:
    snapshot = _snapshot()
    snapshot = PetInfoSnapshot(
        pet=snapshot.pet,
        base_stats=snapshot.base_stats,
        advance_stats=snapshot.advance_stats,
        skills=snapshot.skills,
        soulmarks=snapshot.soulmarks,
        activation_items=snapshot.activation_items,
        partner=snapshot.partner,
        skill_mintmarks=snapshot.skill_mintmarks,
        display=PetDerivedDisplayData(
            snapshot.display.special_effects,
            snapshot.display.soulmark_display_order,
            snapshot.display.soulmark_icons,
            (
                PetSoulmarkDisplayAddition(
                    id=0,
                    desc="构建期补充魂印",
                    analyze_desc=None,
                    formatting_adjustment=None,
                    intensified=True,
                    intensified_to_id=None,
                    is_adv=False,
                    pve_effective=None,
                    tags=(),
                ),
            ),
        ),
        rich_texts=snapshot.rich_texts,
    )

    document = present_pet_info(snapshot, _assets())
    templates = cast("Mapping[str, Any]", document.templates)

    assert [value["id"] for value in templates["soulmarks"]] == [10, 20, 0]
    assert [value["id"] for value in templates["upgraded_soulmarks"]] == [20, 0]
    assert templates["upgraded_soulmarks"][1]["desc"] == "构建期补充魂印"


@pytest.mark.asyncio
async def test_renderer_only_passes_prepared_document_to_html_port() -> None:
    document = present_pet_info(_snapshot(), _assets())
    captured: dict[str, Any] = {}

    async def render_html(
        template_path: TemplatePath,
        template_name: str,
        templates: Mapping[Any, Any],
        *,
        max_width: int = 500,
        allow_refit: bool = True,
    ) -> bytes:
        captured.update(
            template_path=template_path,
            template_name=template_name,
            templates=templates,
            max_width=max_width,
            allow_refit=allow_refit,
        )
        return b"rendered"

    result = await render_pet_info_document(render_html, ["pet", "shared"], document)

    assert result == b"rendered"
    assert captured["template_name"] == "template.html.j2"
    assert captured["templates"] is document.templates
    assert captured["max_width"] == EXPECTED_RENDER_WIDTH
    assert captured["allow_refit"] is False
