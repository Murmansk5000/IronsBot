import asyncio
import logging
from pathlib import Path

import pytest

from ironsbot.config.models.features import FeatureConfig
from ironsbot.config.models.seer import ExternalReferencesConfig
from ironsbot.core.platform import (
    ActorRef,
    ConversationRef,
    Platform,
    reference_digest,
)
from ironsbot.integrations.storage.bilibili_history import (
    SqliteBiliDynamicHistoryStore,
)
from ironsbot.services.bilibili.content import DynamicContentCompactor
from ironsbot.services.bilibili.dynamic_history import (
    BiliDynamicHistoryStore,
    DynamicHistoryRecord,
)
from ironsbot.services.bilibili.menu import (
    build_dynamic_detail_for_selection,
    build_dynamic_menu_text,
    dynamic_record_ids,
    select_cached_dynamic_id,
)
from ironsbot.services.bilibili.push import DynamicHistorySnapshot
from ironsbot.services.bilibili.service import BiliFeedResponse
from ironsbot.services.seer.external_references import SeerInfoReferences
from tests.helpers.bilibili import build_test_bilibili_service
from tests.helpers.outbound_text import render_outbound_text


@pytest.mark.parametrize("failure", ["network", "http", "auth"])
@pytest.mark.parametrize("cached", [False, True])
def test_history_query_uses_local_cache_when_refresh_fails(
    tmp_path: Path, failure: str, *, cached: bool
) -> None:
    service = build_test_bilibili_service(
        tmp_path,
        feature_config=FeatureConfig(group_policy={"1001": ["bili_query"]}),
    )
    if cached:
        _save_record(service.history, _record("local")._replace(uid=912345678))
        _save_record(service.history, _record("unrelated")._replace(uid=888888))

    async def fetch(_cookie: str) -> BiliFeedResponse:
        if failure == "network":
            raise ConnectionError
        return BiliFeedResponse(
            status_code=403 if failure == "auth" else 503, data={"code": -1}
        )

    service.fetch_feed = fetch
    result = asyncio.run(
        service.query_dynamic_menu(
            actor=ActorRef(Platform.ONEBOT, "2001"),
            conversation=ConversationRef(Platform.ONEBOT, "group", "1001"),
        )
    )
    assert result.auth_invalid is (failure == "auth")
    if cached:
        assert result.status == "ok"
        assert result.dynamic_ids == ("local",)
        assert service.select_dynamic(list(result.dynamic_ids), "1").status == "ok"
    else:
        assert result.status == ("auth_invalid" if failure == "auth" else "no_history")


def _record(
    dynamic_id: str,
    *,
    pub_ts: int = 1781004683,
    suppressed: bool = False,
) -> DynamicHistoryRecord:
    return DynamicHistoryRecord(
        dynamic_id=dynamic_id,
        uid=1310714247,
        author_name="赛尔号",
        pub_ts=pub_ts,
        brief="测试动态",
        item={"id_str": dynamic_id},
        pushed=False,
        suppressed=suppressed,
        suppression_reason="命中规则：测试" if suppressed else "",
    )


@pytest.mark.parametrize("platform", [Platform.ONEBOT, Platform.QQ_OFFICIAL])
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.asyncio
async def test_dynamic_history_link_preserves_selection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: Platform,
    *,
    enabled: bool,
) -> None:
    service = build_test_bilibili_service(tmp_path)
    service.external_references = SeerInfoReferences(
        ExternalReferencesConfig(bilibili_history=enabled)
    )
    monkeypatch.setattr(type(service.targets), "query_uids", lambda *_: (1310714247,))
    _save_record(service.history, _record("local"))

    result = await service.query_dynamic_menu(
        actor=ActorRef(platform, "2001", account_id="test-app"),
        conversation=ConversationRef(platform, "group", "1001", account_id="test-app"),
    )

    assert result.status == "ok"
    assert render_outbound_text(platform, result.prompt) == result.prompt
    assert (
        "相关查询：https://seerinfo.yuyuqaq.cn/bilibili" in result.prompt
    ) is enabled
    assert result.dynamic_ids == ("local",)
    assert service.select_dynamic(list(result.dynamic_ids), "1").status == "ok"


def _save_record(
    history: BiliDynamicHistoryStore,
    record: DynamicHistoryRecord,
) -> None:
    history.save_snapshot(
        DynamicHistorySnapshot(
            record.item,
            pub_ts=record.pub_ts,
            author_mid=record.uid,
            author_name=record.author_name,
            brief=record.brief,
            pushed=record.pushed,
            suppressed=record.suppressed,
            suppression_reason=record.suppression_reason,
        )
    )


def test_build_dynamic_menu_text_renders_records() -> None:
    text = build_dynamic_menu_text([_record("dynamic-1", suppressed=True)])

    assert "【最新动态列表】" in text
    assert "1. ⏰" in text
    assert "2026-06-09 19:31:23" in text
    assert "赛尔号（UID：1310714247）" in text
    assert "测试动态" in text
    assert "（未推送）" in text
    assert "两分钟内有效" not in text


def test_dynamic_record_ids_returns_cached_ids() -> None:
    assert dynamic_record_ids([_record("dynamic-1"), _record("dynamic-2")]) == [
        "dynamic-1",
        "dynamic-2",
    ]


def test_select_cached_dynamic_id_handles_statuses() -> None:
    ok = select_cached_dynamic_id(["a", "b"], "2")
    assert ok.status == "ok"
    assert ok.dynamic_id == "b"
    expected_count = 2
    assert ok.available_count == expected_count

    assert select_cached_dynamic_id([], "1").status == "expired"
    assert select_cached_dynamic_id(["a"], "x").status == "invalid"

    out_of_range = select_cached_dynamic_id(["a"], "2")
    assert out_of_range.status == "out_of_range"
    assert out_of_range.available_count == 1


def test_build_dynamic_detail_for_selection_renders_record(
    tmp_path: Path,
) -> None:
    history = SqliteBiliDynamicHistoryStore(tmp_path / "history.sqlite", 10)
    _save_record(history, _record("dynamic-1"))

    result = build_dynamic_detail_for_selection(
        history,
        ["dynamic-1"],
        "1",
    )

    assert result.status == "ok"
    assert result.record is not None
    assert result.available_count == 1
    assert result.record.dynamic_id == "dynamic-1"


def test_build_dynamic_detail_for_selection_handles_missing_record(
    tmp_path: Path,
) -> None:
    history = SqliteBiliDynamicHistoryStore(tmp_path / "history.sqlite", 10)
    result = build_dynamic_detail_for_selection(
        history,
        ["dynamic-1"],
        "1",
    )

    assert result.status == "missing"
    assert result.record is None


def test_bilibili_service_owns_dynamic_query_and_history(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    service = build_test_bilibili_service(
        tmp_path,
        feature_config=FeatureConfig(
            group_policy={"1001": ["bili_query"]},
        ),
    )
    item = {
        "id_str": "dynamic-1",
        "modules": {
            "module_author": {
                "mid": 912345678,
                "name": "赛尔号",
                "pub_ts": 1781004683,
            },
            "module_dynamic": {
                "major": {
                    "opus": {
                        "summary": {"text": "测试动态"},
                        "pics": [],
                    }
                }
            },
        },
    }

    async def fetch_feed(_cookie: str) -> BiliFeedResponse:
        return BiliFeedResponse(
            status_code=200,
            data={"code": 0, "data": {"items": [item]}},
        )

    service.fetch_feed = fetch_feed
    actor = ActorRef(Platform.ONEBOT, "2001")
    conversation = ConversationRef(Platform.ONEBOT, "group", "1001")
    caplog.set_level(logging.INFO, logger="ironsbot.services.bilibili.service")
    result = asyncio.run(
        service.query_dynamic_menu(
            actor=actor,
            conversation=conversation,
        )
    )

    assert result.status == "ok"
    assert result.dynamic_ids == ("dynamic-1",)
    assert "赛尔号（UID：912345678）" in result.prompt
    assert service.select_dynamic(list(result.dynamic_ids), "1").status == "ok"
    assert actor.id not in caplog.text
    assert conversation.id not in caplog.text
    assert reference_digest(actor.id) in caplog.text
    assert reference_digest(conversation.id) in caplog.text


def test_history_detail_generates_and_reuses_persisted_summary(
    tmp_path: Path,
) -> None:
    summary_max_chars = 20
    service = build_test_bilibili_service(tmp_path)
    item = {
        "id_str": "dynamic-summary",
        "modules": {
            "module_dynamic": {
                "major": {"opus": {"summary": {"text": "完整原文" * 20}}}
            }
        },
    }
    service.history.save_snapshot(
        DynamicHistorySnapshot(
            item=item,
            pub_ts=1,
            author_mid=1310714247,
            author_name="赛尔号",
            brief="测试动态",
        )
    )
    calls = 0

    async def summarize(text: str, *, max_chars: int) -> str:
        nonlocal calls
        del text
        calls += 1
        assert max_chars == summary_max_chars
        return "生成后的摘要"

    service.content_compactor = DynamicContentCompactor(
        summarizer=summarize,
        content_max_chars=10,
        summary_max_chars=summary_max_chars,
        use_ai=True,
    )
    record = service.history.get("dynamic-summary")
    assert record is not None

    first = asyncio.run(service.prepare_dynamic_detail(record))
    second = asyncio.run(service.prepare_dynamic_detail(record))

    assert (
        first.content_override
        == second.content_override
        == ("本条动态文本过长，AI总结如下：\n生成后的摘要")
    )
    assert calls == 1
    saved = service.history.get("dynamic-summary")
    assert saved is not None
    assert saved.summary_generated_by_ai
