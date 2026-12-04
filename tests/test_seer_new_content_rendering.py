from __future__ import annotations

import base64
import io
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from PIL import Image
from seerapi_models import (
    EquipORM,
    MintmarkORM,
    PetORM,
    PetSkinORM,
    SkillORM,
    SuitORM,
    TitlePartORM,
    TypeCombinationORM,
)

from ironsbot.integrations.seer_data import (
    new_content_renderer as new_content_rendering,
)
from ironsbot.integrations.seer_data import new_content_snapshot
from ironsbot.integrations.seer_data.new_content_details import NewContentItemDetails
from ironsbot.integrations.seer_data.new_content_renderer import (
    render_new_content_menu,
)
from ironsbot.integrations.seer_data.new_content_snapshot import (
    NewContentPreparedItem,
    NewContentSnapshotBuilder,
)
from ironsbot.integrations.storage.render_cache import FileRenderCache
from ironsbot.services.seer.autocard import AutocardEntry, AutocardPromptValue
from ironsbot.services.seer.data import PublishedDataIncompleteError
from ironsbot.services.seer.new_content import (
    NewContentCategory,
    NewContentCategoryState,
    NewContentItem,
    NewContentSnapshot,
)
from ironsbot.services.seer.render_cache import RenderCacheEntry

FLASH_TEST_MOUNT_ID = 1301170


def _image_bytes(size: tuple[int, int] = (20, 30)) -> bytes:
    output = io.BytesIO()
    Image.new("RGBA", size, "#4eaf99").save(output, format="PNG")
    return output.getvalue()


def _image_size(uri: str) -> tuple[int, int]:
    with Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1]))) as image:
        return image.size


if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

    from ironsbot.services.seer.autocard import AutocardService
    from ironsbot.services.seer.data import SeerDataAccess


class _Cache:
    def entry(self, category: str, key: str) -> RenderCacheEntry:
        return RenderCacheEntry(
            lambda: self.get(category, key),
            lambda data: self.put(category, key, data),
        )

    def __init__(self) -> None:
        self.saved: bytes | None = None

    def get(self, category: str, key: str) -> bytes | None:
        del category, key
        return None

    def put(self, category: str, key: str, data: bytes) -> None:
        del category, key
        self.saved = data


class _Data:
    @contextmanager
    def query(self, operation: object) -> Iterator[object]:
        yield operation(object())  # type: ignore[operator]


class _RichData(_Data):
    pet = PetORM
    pet_skin = PetSkinORM
    mintmark = MintmarkORM
    suit = SuitORM
    equip = EquipORM
    title = TitlePartORM
    type_combination = TypeCombinationORM

    def __init__(
        self,
        records: dict[tuple[object, int], object],
        *,
        skills: dict[int, object] | None = None,
    ) -> None:
        self.records = records
        self.skills = skills or {}

    @contextmanager
    def query(self, operation: object) -> Iterator[object]:
        session = SimpleNamespace(
            get=lambda model, entity_id: (
                self.skills.get(entity_id)
                if model is SkillORM
                else self.records.get((model, entity_id))
            ),
        )
        yield operation(session)  # type: ignore[operator]


class _Images:
    def __init__(self, *, fail_keys: set[tuple[str, str]] | None = None) -> None:
        self.fail_keys = fail_keys or set()
        self.requests: list[tuple[str, str]] = []

    async def fetch(
        self,
        kind: str,
        key: str,
        *,
        fallback: bool = True,
    ) -> bytes:
        del fallback
        self.requests.append((kind, key))
        if (kind, key) in self.fail_keys:
            from ironsbot.services.seer.images import ImageSourceError

            raise ImageSourceError("missing")
        return _image_bytes()


class _Autocard:
    def __init__(
        self,
        entries: dict[tuple[str, int], AutocardEntry] | None = None,
    ) -> None:
        self.entries = entries or {}

    def select(self, value: AutocardPromptValue) -> AutocardEntry:
        if entry := self.entries.get((value.kind, value.item_id)):
            return entry
        item_id = value.item_id
        kind = value.kind
        return AutocardEntry(
            kind=kind,
            item_id=item_id,
            name="测试群星牌",
            text="",
            image_key=f"{kind}_{item_id}",
        )


def _item(
    category: NewContentCategory,
    entity_id: int,
    **payload: Any,
) -> NewContentItem:
    return NewContentItem(
        category=category,
        entity_id=entity_id,
        name=f"条目 {entity_id}",
        sort_value=entity_id,
        payload=payload,
    )


def _attributes() -> SimpleNamespace:
    attributes = SimpleNamespace(
        atk=120,
        sp_atk=100,
        spd=110,
        def_=95,
        sp_def=90,
        hp=135,
        total=650,
    )
    attributes.round = lambda: attributes
    return attributes


def _prepared(
    data: Any,
    item: NewContentItem,
    autocard: Any | None = None,
) -> NewContentPreparedItem:
    return NewContentSnapshotBuilder(
        cast("SeerDataAccess", data),
        cast("AutocardService", autocard or _Autocard()),
    ).prepare_item(item)


@pytest.mark.parametrize(
    "category", ["peak_pool", "peak_expert_pool", "peak_master_pool"]
)
def test_peak_pool_item_uses_pet_details_and_head_asset(
    category: NewContentCategory,
) -> None:
    pet = SimpleNamespace(
        id=5000,
        type=SimpleNamespace(id=13, name="圣灵"),
        gender=SimpleNamespace(id=0, name="无性别"),
    )
    data = _RichData({(_RichData.pet, 5000): pet})

    prepared = _prepared(
        data,
        _item(category, 5000, previous_limit=0, current_limit=2),
    )

    assert prepared.details.metadata == "精灵 ID：5000"
    assert prepared.details.description == "限0 → 限2"
    assert prepared.asset is not None
    assert (prepared.asset.kind, prepared.asset.key) == ("pet_head", "5000")


@pytest.mark.asyncio
async def test_render_new_content_menu_uses_category_specific_thumbnails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def render_html(
        template_path: object,
        template_name: str,
        templates: Mapping[Any, Any],
        *,
        max_width: int = 500,
        allow_refit: bool = True,
    ) -> bytes:
        del template_path, template_name, max_width, allow_refit
        captured.update(templates)
        return b"menu-image"

    images = _Images()
    monkeypatch.setattr(
        new_content_snapshot,
        "load_skin_image_resolutions",
        lambda _session, _skin_ids: {
            856: SimpleNamespace(head_resource_id=1856),
        },
    )
    monkeypatch.setattr(
        NewContentSnapshotBuilder,
        "_item_details",
        lambda *_args: NewContentItemDetails(metadata="", description=""),
    )
    snapshot = NewContentSnapshot(
        baseline_established=True,
        config_version="20260803",
        weekly_cycle="2026-08-03",
        items=(
            _item("pet", 1, resource_id=101),
            _item("pet_skin", 856, resource_id=856),
            _item("mintmark", 2),
            _item("suit", 3),
            _item("equip", 4),
            _item("mount", 5),
            _item("achievement", 6, titles=[{"id": 601, "name": "称号"}]),
            _item("skill", 7),
            _item("autocard_card", 8),
            _item("autocard_role", 9),
            _item("autocard_sanctuary_effect", 10),
        ),
    )
    categories = cast(
        "tuple[NewContentCategory, ...]",
        tuple(item.category for item in snapshot.items),
    )

    rendered_rows: dict[NewContentCategory, Any] = {}
    for category in categories:
        captured.clear()
        result = await render_new_content_menu(
            _Cache(),  # type: ignore[arg-type]
            _Data(),  # type: ignore[arg-type]
            images,  # type: ignore[arg-type]
            _Autocard(),  # type: ignore[arg-type]
            render_html,
            snapshot,
            (category,),
            category,
        )
        assert result == b"menu-image"
        row = captured["items"][0]
        assert row.code == "1"
        rendered_rows[category] = row

    assert rendered_rows["pet"].image is not None
    assert rendered_rows["skill"].image is None  # 技能不显示图片
    assert rendered_rows["autocard_sanctuary_effect"].image is None
    assert ("pet_head", "101") in images.requests
    assert ("pet_head", "1856") in images.requests
    assert ("mintmark", "2") in images.requests
    assert ("suit", "3") in images.requests
    assert ("equip", "4") in images.requests
    assert ("mount", "5") in images.requests
    assert ("title", "601") in images.requests
    assert ("autocard_card", "card_8") in images.requests
    assert ("autocard_role", "role_9") in images.requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configured", "limit", "expected"),
    [(True, 5, True), (False, 5, False), (True, 0, False)],
)
async def test_root_menu_materializes_peak_pool_preview_images(
    *, configured: bool, limit: int, expected: bool
) -> None:
    captured: dict[str, Any] = {}

    async def render_html(
        template_path: object,
        template_name: str,
        templates: Mapping[Any, Any],
        **_kwargs: object,
    ) -> bytes:
        del template_path, template_name
        captured.update(templates)
        return b"menu-image"

    cache = _Cache()
    images = _Images()
    snapshot = NewContentSnapshot(
        baseline_established=True,
        config_version="20260803",
        weekly_cycle="2026-08-03",
        items=(_item("peak_pool", 5000, previous_limit=0, current_limit=2),),
    )

    result = await render_new_content_menu(
        cache,  # type: ignore[arg-type]
        _Data(),  # type: ignore[arg-type]
        images,  # type: ignore[arg-type]
        _Autocard(),  # type: ignore[arg-type]
        render_html,
        snapshot,
        ("peak_pool",),
        None,
        expanded_categories=frozenset({"peak_pool"}) if configured else frozenset(),
        auto_expand_max_items=limit,
    )

    assert result == b"menu-image"
    preview = captured["items"][0].pool_preview
    if expected:
        assert preview is not None
        assert preview.matrix_rows[0].cells[1][0].image is not None
        assert images.requests == [("pet_head", "5000")]
    else:
        assert preview is None
        assert not images.requests
    assert cache.saved == b"menu-image"


@pytest.mark.asyncio
async def test_render_new_content_menu_keeps_rows_when_an_asset_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def render_html(
        template_path: object,
        template_name: str,
        templates: Mapping[Any, Any],
        *,
        max_width: int = 500,
        allow_refit: bool = True,
    ) -> bytes:
        del template_path, template_name, max_width, allow_refit
        captured.update(templates)
        return b"menu-image"

    snapshot = NewContentSnapshot(
        baseline_established=True,
        config_version="20260803",
        weekly_cycle="2026-08-03",
        items=(_item("mintmark", 2),),
    )
    monkeypatch.setattr(
        NewContentSnapshotBuilder,
        "_item_details",
        lambda *_args: NewContentItemDetails(metadata="", description=""),
    )
    await render_new_content_menu(
        _Cache(),  # type: ignore[arg-type]
        _Data(),  # type: ignore[arg-type]
        _Images(fail_keys={("mintmark", "2")}),  # type: ignore[arg-type]
        _Autocard(),  # type: ignore[arg-type]
        render_html,
        snapshot,
        ("mintmark",),
        "mintmark",
    )

    item_row = next(row for row in captured["items"] if row.code == "1")
    assert item_row.name == "条目 2"
    assert item_row.image is None


@pytest.mark.asyncio
async def test_new_content_closes_data_context_before_fetching_assets() -> None:
    attributes = _attributes()
    pet = SimpleNamespace(
        id=4926,
        type=SimpleNamespace(id=3, name="水"),
        gender=SimpleNamespace(id=1, name="雄"),
        encyclopedia=SimpleNamespace(introduction="官方精灵简介"),
        base_stats=SimpleNamespace(to_model=lambda: attributes),
    )

    class _TrackedData(_RichData):
        active_contexts = 0

        @contextmanager
        def query(self, operation: object) -> Iterator[object]:
            self.active_contexts += 1
            try:
                with super().query(operation) as result:
                    yield result
            finally:
                self.active_contexts -= 1

    data = _TrackedData({(_RichData.pet, 4926): pet})

    class _IdleOnlyImages(_Images):
        async def fetch(
            self,
            kind: str,
            key: str,
            *,
            fallback: bool = True,
        ) -> bytes:
            assert data.active_contexts == 0
            return await super().fetch(kind, key, fallback=fallback)

    async def render_html(*_args: object, **_kwargs: object) -> bytes:
        return b"menu-image"

    result = await render_new_content_menu(
        _Cache(),  # type: ignore[arg-type]
        data,  # type: ignore[arg-type]
        _IdleOnlyImages(),  # type: ignore[arg-type]
        _Autocard(),  # type: ignore[arg-type]
        render_html,  # type: ignore[arg-type]
        NewContentSnapshot(
            baseline_established=True,
            config_version="20260803",
            weekly_cycle="2026-08-03",
            items=(_item("pet", 4926, resource_id=4926),),
        ),
        ("pet",),
        "pet",
    )

    assert result == b"menu-image"


@pytest.mark.asyncio
async def test_missing_mount_image_uses_pending_notice_without_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def render_html(
        template_path: object,
        template_name: str,
        templates: Mapping[Any, Any],
        *,
        max_width: int = 500,
        allow_refit: bool = True,
    ) -> bytes:
        del template_path, template_name, max_width, allow_refit
        captured.update(templates)
        return b"menu-image"

    cache = _Cache()
    monkeypatch.setattr(
        NewContentSnapshotBuilder,
        "_item_details",
        lambda *_args: NewContentItemDetails(metadata="", description=""),
    )
    snapshot = NewContentSnapshot(
        baseline_established=True,
        config_version="20260806",
        weekly_cycle="2026-07-31",
        items=(_item("mount", 1301170),),
    )

    await render_new_content_menu(
        cache,  # type: ignore[arg-type]
        _Data(),  # type: ignore[arg-type]
        _Images(fail_keys={("mount", "1301170")}),  # type: ignore[arg-type]
        _Autocard(),  # type: ignore[arg-type]
        render_html,
        snapshot,
        ("mount",),
        "mount",
    )

    item_row = next(row for row in captured["items"] if row.code == "1")
    assert item_row.image is None
    assert item_row.image_notice == "官方图片暂未上线"
    assert cache.saved is None


@pytest.mark.asyncio
async def test_generated_mount_asset_is_rendered_and_cached() -> None:
    captured: dict[str, Any] = {}

    async def render_html(
        template_path: object,
        template_name: str,
        templates: Mapping[Any, Any],
        *,
        max_width: int = 500,
        allow_refit: bool = True,
    ) -> bytes:
        del template_path, template_name, max_width, allow_refit
        captured.update(templates)
        return b"menu-image"

    cache = _Cache()
    snapshot = NewContentSnapshot(
        baseline_established=True,
        config_version="20260808",
        weekly_cycle="2026-08-07",
        items=(_item("mount", 1301170),),
    )
    mount = SimpleNamespace(
        id=FLASH_TEST_MOUNT_ID,
        part_type=SimpleNamespace(id=6, name="mount"),
        suit=None,
        bonus=None,
    )
    data = _RichData({(_RichData.equip, FLASH_TEST_MOUNT_ID): mount})

    await render_new_content_menu(
        cache,  # type: ignore[arg-type]
        data,  # type: ignore[arg-type]
        _Images(),  # type: ignore[arg-type]
        _Autocard(),  # type: ignore[arg-type]
        render_html,
        snapshot,
        ("mount",),
        "mount",
    )

    item_row = next(row for row in captured["items"] if row.code == "1")
    assert _image_size(item_row.image) == (102, 102)
    assert item_row.image_notice == ""
    assert cache.saved == b"menu-image"


@pytest.mark.asyncio
async def test_root_menu_expands_short_categories_with_plain_numeric_codes() -> None:
    captured: dict[str, Any] = {}

    async def render_html(
        template_path: object,
        template_name: str,
        templates: Mapping[Any, Any],
        *,
        max_width: int = 500,
        allow_refit: bool = True,
    ) -> bytes:
        del template_path, template_name, max_width, allow_refit
        captured.update(templates)
        return b"menu-image"

    snapshot = NewContentSnapshot(
        baseline_established=True,
        config_version="20260807",
        weekly_cycle="2026-08-07",
        items=(
            _item("autocard_sanctuary_effect", 1),
            _item("autocard_sanctuary_effect", 2),
            NewContentItem(
                "autocard_sanctuary_effect",
                3,
                "修正条目",
                3,
                {},
                "modified",
            ),
            *(_item("skill", 100 + index) for index in range(6)),
        ),
    )

    await render_new_content_menu(
        _Cache(),  # type: ignore[arg-type]
        _Data(),  # type: ignore[arg-type]
        _Images(),  # type: ignore[arg-type]
        _Autocard(),  # type: ignore[arg-type]
        render_html,
        snapshot,
        ("autocard_sanctuary_effect", "skill"),
        None,
        expanded_categories=frozenset({"autocard_sanctuary_effect"}),
    )

    assert [row.code for row in captured["items"]] == ["a", "a1", "a2", "a3", "b"]
    assert [row.expanded for row in captured["items"] if row.is_category] == [
        True,
        False,
    ]
    assert [row.description for row in captured["items"] if row.is_category] == [
        "2 项新增｜1 项修改",
        "6 项新增",
    ]


def test_new_content_render_cache_key_includes_expanded_categories() -> None:
    snapshot = NewContentSnapshot(
        baseline_established=True,
        config_version="20260807",
        weekly_cycle="2026-08-07",
        items=(),
    )

    folded = new_content_rendering._cache_key(
        snapshot,
        ("pet", "skill"),
        None,
        "新增内容",
        frozenset(),
        5,
    )
    expanded = new_content_rendering._cache_key(
        snapshot,
        ("pet", "skill"),
        None,
        "新增内容",
        frozenset({"pet"}),
        5,
    )

    assert folded != expanded


@pytest.mark.asyncio
async def test_autocard_root_menu_uses_group_title() -> None:
    captured: dict[str, Any] = {}

    async def render_html(
        template_path: object,
        template_name: str,
        templates: Mapping[Any, Any],
        *,
        max_width: int = 500,
        allow_refit: bool = True,
    ) -> bytes:
        del template_path, template_name, max_width, allow_refit
        captured.update(templates)
        return b"menu-image"

    snapshot = NewContentSnapshot(
        baseline_established=True,
        config_version="20260807",
        weekly_cycle="2026-08-07",
        items=(_item("autocard_card", 1),),
    )

    await render_new_content_menu(
        _Cache(),  # type: ignore[arg-type]
        _Data(),  # type: ignore[arg-type]
        _Images(),  # type: ignore[arg-type]
        _Autocard(),  # type: ignore[arg-type]
        render_html,
        snapshot,
        ("autocard_card",),
        None,
        "新增群星",
    )

    assert captured["menu_title"] == "新增群星"


@pytest.mark.asyncio
async def test_versioned_autocard_image_allows_final_render_cache() -> None:
    cache = _Cache()

    async def render_html(*_args: object, **_kwargs: object) -> bytes:
        return b"menu-image"

    await render_new_content_menu(
        cache,  # type: ignore[arg-type]
        _Data(),  # type: ignore[arg-type]
        _Images(),  # type: ignore[arg-type]
        _Autocard(),  # type: ignore[arg-type]
        render_html,
        NewContentSnapshot(
            baseline_established=True,
            config_version="20260815",
            weekly_cycle="2026-08-15",
            items=(_item("autocard_card", 1),),
        ),
        ("autocard_card",),
        "autocard_card",
    )

    assert cache.saved == b"menu-image"


def test_pet_menu_details_include_icons_intro_and_base_stats() -> None:
    water_type_id = 3
    attributes = _attributes()
    pet = SimpleNamespace(
        id=4926,
        type=SimpleNamespace(id=water_type_id, name="水"),
        gender=SimpleNamespace(id=1, name="雄"),
        encyclopedia=SimpleNamespace(introduction="官方精灵简介"),
        base_stats=SimpleNamespace(to_model=lambda: attributes),
    )
    data = _RichData({(_RichData.pet, 4926): pet})

    details = _prepared(data, _item("pet", 4926)).details

    assert details.metadata == "ID: 4926"
    assert details.description == "官方精灵简介"
    assert details.type_id == water_type_id
    assert details.gender_id == 1
    assert details.type_name == "水"
    assert details.gender_name == "雄"
    assert details.stats == (
        ("攻击", "120"),
        ("防御", "95"),
        ("特攻", "100"),
        ("特防", "90"),
        ("速度", "110"),
        ("体力", "135"),
    )
    assert details.stats_layout == "pet_header"
    assert details.stats_total == "650"


def test_skill_menu_details_match_pet_skill_fields() -> None:
    electric_type_id = 5
    expected_power = 150
    expected_pp = 5
    expected_accuracy = 95
    expected_priority = 2
    expected_crit_rate = 25
    effect = SimpleNamespace(effect_id=31, analyze_info="造成固定伤害", info="")
    friend_effect = SimpleNamespace(effect_id=32, analyze_info="恢复自身体力", info="")
    skill = SimpleNamespace(
        skill_effect=[effect],
        friend_skill_effect=[friend_effect],
        hide_effect=SimpleNamespace(description="隐藏效果说明"),
    )
    data = _RichData(
        {
            (
                _RichData.type_combination,
                electric_type_id,
            ): SimpleNamespace(name="电"),
        },
        skills={10001: skill},
    )
    details = _prepared(
        data,
        _item(
            "skill",
            10001,
            type_id=electric_type_id,
            category_id=1,
            power=expected_power,
            max_pp=expected_pp,
            accuracy=expected_accuracy,
            crit_rate=expected_crit_rate,
            priority=expected_priority,
            atk_num=1,
            info="测试技能效果",
            pets=[{"id": 70, "name": "雷伊"}],
        ),
    ).details

    assert details.metadata == ""
    assert details.type_id == electric_type_id
    assert details.type_name == "电"
    assert details.description == ""
    assert details.related_pets == "雷伊"
    assert details.skill is not None
    assert details.skill["category_name"] == "物理攻击"
    assert details.skill["power"] == expected_power
    assert details.skill["max_pp"] == expected_pp
    assert details.skill["accuracy"] == expected_accuracy
    assert details.skill["priority"] == expected_priority
    assert details.skill["crit_rate"] == expected_crit_rate
    assert details.skill["info"] == "测试技能效果"
    assert details.skill["effects"] == [{"id": 31, "info": "造成固定伤害"}]
    assert details.skill["hide_effect_desc"] == "隐藏效果说明"
    assert details.friend_skill is not None
    assert details.friend_skill["friend_bonus"] is True
    assert details.friend_skill["effects"] == [{"id": 32, "info": "恢复自身体力"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("view", ["root", "category", "single"])
async def test_weekly_skill_view_keeps_verified_owner_and_full_cards(
    view: str,
) -> None:
    captured: dict[str, Any] = {}

    async def render_html(
        template_path: object,
        template_name: str,
        templates: Mapping[str, Any],
        **_kwargs: object,
    ) -> bytes:
        del template_path, template_name
        captured.update(templates)
        return b"image"

    item = _item(
        "skill",
        10001,
        info="已验证效果",
        type_id=5,
        pets=[
            {"id": 70, "name": "雷伊"},
            {"id": 70, "name": "重复"},
            {"name": "未证实"},
        ],
    )
    sibling = _item("skill", 10002, pets=[{"id": 71, "name": "精灵B"}])
    skills: dict[int, object] = {
        ident: SimpleNamespace(
            skill_effect=[
                SimpleNamespace(effect_id=31, analyze_info="效果正文", info="")
            ],
            friend_skill_effect=[],
            hide_effect=None,
        )
        for ident in (10001, 10002)
    }
    data = _RichData(
        {(_RichData.type_combination, 5): SimpleNamespace(name="电")},
        skills=skills if view != "root" else {},
    )
    snapshot = NewContentSnapshot(
        baseline_established=True,
        config_version="20260904",
        weekly_cycle="2026-09-04",
        items=(item, sibling),
        category_states=(
            NewContentCategoryState("pet", comparison_ready=True, reason="comparable"),
        ),
    )
    images = _Images()
    await render_new_content_menu(
        _Cache(),  # type: ignore[arg-type]
        data,  # type: ignore[arg-type]
        images,  # type: ignore[arg-type]
        _Autocard(),  # type: ignore[arg-type]
        render_html,
        snapshot,
        ("skill",),
        None if view == "root" else "skill",
        expanded_categories=frozenset({"skill"}),
        navigation_label="" if view == "single" else "退出",
        detail_item=item if view == "single" else None,
    )
    rows = [row for row in captured["items"] if not row.is_category]
    assert len(rows) == (1 if view == "single" else 2)
    assert rows[0].related_pets == "雷伊"
    if view == "root":
        assert rows[0].skill is None
        assert images.requests == []
    else:
        assert rows[0].skill["effects"] == [{"id": 31, "info": "效果正文"}]


def test_skill_menu_details_format_official_rich_text() -> None:
    effect = SimpleNamespace(
        effect_id=31,
        analyze_info=(
            "[sprite name=iconHit]4回合内免疫所有异常状态，"
            "[color=#52a5f2]反弹[/color]所有受到的异常状态"
        ),
        info="",
    )
    skill = SimpleNamespace(
        skill_effect=[effect],
        friend_skill_effect=[],
        hide_effect=None,
    )
    data = _RichData({}, skills={10001: skill})

    details = _prepared(
        data,
        _item(
            "skill",
            10001,
            info="[sprite name=iconHit]技能说明",
        ),
    ).details

    assert details.skill is not None
    effect_text = details.skill["effects"][0]["info"]
    assert "[sprite" not in effect_text
    assert "[color" not in effect_text
    assert "[/color]" not in effect_text
    assert "反弹" in effect_text
    assert "color:#52a5f2" in effect_text
    assert details.skill["info"] == "技能说明"


def test_suit_and_equip_menu_details_prefer_official_descriptions() -> None:
    suit = SimpleNamespace(
        id=447,
        suit_desc="晨曦之星战甲官方简介",
        bonus=SimpleNamespace(desc="晨曦之星战甲套装效果"),
    )
    equip = SimpleNamespace(
        id=333,
        part_type=SimpleNamespace(name="头部"),
        suit=SimpleNamespace(name="晨曦之星战甲"),
        bonus=SimpleNamespace(desc="部件官方效果"),
    )
    data = _RichData(
        {
            (_RichData.suit, 447): suit,
            (_RichData.equip, 333): equip,
        }
    )

    suit_details = _prepared(data, _item("suit", 447)).details
    equip_details = _prepared(data, _item("equip", 333)).details

    assert suit_details.description == "晨曦之星战甲官方简介"
    assert suit_details.side_title == "套装效果"
    assert suit_details.side_description == "晨曦之星战甲套装效果"
    assert equip_details.metadata == "ID：333｜类型：头部｜套装：晨曦之星战甲"
    assert equip_details.description == "部件官方效果"


def test_autocard_menu_details_keep_intro_left_and_skills_right() -> None:
    role = AutocardEntry(
        kind="role",
        item_id=8,
        name="破界者",
        text="",
        image_key="",
        description="如果界限定义了存在，那么打破界限的人，是在毁灭这个世界，还是在重新定义自己？",
        skill_name="破界",
        skill_text="造成 3 点伤害。",
        skill_upgrade="伤害提升至 5 点。",
    )
    details = _prepared(
        _Data(),  # type: ignore[arg-type]
        _item("autocard_role", 8),
        _Autocard({("role", 8): role}),
    ).details

    assert details.metadata == "ID：8｜角色"
    assert details.description == role.description
    assert details.side_title == "技能：破界"
    assert details.side_description == "造成 3 点伤害。\n升级：伤害提升至 5 点。"


@pytest.mark.asyncio
async def test_sanctuary_images_follow_explicit_pet_or_card_relation() -> None:
    images = _Images()
    card = AutocardEntry(
        kind="card",
        item_id=98,
        name="布布种子",
        text="",
        image_key="card_98",
    )
    autocard = _Autocard({("card", 98): card})

    pet_request = _prepared(
        _Data(),
        _item("autocard_sanctuary_effect", 1, sanctuary_pet_id=70),
        autocard,
    ).asset
    card_request = _prepared(
        _Data(),
        _item(
            "autocard_sanctuary_effect",
            2,
            target_type="card",
            target_id=98,
        ),
        autocard,
    ).asset
    pet_image = await new_content_rendering._asset_data_uri(
        images,  # type: ignore[arg-type]
        pet_request,
    )
    card_image = await new_content_rendering._asset_data_uri(
        images,  # type: ignore[arg-type]
        card_request,
    )

    assert pet_image is not None
    assert card_image is not None
    assert ("pet_head", "70") in images.requests
    assert ("autocard_card", "card_98") in images.requests


@pytest.mark.parametrize(
    "category",
    [
        "pet",
        "peak_pool",
        "pet_skin",
        "mintmark",
        "suit",
        "equip",
        "mount",
        "skill",
        "achievement",
        "autocard_card",
        "autocard_role",
    ],
)
def test_missing_detail_rows_are_not_complete(
    category: NewContentCategory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        new_content_snapshot, "load_skin_image_resolutions", lambda *_: {}
    )
    item = _item(category, 9, titles=[{"id": 7, "name": "title"}])
    prepared = _prepared(
        _RichData({}),
        item,
        SimpleNamespace(select=lambda _: None),
    )
    assert not prepared.details.complete


@pytest.mark.parametrize("category", ["achievement", "autocard_sanctuary_effect"])
def test_index_only_rows_do_not_require_unrelated_database_details(
    category: NewContentCategory,
) -> None:
    assert _prepared(_RichData({}), _item(category, 9)).details.complete


@pytest.mark.parametrize("effects", [[], None])
def test_skill_empty_effects_are_distinct_from_missing_effect_data(
    effects: object,
) -> None:
    skill = SimpleNamespace(
        skill_effect=effects, friend_skill_effect=[], hide_effect=None
    )
    data = _RichData({}, skills={9: skill})
    assert _prepared(data, _item("skill", 9)).details.complete == (effects == [])


@pytest.mark.parametrize("resource_id", [0, -1])
def test_missing_required_resource_id_stays_required(resource_id: int) -> None:
    asset = _prepared(_RichData({}), _item("pet", 9, resource_id=resource_id)).asset
    assert asset is not None and asset.required
    assert asset.key is None


@pytest.mark.parametrize(
    "item",
    [
        _item("skill", 9, type_id="invalid"),
        _item("skill", 9, must_hit="false"),
        _item("pet", 9, resource_id="invalid"),
        _item("achievement", 9, titles="invalid"),
        _item("autocard_sanctuary_effect", 9, unlock_round="invalid"),
    ],
)
def test_malformed_published_payload_is_not_rendered_as_complete(
    item: NewContentItem,
) -> None:
    with pytest.raises(PublishedDataIncompleteError):
        _prepared(_RichData({}), item)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["row", "query", "type", "prop"])
async def test_partial_menu_recovers_then_hits_complete_file_cache(
    failure: str,
    tmp_path: Path,
) -> None:
    skill_id = 10001
    skill = SimpleNamespace(skill_effect=[], friend_skill_effect=[], hide_effect=None)

    class RecoveringData(_RichData):
        unavailable = failure == "query"

        @contextmanager
        def query(self, operation: object) -> Iterator[object]:
            if self.unavailable:
                raise RuntimeError
            with super().query(operation) as value:
                yield value

    data = RecoveringData(
        {(_RichData.type_combination, 1): SimpleNamespace(name="normal")},
        skills={} if failure == "row" else {skill_id: skill},
    )
    images = _Images(
        fail_keys={("element_type", "1" if failure == "type" else "prop")}
        if failure in {"type", "prop"}
        else set(),
    )
    cache = FileRenderCache(
        tmp_path / "renders",
        1024 * 1024,
        version_getter=lambda: "release",
    ).bind("release", lambda _: True)
    renders: list[bytes] = []

    async def render_html(*_args: object, **_kwargs: object) -> bytes:
        rendered = f"render-{len(renders)}".encode()
        renders.append(rendered)
        return rendered

    snapshot = NewContentSnapshot(
        baseline_established=True,
        config_version="20260912",
        weekly_cycle="2026-09-11",
        items=(_item("skill", skill_id, type_id=1, category_id=4),),
    )

    async def render() -> bytes:
        return await render_new_content_menu(
            cache,
            cast("SeerDataAccess", data),
            images,
            cast("AutocardService", _Autocard()),
            render_html,
            snapshot,
            ("skill",),
            "skill",
        )

    if failure in {"row", "query"}:
        with pytest.raises(PublishedDataIncompleteError):
            await render()
        first = None
    else:
        first = await render()
    data.unavailable = False
    data.skills[skill_id] = skill
    images.fail_keys.clear()
    recovered = await render()
    assert recovered != first
    assert await render() == recovered
    assert renders == ([first, recovered] if first is not None else [recovered])


def test_menu_key_captures_same_version_content_corrections() -> None:
    item = _item("skill", 9, power=100, info="original")
    snapshot = NewContentSnapshot(
        baseline_established=True,
        config_version="20260912",
        weekly_cycle="2026-09-11",
        items=(item,),
    )

    def key(value: NewContentSnapshot) -> str:
        return new_content_rendering._cache_key(
            value, ("skill",), "skill", "menu", frozenset(), 5
        )

    reordered = replace(item, payload={"info": "original", "power": 100})
    assert key(snapshot) == key(replace(snapshot, items=(reordered,)))
    for updated in (
        replace(item, name="renamed"),
        replace(item, payload={"power": 120, "info": "original"}),
        replace(item, change_kind="modified"),
    ):
        assert key(snapshot) != key(replace(snapshot, items=(updated,)))
