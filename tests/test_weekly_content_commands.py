# SPDX-License-Identifier: GPL-3.0-or-later
from ironsbot.weekly_content.commands import (
    REQUESTED_CATEGORIES,
    format_menu,
    menu_entries,
)
from ironsbot.weekly_content.detail_text import format_detail
from ironsbot.weekly_content.index import (
    AUTOCARD_NEW_CONTENT_CATEGORIES,
    NewContentItem,
)
from ironsbot.weekly_content.menu import (
    NewContentAction,
    NewContentChoice,
    NewContentMenu,
)


def test_current_weekly_aliases_keep_combined_autocard_distinct() -> None:
    assert REQUESTED_CATEGORIES["每周群星"] == AUTOCARD_NEW_CONTENT_CATEGORIES
    assert REQUESTED_CATEGORIES["新增卡牌"] == ("autocard_card",)
    assert REQUESTED_CATEGORIES["更新圣域"] == ("autocard_sanctuary_effect",)
    assert "新增群星牌" not in REQUESTED_CATEGORIES


def test_shared_entries_keep_hidden_navigation_out_of_text() -> None:
    item = NewContentItem("skill", 42, "示例技能", 42, {})
    menu = NewContentMenu(
        "示例",
        (
            NewContentChoice(
                "示例技能", "描述", NewContentAction("item", "skill", item)
            ),
            NewContentChoice(
                "新增精灵",
                "",
                NewContentAction("category", "pet"),
                key="a",
                is_visible=False,
            ),
        ),
    )
    entries = menu_entries(menu)
    assert list(entries) == ["1", "a"]
    assert entries["1"].choice.action.item is item
    assert format_menu(menu, entries, "0.【返回上级】") == (
        "示例\n1. 示例技能：描述\n0.【返回上级】"
    )


def test_skill_detail_uses_release_payload_and_strips_game_markup() -> None:
    item = NewContentItem(
        "skill",
        42,
        "示例技能",
        42,
        {
            "power": 80,
            "max_pp": 10,
            "info": "[color=#f35555]已渲染[/color]",
            "pets": [{"id": 125, "name": "示例精灵"}],
        },
    )
    detail = format_detail(item)
    assert "威力：80" in detail
    assert "已渲染" in detail
    assert "示例精灵（125）" in detail
    assert "[color" not in detail


def test_published_pet_fallback_keeps_skill_order_without_duplicate_names() -> None:
    item = NewContentItem(
        "pet",
        42,
        "示例精灵",
        42,
        {"skills": [{"name": "第一项"}, {"name": "第二项"}, {"name": "第一项"}, {}]},
    )
    assert "技能：第一项、第二项" in format_detail(item)


def test_card_and_role_details_use_their_published_fields() -> None:
    card = NewContentItem(
        "autocard_card", 3, "卡牌", 3, {"cost": 0, "health": 4, "cardTxt": "攻击时触发"}
    )
    role = NewContentItem(
        "autocard_role", 8, "角色", 8, {"skillName": "技能名称", "skillTxt": "技能效果"}
    )
    assert "费用：0\n生命：4\n攻击时触发" in format_detail(card)
    assert "技能名称\n技能效果" in format_detail(role)
