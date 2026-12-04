# SPDX-License-Identifier: GPL-3.0-or-later
# ruff: noqa: RUF001 - full-width separators are intentional in QQ labels.
"""Weekly detail descriptions from the released payload."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from ironsbot.utils.analyze_parser import AnalyzeDescParser

from ._values import require_bool_flag
from .index import format_new_content_item_description

if TYPE_CHECKING:
    from .index import NewContentItem

_GAME_SPRITE = re.compile(r"\[sprite\s*name=(\w+)\]")
_GAME_COLOR = re.compile(r"\[(?:color=[^\[\]\r\n]*|/color)\]")


def plain_weekly_text(value: str, *, soulmark: bool = False) -> str:
    value = _GAME_SPRITE.sub(r"[sprite name=\1]", value)
    if not soulmark:
        return _GAME_COLOR.sub("", _GAME_SPRITE.sub("", value)).replace("|", "\n")
    value = re.sub(r"(?<=[^|\r\n])(?=\[sprite name=)", "|", value)
    value = value.replace("\r\n", "|").replace("\n", "|")
    lines: list[str] = []
    for raw in value.split("|"):
        line = AnalyzeDescParser(raw).lines[0]
        text = line.plain_text
        if text.strip() and not re.search(r"BOSS有效|BOSS无效", text, re.IGNORECASE):
            if line.sprite == "dot1":
                text += "（BOSS有效）"
            elif line.sprite == "dot4":
                text += "（BOSS无效）"
        lines.append(text)
    return "\n".join(lines)


def format_detail(item: NewContentItem) -> str:
    match item.category:
        case "achievement":
            text = format_new_content_achievement_detail(item)
        case "skill":
            text = format_new_content_skill_detail(item)
        case "autocard_chip":
            text = format_new_content_autocard_chip_detail(item)
        case "autocard_sanctuary_effect":
            text = format_new_content_autocard_sanctuary_effect_detail(item)
        case "autocard_card" | "autocard_role":
            text = _autocard_detail(item)
        case "pet":
            text = _pet_detail(item)
        case _:
            details = format_new_content_item_description(item)
            description = item.payload.get("description") or item.payload.get("desc")
            text = f"{item.name}\n{details}"
            if isinstance(description, str) and description:
                text += f"\n{description}"
    return plain_weekly_text(text)


def _autocard_detail(item: NewContentItem) -> str:
    payload = item.payload
    lines = [item.name, format_new_content_item_description(item)]
    labels = {"cost": "费用", "attack": "攻击", "health": "生命"}
    for key, label in labels.items():
        if type(value := payload.get(key)) is int:
            lines.append(f"{label}：{value}")
    lines.extend(
        value.strip()
        for key in ("cardTxt", "skillName", "skillTxt", "skillUpgrade", "des", "desc")
        if isinstance(value := payload.get(key), str) and value.strip()
    )
    return "\n".join(lines)


def _pet_detail(item: NewContentItem) -> str:
    lines = [item.name, format_new_content_item_description(item)]
    if isinstance(skills := item.payload.get("skills"), list):
        names = [
            name
            for skill in skills
            if isinstance(skill, dict)
            and isinstance(name := skill.get("name"), str)
            and name
        ]
        if names:
            lines.append("技能：" + "、".join(dict.fromkeys(names)))
    return "\n".join(lines)


def format_new_content_achievement_detail(item: NewContentItem) -> str:
    lines = [
        f"🏆【{item.name}】",
        f"🆔：{item.entity_id}",
        f"成就点数：{int(item.payload.get('point', 0))}点",
    ]
    description = str(item.payload.get("description", "")).strip()
    if description:
        lines.append(f"说明：{description}")
    titles = item.payload.get("titles", [])
    if isinstance(titles, list) and titles:
        names = "、".join(str(title.get("name", "")) for title in titles)
        lines.append(f"关联称号：{names}")
    return "\n".join(lines)


def format_new_content_skill_detail(item: NewContentItem) -> str:
    payload = item.payload
    change = "修改" if item.change_kind == "modified" else "新增"
    lines = [
        f"⚔️【{item.name}】",
        f"状态：{change}",
        f"🆔：{item.entity_id}",
    ]
    lines.extend(_skill_stat_lines(payload))
    if description := str(payload.get("info", "")).strip():
        lines.append(f"效果：{description}")
    if related := _skill_related_pets(payload.get("pets")):
        lines.append(f"关联精灵：{related}")
    return "\n".join(lines)


def format_new_content_autocard_sanctuary_effect_detail(
    item: NewContentItem,
) -> str:
    payload = item.payload
    sanctuary_name = str(payload.get("sanctuary_name", "")).strip()
    sanctuary_id = int(payload.get("sanctuary_id", 0))
    sanctuary = sanctuary_name or f"圣域 {sanctuary_id}"
    unlock_round = int(payload.get("unlock_round", 0))
    change = "修改" if item.change_kind == "modified" else "新增"
    phase = "基础圣域" if unlock_round == 0 else f"第 {unlock_round} 回合祝印"
    lines = [
        f"🃏【{item.name}】",
        f"状态：{change}",
        f"圣域：{sanctuary}",
        f"阶段：{phase}",
    ]
    pet_name = str(payload.get("sanctuary_pet_name", "")).strip()
    pet_id = int(payload.get("sanctuary_pet_id", 0))
    if pet_name or pet_id:
        pet = pet_name or "未命名精灵王"
        suffix = f"（{pet_id}）" if pet_id else ""
        lines.append(f"关联精灵王：{pet}{suffix}")
    buff_id = str(payload.get("buff_id", "")).strip()
    buff_param = str(payload.get("buff_param", "")).strip()
    if buff_id:
        buff = buff_id if not buff_param else f"{buff_id}（参数：{buff_param}）"
        lines.append(f"关联 Buff：{buff}")
    description = str(payload.get("description", "")).strip()
    if description:
        lines.append(f"效果：{description}")
    return "\n".join(lines)


def format_new_content_autocard_chip_detail(item: NewContentItem) -> str:
    payload = item.payload
    lines = [
        f"【{item.name}】",
        f"状态：{'修改' if item.change_kind == 'modified' else '新增'}",
        f"ID：{item.entity_id}",
    ]
    if previous := str(payload.get("previous_description", "")).strip():
        lines.append(f"原效果：{previous}")
    lines.append(f"当前效果：{str(payload.get('description', '')).strip()}")
    return "\n".join(lines)


def _skill_stat_lines(payload: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    power = int(payload.get("power", 0))
    max_pp = int(payload.get("max_pp", 0))
    if power or max_pp:
        lines.append(f"威力：{power}｜PP：{max_pp}")
    if require_bool_flag(payload.get("must_hit", False), field="skill.must_hit"):
        lines.append("命中：必中")
    elif (accuracy := int(payload.get("accuracy", 0))) > 0:
        lines.append(f"命中：{accuracy}%")
    if (crit_rate := int(payload.get("crit_rate", 0))) > 0:
        lines.append(f"暴击率：{crit_rate}%")
    if (priority := int(payload.get("priority", 0))) != 0:
        lines.append(f"先制：{priority:+d}")
    if (atk_num := int(payload.get("atk_num", 0))) > 1:
        lines.append(f"攻击次数：{atk_num}")
    return lines


def _skill_related_pets(value: object) -> str:
    if not isinstance(value, list):
        return ""
    related: list[str] = []
    for pet in value:
        if not isinstance(pet, dict):
            continue
        name = str(pet.get("name", "")).strip() or "未命名精灵"
        pet_id = int(pet.get("id", 0))
        suffix = f"（{pet_id}）" if pet_id else ""
        related.append(f"{name}{suffix}{_skill_pet_label(pet)}")
    return "、".join(related)


def _skill_pet_label(pet: dict[str, Any]) -> str:
    if bool(pet.get("is_fifth", False)):
        return "（第五技能）"
    if bool(pet.get("is_advanced", False)):
        return "（强化技能）"
    if bool(pet.get("is_special", False)):
        return "（特殊技能）"
    if (level := int(pet.get("learning_level", 0))) > 0:
        return f"（Lv.{level}）"
    return ""
