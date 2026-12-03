# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared rendering for official Analyze descriptions."""

from __future__ import annotations

import html
import re
from typing import TYPE_CHECKING

from ironsbot.services.ai.analysis_parser import AnalyzeDescParser

if TYPE_CHECKING:
    from collections.abc import Mapping

_NAME = r"(?P<name>[^，。；、！？：,.!?;:/\s（）()]+?)"
_END = r"$|[，。；、！？：,.!?;:/\n]"
_REFERENCES = (
    re.compile(
        # A cue with a non-effect object must not swallow the next cue.
        r"(?=(?:附加|获得|施加|处于|切换为|转化为|推进至|种下|"
        r"触发|进入|消耗|失去|持有|拥有的|拥有|保留|召唤|开启|关闭|解除|移除|"
        r"存在|没有|所处的|转动|减少|"
        r"(?:自身|对手|己方)为|"
        r"(?:对手|己方|自身)每有|且每有|每层)"
        r"(?:[0-9]+(?:层|只|个|枚|点|道|回合的)|"
        r"(?:等同于)?自身最大体力(?:值|[0-9]+%)?的)?"
        + _NAME
        + rf"(?={_END}|且(?:每有|为|使|令)|"
        r"(?:额外附加|增加)[0-9]|为(?:对手|己方|自身)(?:附加|种下)|以触发|"
        r"(?:状态)?则|的(?:回合|精灵|阵亡精灵)|数量(?:触发|\*)|道数|"
        r"高于|低于|(?:并(?:获得|全属性))|独立持续[0-9]|[0-9]+刻|"
        r"自身攻击技能命中|[（(](?:BOSS|每场)))"
    ),
    re.compile(
        r"(?:^|[；。\n])\s*(?:[0-9]+[.、]\s*)?"
        + _NAME
        + r"(?=(?:[（(][^）)\n]+[）)])?(?:buff说明)?[：:]|得到了凝聚)"
    ),
    re.compile(
        r"(?=(?:^|[；。，,\n]|使|若|自身的|后|时|然后|此时|则|;)"
        + _NAME
        + r"(?=层数(?:[-+≥≤]|[<>]=?)|达到[0-9]+层|减少[0-9]+(?:层|枚|道)|"
        r"消失|解除并|处于(?:开启|关闭)状态|关闭(?:[，。；\n]|$)|"
        r"转动[0-9]+个刻度|最多拥有[0-9]|会在技能崩溃时减少))"
    ),
    re.compile(r"(?=被" + _NAME + r"(?=取消的))"),
    re.compile(r"(?=(?:附加|恢复)" + _NAME + r"(?=[0-9]+%的))"),
    re.compile(r"(?=进入[^，。；、\n]+、" + _NAME + r"(?=[0-9]+种状态之一))"),
)


def parse_official_description(
    value: str, *, merge_segments: bool = True
) -> AnalyzeDescParser:
    # Only recognize the game's color grammar; other markup remains escaped text.
    normalized = re.sub(
        r"<(color=#[0-9a-f]{6}|/color)>",
        lambda match: "[" + match[1].lower() + "]",
        value,
        flags=re.IGNORECASE,
    )
    return AnalyzeDescParser(normalized, merge_segments=merge_segments)


def annotate_soulmark_boss_effects(value: str) -> str:
    """Expose known soulmark sprite semantics without changing source tags."""
    lines: list[str] = []
    for raw in value.split("|"):
        annotated = raw
        line = AnalyzeDescParser(raw).lines[0]
        if line.plain_text.strip() and not re.search(
            r"BOSS有效|BOSS无效", line.plain_text, re.IGNORECASE
        ):
            if line.sprite == "dot1":
                annotated += "（BOSS有效）"
            elif line.sprite == "dot4":
                annotated += "（BOSS无效）"
        lines.append(annotated)
    return "|".join(lines)


def format_analyze_description(
    value: str | None,
    effect_colors: Mapping[str, str] | None = None,
) -> str:
    """Render supported official color tags and omit sprite control tags."""

    resolved_colors = effect_colors or {}
    lines: list[str] = []
    for line in parse_official_description(value or "").lines:
        text = line.plain_text
        references = (
            sorted(
                {
                    (*match.span("name"), match["name"])
                    for pattern in _REFERENCES
                    for match in pattern.finditer(text)
                    if match["name"] in resolved_colors
                }
            )
            if resolved_colors
            else []
        )
        parts: list[str] = []
        offset = 0
        for segment in line.segments:
            if segment.colors:
                rendered = html.escape(segment.text)
                for color in reversed(tuple(dict.fromkeys(segment.colors))):
                    rendered = f'<b style="color:{color}">{rendered}</b>'
            elif references and segment.id is None:
                parts_in_segment: list[str] = []
                last = 0
                for absolute_start, absolute_end, name in references:
                    start = absolute_start - offset
                    end = absolute_end - offset
                    if start < last or end > len(segment.text):
                        continue
                    color = resolved_colors[name]
                    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                        continue
                    parts_in_segment.append(html.escape(segment.text[last:start]))
                    parts_in_segment.append(
                        f'<b style="color:{color}">{html.escape(name)}</b>'
                    )
                    last = end
                parts_in_segment.append(html.escape(segment.text[last:]))
                rendered = "".join(parts_in_segment)
            else:
                rendered = html.escape(segment.text)
            parts.append(rendered)
            offset += len(segment.text)
        lines.append("".join(parts))
    return "<br>".join(lines)


def format_plain_analyze_description(
    value: str | None,
    effect_colors: Mapping[str, str] | None = None,
) -> str | None:
    if value is None:
        return None
    return format_analyze_description(value, effect_colors)
