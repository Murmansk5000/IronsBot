# SPDX-License-Identifier: MIT
"""Read the release-level new-content index embedded by seerapi."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal, Protocol
from zoneinfo import ZoneInfo

from ironsbot.core.value_coercion import require_int

if TYPE_CHECKING:
    from collections.abc import Callable

NewContentCategory = Literal[
    "achievement",
    "pet",
    "peak_pool",
    "peak_expert_pool",
    "peak_master_pool",
    "pet_skin",
    "skill",
    "mintmark",
    "suit",
    "equip",
    "mount",
    "autocard_card",
    "autocard_role",
    "autocard_chip",
    "autocard_sanctuary_effect",
]

NEW_CONTENT_CATEGORIES: tuple[NewContentCategory, ...] = (
    "pet",
    "peak_pool",
    "peak_expert_pool",
    "peak_master_pool",
    "pet_skin",
    "skill",
    "mintmark",
    "suit",
    "equip",
    "mount",
    "achievement",
    "autocard_card",
    "autocard_role",
    "autocard_chip",
    "autocard_sanctuary_effect",
)

# "新增群星" is the umbrella view for all weekly Autocard changes.  The
# individual categories remain available for the general new-content menu and
# their focused commands.
AUTOCARD_NEW_CONTENT_CATEGORIES: tuple[NewContentCategory, ...] = (
    "autocard_card",
    "autocard_role",
    "autocard_chip",
    "autocard_sanctuary_effect",
)

PEAK_POOL_NEW_CONTENT_CATEGORIES: tuple[NewContentCategory, ...] = (
    "peak_pool",
    "peak_expert_pool",
    "peak_master_pool",
)

CATEGORY_NAMES: dict[NewContentCategory, str] = {
    "achievement": "新增成就",
    "pet": "新增精灵",
    "peak_pool": "竞技池变化",
    "peak_expert_pool": "专家池变化",
    "peak_master_pool": "大师池变化",
    "pet_skin": "新增皮肤",
    "skill": "新增技能",
    "mintmark": "新增刻印",
    "suit": "新增套装",
    "equip": "新增部件",
    "mount": "新增座驾",
    "autocard_card": "新增群星卡牌",
    "autocard_role": "新增群星角色",
    "autocard_chip": "新增群星芯片",
    "autocard_sanctuary_effect": "新增群星场地",
}
DEFAULT_NEW_CONTENT_AUTO_EXPAND_MAX_ITEMS = 5


class NewContentIndexRepositoryError(RuntimeError):
    """The published database does not expose a complete new-content index."""


@dataclass(frozen=True, slots=True)
class NewContentIndexItem:
    category: str
    entity_id: int
    name: str
    sort_value: int
    payload: dict[str, Any]
    change_kind: str


@dataclass(frozen=True, slots=True)
class NewContentIndexCategoryState:
    category: str
    comparison_ready: bool
    reason: str


@dataclass(frozen=True, slots=True)
class NewContentIndex:
    config_version: str
    weekly_cycle: str
    baseline_established: bool
    items: tuple[NewContentIndexItem, ...]
    category_states: tuple[NewContentIndexCategoryState, ...]
    cycle_start: str = ""
    cycle_end: str = ""
    cycle_status: str = ""
    cycle_kind: str = "preview"


class NewContentRepository(Protocol):
    def load(self) -> NewContentIndex: ...


class NewContentIndexUnavailableError(RuntimeError):
    """The downloaded SeerAPI release predates the embedded index."""


class NewContentSnapshotChangedError(RuntimeError):
    """A retained menu does not describe the selected publication's index."""


class NewContentWeekExpiredError(NewContentSnapshotChangedError):
    """A retained menu belongs to an earlier content week."""


@dataclass(frozen=True, slots=True)
class NewContentItem:
    category: NewContentCategory
    entity_id: int
    name: str
    sort_value: int
    payload: dict[str, Any]
    change_kind: Literal["added", "modified"] = "added"


@dataclass(frozen=True, slots=True)
class NewContentCategoryState:
    """Whether a category has a comparable source snapshot this week."""

    category: NewContentCategory
    comparison_ready: bool
    reason: str


@dataclass(frozen=True, slots=True)
class NewContentSnapshot:
    baseline_established: bool
    config_version: str
    weekly_cycle: str
    items: tuple[NewContentItem, ...]
    category_states: tuple[NewContentCategoryState, ...] = ()
    source_weekly_cycle: str = ""
    is_current_week: bool = True
    cycle_start: str = ""
    cycle_end: str = ""
    cycle_status: str = ""
    cycle_kind: str = "preview"

    @property
    def update_label(self) -> str:
        if self.cycle_kind != "maintenance" or not self.cycle_start:
            return ""
        stamp = datetime.fromisoformat(self.cycle_start).astimezone(
            ZoneInfo("Asia/Shanghai")
        )
        return f"{stamp.month}月{stamp.day}日更新"

    def items_for(self, category: NewContentCategory) -> tuple[NewContentItem, ...]:
        return tuple(item for item in self.items if item.category == category)

    def category_state(self, category: NewContentCategory) -> NewContentCategoryState:
        for state in self.category_states:
            if state.category == category:
                return state
        return NewContentCategoryState(
            category=category,
            comparison_ready=False,
            reason="source_unavailable",
        )

    def is_category_comparable(self, category: NewContentCategory) -> bool:
        return self.category_state(category).comparison_ready


def is_new_content_category_auto_expanded(
    snapshot: NewContentSnapshot,
    category: NewContentCategory,
    max_items: int,
) -> bool:
    """Expand root previews with a bounded number of relevant additions."""

    additions = _new_content_category_preview_additions(snapshot, category)
    return bool(additions) and (
        category == "autocard_chip" or len(additions) <= max_items
    )


def new_content_category_preview_items(
    snapshot: NewContentSnapshot,
    category: NewContentCategory,
    max_items: int,
) -> tuple[NewContentItem, ...]:
    """Return bounded additions suitable for the root menu."""

    if max_items <= 0:
        return ()
    return _new_content_category_preview_additions(snapshot, category)[
        : min(max_items, 5)
    ]


def _new_content_category_preview_additions(
    snapshot: NewContentSnapshot,
    category: NewContentCategory,
) -> tuple[NewContentItem, ...]:
    if category not in {"pet", "skill"}:
        return snapshot.items_for(category)
    additions = tuple(
        item for item in snapshot.items_for(category) if item.change_kind == "added"
    )
    if category != "skill":
        return additions
    return _existing_pet_skill_additions(snapshot, additions)


def _existing_pet_skill_additions(
    snapshot: NewContentSnapshot,
    skills: tuple[NewContentItem, ...],
) -> tuple[NewContentItem, ...]:
    if not snapshot.is_category_comparable("pet"):
        return ()
    new_pet_ids = {
        item.entity_id
        for item in snapshot.items_for("pet")
        if item.change_kind == "added"
    }
    return tuple(
        skill for skill in skills if _skill_belongs_to_existing_pet(skill, new_pet_ids)
    )


def _skill_belongs_to_existing_pet(
    skill: NewContentItem,
    new_pet_ids: set[int],
) -> bool:
    pets = skill.payload.get("pets")
    if not isinstance(pets, list) or not pets:
        return False
    for pet in pets:
        if not isinstance(pet, dict):
            continue
        raw_id = pet.get("id")
        if (
            isinstance(raw_id, int)
            and not isinstance(raw_id, bool)
            and raw_id > 0
            and raw_id not in new_pet_ids
        ):
            return True
    return False


def new_content_root_category_items(
    snapshot: NewContentSnapshot, category: NewContentCategory
) -> tuple[NewContentItem, ...]:
    """Return the items counted by the root category heading."""
    if category == "pet":
        return _new_content_category_preview_additions(snapshot, category)
    return snapshot.items_for(category)


def format_new_content_category_count(
    items: tuple[NewContentItem, ...],
) -> str:
    """Show additions and corrections separately in weekly category menus."""

    added = sum(item.change_kind == "added" for item in items)
    modified = sum(item.change_kind == "modified" for item in items)
    parts = []
    if added:
        parts.append(f"{added} 项新增")
    if modified:
        parts.append(f"{modified} 项修改")
    return "｜".join(parts) or "0 项"


class NewContentService:
    """Read-only access to the publication index; no local baseline is kept."""

    def __init__(
        self,
        repository: NewContentRepository,
        *,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._repository = repository
        self._now = now or (lambda: datetime.now(timezone.utc))

    def snapshot(self) -> NewContentSnapshot:
        try:
            index = self._repository.load()
            snapshot = _snapshot_from_index(index)
            if index.cycle_kind == "maintenance":
                return self._maintenance_snapshot(index, snapshot)
            if index.cycle_start and index.cycle_end:
                start, end = _official_cycle_bounds(index)
                now = self._now()
                if now.tzinfo is None:
                    now = now.replace(tzinfo=timezone.utc)
                if now < start or now >= end:
                    return replace(
                        snapshot,
                        is_current_week=False,
                        cycle_status="scheduled" if now < start else "expired",
                        items=(),
                        category_states=(),
                    )
                if index.cycle_status in {"scheduled", "expired"}:
                    return replace(snapshot, cycle_status="syncing", items=())
                return snapshot
            return replace(
                snapshot,
                is_current_week=False,
                cycle_status="cycle_unavailable",
                items=(),
                category_states=(),
            )
        except (NewContentIndexRepositoryError, TypeError, ValueError) as error:
            raise NewContentIndexUnavailableError from error

    def _maintenance_snapshot(
        self, index: NewContentIndex, snapshot: NewContentSnapshot
    ) -> NewContentSnapshot:
        if not index.cycle_start:
            return replace(
                snapshot,
                is_current_week=False,
                cycle_status="cycle_unavailable",
                items=(),
                category_states=(),
            )
        start = datetime.fromisoformat(index.cycle_start)
        if start.tzinfo is None:
            message = "maintenance batch requires a timezone"
            raise ValueError(message)
        now = self._now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        if now < start:
            return replace(
                snapshot,
                is_current_week=False,
                cycle_status="scheduled",
                items=(),
                category_states=(),
            )
        if index.cycle_status != "ready":
            status = (
                "syncing" if index.cycle_status == "scheduled" else index.cycle_status
            )
            return replace(
                snapshot,
                is_current_week=status != "cycle_unavailable",
                cycle_status=status,
                items=(),
                category_states=(),
            )
        return snapshot

    def require_snapshot(self, expected: NewContentSnapshot) -> None:
        """Validate retained menu facts against an already-bound data reader."""

        current = self.snapshot()
        if not current.is_current_week:
            raise NewContentWeekExpiredError
        if current != expected:
            raise NewContentSnapshotChangedError


def _official_cycle_bounds(index: NewContentIndex) -> tuple[datetime, datetime]:
    start = datetime.fromisoformat(index.cycle_start)
    end = datetime.fromisoformat(index.cycle_end)
    if start.tzinfo is None or end.tzinfo is None or start >= end:
        raise NewContentIndexUnavailableError
    return start, end


def format_new_content_item_description(item: NewContentItem) -> str:  # noqa: PLR0911
    """Keep text and rendered new-content menus on the same item wording."""

    change = "修改" if item.change_kind == "modified" else "新增"
    if item.category == "achievement":
        point = require_int(item.payload.get("point", 0), field="achievement.point")
        titles = item.payload.get("titles", [])
        title_text = f"｜称号：{titles[0].get('name', '')}" if titles else ""
        return f"{change}｜{item.entity_id}｜{point} 点{title_text}"
    if item.category == "pet_skin":
        pet_name = str(item.payload.get("pet_name", ""))
        return f"{change}｜{item.entity_id}｜{pet_name or '未关联精灵'}"
    if item.category in PEAK_POOL_NEW_CONTENT_CATEGORIES:
        return f"修改｜{item.entity_id}｜{format_new_content_pool_transition(item)}"
    if item.category == "skill":
        names = format_new_content_skill_owner_names(item.payload.get("pets"))
        return f"{change}｜{item.entity_id}{f'｜{names}' if names else ''}"
    if item.category in {"autocard_card", "autocard_role"}:
        kind = "角色" if item.category == "autocard_role" else "卡牌"
        return f"{change}｜{item.entity_id}｜{kind}"
    if item.category == "autocard_chip":
        rarity = {1: "普通", 2: "稀有", 3: "传说"}.get(
            require_int(item.payload.get("rarity", 0), field="chip.rarity"), "其他"
        )
        return f"{change}｜{item.entity_id}｜{rarity}"
    if item.category == "autocard_sanctuary_effect":
        sanctuary = str(item.payload.get("sanctuary_name", "")).strip()
        sanctuary_id = require_int(
            item.payload.get("sanctuary_id", 0), field="sanctuary.id"
        )
        sanctuary = sanctuary or f"圣域 {sanctuary_id}"
        pet_name = str(item.payload.get("sanctuary_pet_name", "")).strip()
        pet = f"｜精灵王：{pet_name}" if pet_name else ""
        unlock_round = require_int(
            item.payload.get("unlock_round", 0), field="sanctuary.unlock_round"
        )
        phase = "基础圣域" if unlock_round == 0 else f"第 {unlock_round} 回合祝印"
        return f"{change}｜{sanctuary}{pet}｜{phase}"
    return f"{change}｜{item.entity_id}"


def format_new_content_skill_owner_names(value: object) -> str:
    if not isinstance(value, list):
        return ""
    names: dict[int, str] = {}
    for pet in value:
        if not isinstance(pet, dict):
            continue
        pet_id = pet.get("id")
        if type(pet_id) is int and pet_id > 0:
            name = pet.get("name")
            names.setdefault(
                pet_id,
                name.strip() if isinstance(name, str) and name.strip() else str(pet_id),
            )
    return "、".join(names.values())


def format_new_content_pool_transition(item: NewContentItem) -> str:
    formatter = (
        _format_peak_master_cost
        if item.category == "peak_master_pool"
        else _format_peak_pool_limit
    )
    previous = formatter(item.payload.get("previous_limit"))
    current = formatter(item.payload.get("current_limit"))
    return f"{previous} → {current}"


def _format_peak_pool_limit(value: object) -> str:
    if value is None:
        return "不限"
    return f"限{require_int(value, field='peak_pool.limit')}"


def _format_peak_master_cost(value: object) -> str:
    if value is None:
        return "未列入"
    return f"{require_int(value, field='peak_master_pool.cost')} 点"


def _snapshot_from_index(index: NewContentIndex) -> NewContentSnapshot:
    items: list[NewContentItem] = []
    for row in index.items:
        category = row.category
        if category not in NEW_CONTENT_CATEGORIES:
            raise ValueError(category)
        if row.change_kind not in {"added", "modified"}:
            raise ValueError(row.change_kind)
        items.append(
            NewContentItem(
                category=category,  # type: ignore[arg-type]
                entity_id=row.entity_id,
                name=row.name,
                sort_value=row.sort_value,
                payload=row.payload,
                change_kind=row.change_kind,  # type: ignore[arg-type]
            )
        )
    category_states: list[NewContentCategoryState] = []
    for row in index.category_states:
        category = row.category
        if category not in NEW_CONTENT_CATEGORIES:
            raise ValueError(category)
        category_states.append(
            NewContentCategoryState(
                category=category,  # type: ignore[arg-type]
                comparison_ready=row.comparison_ready,
                reason=row.reason,
            )
        )
    return NewContentSnapshot(
        baseline_established=index.baseline_established,
        config_version=index.config_version,
        weekly_cycle=(
            datetime.fromisoformat(index.cycle_start)
            .astimezone(ZoneInfo("Asia/Shanghai"))
            .date()
            .isoformat()
            if index.cycle_kind == "maintenance" and index.cycle_start
            else index.cycle_start[:10]
            if index.cycle_start
            else index.weekly_cycle
        ),
        items=tuple(items),
        category_states=tuple(category_states),
        source_weekly_cycle=index.weekly_cycle,
        cycle_start=index.cycle_start,
        cycle_end=index.cycle_end,
        cycle_status=index.cycle_status,
        cycle_kind=index.cycle_kind,
    )


def new_content_unavailable_message() -> str:
    return "当前数据版本尚未提供新增内容记录。"


def new_content_stale_week_message(snapshot: NewContentSnapshot) -> str:
    if snapshot.cycle_status == "cycle_unavailable":
        if snapshot.cycle_kind == "maintenance":
            return "尚未取得可信的官方维护更新批次，暂无法生成新增内容。"
        return "当前数据版本尚未提供官方预告档期，请更新 SeerAPI 数据。"
    if snapshot.cycle_status == "expired":
        return "本档新增内容展示已结束，等待下一档预告。"
    if snapshot.cycle_status == "scheduled":
        return "下一档预告尚未开始，新增内容将在档期开始后更新。"
    return (
        f"当前数据版本仍为 {snapshot.source_weekly_cycle} 周期，"
        "本周暂未获得可验证的新增或修改内容。"
    )


def new_content_category_unavailable_message(
    snapshot: NewContentSnapshot,
    categories: tuple[NewContentCategory, ...],
) -> str:
    names = "、".join(CATEGORY_NAMES[category] for category in categories)
    states = tuple(snapshot.category_state(category) for category in categories)
    if all(state.reason == "first_observation" for state in states):
        return f"{names}已开始记录，当前暂无可比较的历史数据。"
    if all(state.reason == "source_unavailable" for state in states):
        return f"当前数据版本未提供{names}数据。"
    return f"当前暂无可验证的{names}新增或修改内容。"
