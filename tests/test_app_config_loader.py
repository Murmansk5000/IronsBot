import hashlib
import re
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

import pytest
from pydantic import ValidationError

from ironsbot.config.loader import (
    CONFIG_ENV,
    SEER_PASSWORD_ENV_PREFIX,
    ConfigFileNotFoundError,
    load_settings,
)
from ironsbot.config.models.features import build_feature_service
from ironsbot.config.models.messaging import (
    CommandCooldownConfig,
    CommandCooldownWindowConfig,
    MessageAction,
    MessageConfig,
    MessageMentionReplyAction,
    OutboundRateLimitConfig,
    OutboundRateLimitWindowConfig,
    ProactiveDeliveryConfig,
    PushUnsubscribeConfig,
)
from ironsbot.config.models.operations import (
    DockerUpdateConfig,
)
from ironsbot.config.models.seer import (
    PlayerQueryLimitsConfig,
    PlayerRequestProtectionConfig,
    RankPageRefreshConfig,
    TeamResourceConfig,
)
from ironsbot.config.models.seer_lucky import LuckySkinWindowConfig
from ironsbot.config.models.settings import Settings
from ironsbot.config.models.transport import (
    OneBotNoticePriorityConfig,
    OneBotRoutingConfig,
)
from ironsbot.core.platform import ActorRef, ConversationRef, Platform
from ironsbot.core.rank_exclusions import (
    DEFAULT_RANK_EXCLUSION_USER_IDS_BY_RANK,
    DEFAULT_TAOMEE_INTERNAL_USER_IDS,
)

ROOT = Path(__file__).resolve().parents[1]
HEADLESS_USER_ID = 12345678
ADDITIONAL_HEADLESS_USER_ID = 23456789
PRIVATE_ALIAS_PLAYER_ID = 34567890
PLAYER_ALIAS_GROUP_ID = 123456789
DEFAULT_OUTBOUND_MAX_MESSAGES = 10
DEFAULT_HELP_HINT_MAX_PER_WINDOW = 3
DEFAULT_FINAL_RENDER_CACHE_MAX_SIZE_MB = 500
DEFAULT_RENDER_NATIVE_TIMEOUT_SECONDS = 45.0
DEFAULT_ASSET_MEMORY_CACHE_MAX_SIZE_MB = 128
DEFAULT_ASSET_DISK_CACHE_MAX_SIZE_MB = 1000
DEFAULT_ASSET_FETCH_MAX_CONCURRENT = 4
DEFAULT_ASSET_NEGATIVE_TTL_SECONDS = 300
EXAMPLE_BILI_ACCOUNT_UID = 912345678
EXAMPLE_GROUP_A_ID = 987654321
EXAMPLE_GROUP_B_ID = 876543210
EXAMPLE_OWNER_ID = 1234567890
EXAMPLE_USER_A_ID = 2345678901
DEFAULT_DOCKER_UPDATE_TIMEOUT_SECONDS = 300.0
DEFAULT_DOCKER_HANDOFF_TIMEOUT_SECONDS = 90.0
CUSTOM_PLAYER_BINDING_COOLDOWN_DAYS = 5
DEFAULT_PLAYER_BINDING_COOLDOWN_DAYS = 3
_REFRESH_TTL_SECONDS = 120.0
DEFAULT_RANK_DISPLAY_LIMIT = 10
DEFAULT_RANK_MAX_DISPLAY_LIMIT = 100
DEFAULT_RANK_STALE_AGE_WEIGHT = 0.08
DEFAULT_RANK_STALE_AGE_MAX_MULTIPLIER = 5.0
DEFAULT_RANK_REFRESH_PAGES_PER_RUN = 20
DEFAULT_RANK_REFRESH_PAGES_PER_RUN_MIN = 10
DEFAULT_RANK_REFRESH_INTERVAL_MINUTES = 15
DEFAULT_RANK_REFRESH_INTERVAL_OFFSET_MINUTES = 4
DEFAULT_RANK_REFRESH_SCHEDULE_JITTER_SECONDS = 240
DEFAULT_RANK_REFRESH_REQUEST_INTERVAL_SECONDS = 8.0
DEFAULT_RANK_REFRESH_REQUEST_JITTER_SECONDS = 12.0
DEFAULT_AUTOCARD_SCORE_CUTOFF = 1000
DEFAULT_NEW_CONTENT_AUTO_EXPAND_MAX_ITEMS = 5
DEFAULT_TEAM_AUDIT_FOLLOWUP_HOURS = 24.0
DEFAULT_TEAM_AUDIT_FINAL_FOLLOWUP_HOURS = 48.0
LUCKY_SKIN_WINDOW_OWNER_ID = 123456789
LUCKY_SKIN_WINDOW_PLAYER_ID = 712345678
DEFAULT_PLAYER_REQUEST_MAX_QUEUED = 3
DEFAULT_PLAYER_REQUEST_INTERVAL_SECONDS = 1.2
DEFAULT_PLAYER_REQUEST_PAUSE_SECONDS = 60.0
DEFAULT_PLAYER_REQUEST_REPEAT_WINDOW_SECONDS = 600.0
DEFAULT_PLAYER_REQUEST_REPEAT_PAUSE_SECONDS = 300.0
CUSTOM_PLAYER_REQUEST_MAX_QUEUED = 5
CUSTOM_PLAYER_REQUEST_INTERVAL_SECONDS = 1.5
CUSTOM_PLAYER_REQUEST_PAUSE_SECONDS = 45.0
CUSTOM_PLAYER_REQUEST_REPEAT_WINDOW_SECONDS = 480.0
CUSTOM_PLAYER_REQUEST_REPEAT_PAUSE_SECONDS = 240.0
MAIN_BOT_ID = 111111111
DEFAULT_RED_PACKET_NOTICE_COOLDOWN = 60.0
TEAM_RESOURCE_THRESHOLD = 2000


def _load_module_from_path(name: str, path: Path) -> ModuleType:
    spec = spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _assert_default_push_unsubscribe(
    push_unsubscribe: PushUnsubscribeConfig,
) -> None:
    assert (
        push_unsubscribe.commands,
        push_unsubscribe.restore_commands,
    ) == (
        ["td", "退订"],
        ["订阅", "恢复订阅", "推送管理"],
    )
    assert "TD" in push_unsubscribe.hint
    assert "可查看本群推送订阅" in push_unsubscribe.group_hint


def _assert_default_docker_update(docker_update: DockerUpdateConfig) -> None:
    assert docker_update.check_on_startup
    assert docker_update.image == "murmansk5000/ironsbot:latest"
    assert docker_update.container_name == "ironsbot"
    assert docker_update.docker_socket_path == "/var/run/docker.sock"
    assert docker_update.watchtower_image == "containrrr/watchtower:latest"
    assert docker_update.watchtower_docker_api_version == "1.40"
    assert docker_update.timeout_seconds == DEFAULT_DOCKER_UPDATE_TIMEOUT_SECONDS
    assert (
        docker_update.handoff_timeout_seconds == DEFAULT_DOCKER_HANDOFF_TIMEOUT_SECONDS
    )
    assert docker_update.fallback_to_current_image_on_handoff_failure
    assert docker_update.registry_username == ""
    assert docker_update.registry_token == ""


def _assert_default_player_request_protection(
    protection: PlayerRequestProtectionConfig,
) -> None:
    assert protection.enabled
    assert protection.max_queued_queries == DEFAULT_PLAYER_REQUEST_MAX_QUEUED
    assert (
        protection.base_request_interval_seconds
        == DEFAULT_PLAYER_REQUEST_INTERVAL_SECONDS
    )
    assert protection.disconnect_pause_seconds == DEFAULT_PLAYER_REQUEST_PAUSE_SECONDS
    assert (
        protection.repeat_disconnect_window_seconds
        == DEFAULT_PLAYER_REQUEST_REPEAT_WINDOW_SECONDS
    )
    assert (
        protection.repeat_disconnect_pause_seconds
        == DEFAULT_PLAYER_REQUEST_REPEAT_PAUSE_SECONDS
    )
    assert protection.superuser_priority
    assert protection.superuser_bypass_pause


def _assert_default_file_logging(config: Settings) -> None:
    assert not config.bot.logging.file_enabled
    assert not config.bot.logging.error_file_enabled
    assert config.bot.logging.rotation == "00:00"
    assert config.bot.logging.retention == "30 days"
    assert config.bot.logging.compression is None


def _assert_example_bot_routing(config: Settings) -> None:
    routing = config.bot.onebot.routing
    assert not routing.enabled
    assert routing.default_bot == "main_bot"
    assert routing.bot_aliases == {
        "main_bot": MAIN_BOT_ID,
        "backup_bot": 222222222,
    }
    assert routing.groups == {
        "group_a": "main_bot",
        "group_b": "backup_bot",
    }
    assert routing.users == {
        "owner": "main_bot",
        "user_a": "backup_bot",
    }


def _assert_default_team_audit_welcome(config: Settings) -> None:
    team_audit = config.messaging.team_audit_welcome
    assert not team_audit.enabled
    assert "米米号" in team_audit.message
    assert team_audit.followup_enabled
    assert team_audit.followup_after_hours == DEFAULT_TEAM_AUDIT_FOLLOWUP_HOURS
    assert "退出本审核群" in team_audit.followup_message
    assert "还没有发送审核信息" not in team_audit.followup_message
    assert team_audit.final_followup_enabled
    assert (
        team_audit.final_followup_after_hours == DEFAULT_TEAM_AUDIT_FINAL_FOLLOWUP_HOURS
    )
    assert "仍然还在审核群" in team_audit.final_followup_message
    assert config.paths.runtime_state == Path("data/state/runtime_state.sqlite")


def _assert_example_rank_exclusions(config: Settings) -> None:
    exclusions = config.seer.rank.exclusions
    assert exclusions.taomee_internal_user_ids == DEFAULT_TAOMEE_INTERNAL_USER_IDS
    assert (
        exclusions.user_ids_by_rank["精灵图鉴"]
        == (DEFAULT_RANK_EXCLUSION_USER_IDS_BY_RANK["精灵图鉴"])
    )
    assert exclusions.user_ids_by_rank["成就点数"] == ()


def _assert_example_rank_page_refresh(config: RankPageRefreshConfig) -> None:
    assert "群星牌" in config.rank_keys
    assert "竞技段位" in config.rank_keys
    assert "狂野段位" in config.rank_keys
    assert "专家段位" in config.rank_keys
    assert "大师段位" in config.rank_keys
    assert config.target_limits == {}
    assert config.score_cutoffs["群星牌"] == DEFAULT_AUTOCARD_SCORE_CUTOFF
    assert config.stale_age_weight == DEFAULT_RANK_STALE_AGE_WEIGHT
    assert config.stale_age_max_multiplier == DEFAULT_RANK_STALE_AGE_MAX_MULTIPLIER
    assert config.pages_per_run == DEFAULT_RANK_REFRESH_PAGES_PER_RUN
    assert config.pages_per_run_min == DEFAULT_RANK_REFRESH_PAGES_PER_RUN_MIN
    assert config.interval_minutes == DEFAULT_RANK_REFRESH_INTERVAL_MINUTES
    assert (
        config.interval_offset_minutes == DEFAULT_RANK_REFRESH_INTERVAL_OFFSET_MINUTES
    )
    assert (
        config.schedule_jitter_seconds == DEFAULT_RANK_REFRESH_SCHEDULE_JITTER_SECONDS
    )
    assert (
        config.request_interval_seconds == DEFAULT_RANK_REFRESH_REQUEST_INTERVAL_SECONDS
    )
    assert config.request_jitter_seconds == DEFAULT_RANK_REFRESH_REQUEST_JITTER_SECONDS
    assert config.active_start == "07:30:00"
    assert config.active_end == "01:30:00"
    assert config.times == []


def _assert_example_bili_category_subscriptions(config: Settings) -> None:
    account = config.bilibili.category_subscriptions.accounts["example_account"]
    assert account.default_muted_categories == ["lottery", "winning"]
    assert account.categories["lottery"].label == "转发抽奖"
    assert account.categories["winning"].label == "中奖"
    assert account.categories["collaboration"].label == "联动"
    assert account.categories["creation"].label == "创作"
    assert "interaction" not in account.categories


def _assert_example_new_content(config: Settings) -> None:
    assert config.seer.new_content.expanded_categories == [
        "pet",
        "pet_skin",
        "skill",
        "achievement",
        "peak_pool",
        "peak_expert_pool",
        "peak_master_pool",
    ]
    assert (
        config.seer.new_content.auto_expand_max_items
        == DEFAULT_NEW_CONTENT_AUTO_EXPAND_MAX_ITEMS
    )


@pytest.mark.parametrize(
    ("toml_settings", "expected"),
    [
        ("", []),
        ("expanded_categories = []", []),
        ('expanded_categories = ["pet"]', ["pet"]),
    ],
)
def test_weekly_expansion_is_empty_unless_configured(
    tmp_path: Path, toml_settings: str, expected: list[str]
) -> None:
    path = tmp_path / "ironsbot.toml"
    path.write_text(f"[seer.new_content]\n{toml_settings}\n", encoding="utf-8")

    config = load_settings(path, env={}).seer.new_content

    assert config.expanded_categories == expected
    assert config.auto_expand_max_items == DEFAULT_NEW_CONTENT_AUTO_EXPAND_MAX_ITEMS


def _assert_example_identities(config: Settings) -> None:
    assert config.identities.groups["group_a"].qq == EXAMPLE_GROUP_A_ID
    assert config.identities.groups["group_b"].qq == EXAMPLE_GROUP_B_ID
    assert config.identities.users["owner"].qq == EXAMPLE_OWNER_ID
    assert config.identities.users["user_a"].qq == EXAMPLE_USER_A_ID


def test_example_config_parses() -> None:
    config = load_settings(ROOT / "config.example.toml")

    assert config.features.superuser_bypass
    _assert_example_identities(config)
    assert config.features.user_policy == {}
    assert config.ai.provider_order == ["deepseek"]
    assert config.ai.providers["deepseek"].models == ["deepseek-v4-pro"]
    assert "fire_manual" in config.ai.intent_actions
    assert config.ai.intent_actions["fire_manual"].promotion == "fire_manual"
    assert config.promotions["fire_manual"].append_to_push
    assert config.bilibili.accounts["example_account"].uid == EXAMPLE_BILI_ACCOUNT_UID
    assert config.bilibili.push.mode == "full"
    assert config.bilibili.push.accounts == ["example_account"]
    assert config.bilibili.push.modes == {}
    _assert_example_bili_category_subscriptions(config)
    assert config.bilibili.polling.windows[0].start == "07:00"
    assert "恭喜" in config.bilibili.filters.suppress_push_patterns
    assert config.messaging.meeting.commands == ["开播", "会议"]
    _assert_default_push_unsubscribe(config.messaging.push_unsubscribe)
    assert config.messaging.red_packet_notice.enabled
    assert (
        config.messaging.red_packet_notice.cooldown_seconds
        == DEFAULT_RED_PACKET_NOTICE_COOLDOWN
    )
    _assert_default_team_audit_welcome(config)
    assert config.seer.team_resource.commands == ["战队"]
    assert config.seer.lucky_skin_window == LuckySkinWindowConfig(time="00:02:00")
    assert config.paths.qq_state == Path("data/state/qq_state.sqlite")
    assert "autocard" in config.seer.player.sections
    assert config.seer.rank.display_limit == DEFAULT_RANK_DISPLAY_LIMIT
    assert config.seer.rank.max_display_limit == DEFAULT_RANK_MAX_DISPLAY_LIMIT
    assert config.seer.rank.display_limits == {}
    _assert_example_rank_exclusions(config)
    _assert_example_rank_page_refresh(config.seer.rank.page_refresh)
    assert config.seer.season.autocard_name == "群星牌赛季"
    assert config.seer.season.autocard_start_time is None
    assert config.seer.season.autocard_end_time is None
    _assert_example_new_content(config)
    assert config.operations.data_sync.on_startup
    _assert_example_bot_routing(config)
    assert not config.operations.data_sync.startup_trigger_remote_build
    assert config.operations.data_sync.sources["seerapi"].local_path
    assert config.operations.data_sync.sources["seerapi"].remote_build.enabled
    _assert_default_docker_update(config.operations.docker_update)
    assert config.paths.log_file == Path("logs/ironsbot.log")
    assert config.paths.error_log_file == Path("logs/ironsbot.error.log")
    _assert_default_file_logging(config)
    _assert_default_player_request_protection(config.seer.player.request_protection)
    assert config.bot.onebot.notice_priority == OneBotNoticePriorityConfig()
    remote_build_steps = config.operations.data_sync.sources[
        "seerapi"
    ].remote_build.steps
    assert [step.name for step in remote_build_steps] == [
        "refresh_official_sources",
        "refresh_unity_config",
        "sync_config_sources",
        "build_api_data",
        "build_ironsbot_data",
    ]
    assert remote_build_steps[-1].repository == "Murmansk-Seer/seerapi"
    assert remote_build_steps[-1].workflow_id == "build-seerapi-data-db.yml"
    assert [(step.inputs, step.force_inputs) for step in remote_build_steps] == [
        (
            {
                "force-update-assets": False,
                "force-update-config": False,
                "dispatch-api-data": False,
            },
            {"force-update-assets": True, "force-update-config": True},
        ),
        ({}, {}),
        ({"force": False}, {"force": True}),
        ({"debug_enabled": False, "force": False}, {"force": True}),
        ({"force": False}, {"force": True}),
    ]


def test_example_config_pet_config_defaults() -> None:
    config = load_settings(ROOT / "config.example.toml")

    assert config.pet_config.enabled
    assert config.pet_config.image_dir == Path("data/pet_configs")
    assert config.features.help.ignored_plugins == []


def test_example_config_has_no_unknown_fields() -> None:
    assert isinstance(load_settings(ROOT / "config.example.toml", env={}), Settings)


def test_scheduled_push_requires_stable_id() -> None:
    with pytest.raises(
        ValidationError, match="command message action requires a non-empty id"
    ):
        MessageAction(
            feature="text_push",
            messages=["私聊定时推送"],
            time="23:00",
        )

    with pytest.raises(ValidationError, match="id may only contain"):
        MessageAction(
            feature="text_push",
            id="每日 提醒",
            messages=["私聊定时推送"],
            time="23:00",
        )


def test_scheduled_push_rejects_legacy_hour_and_minute() -> None:
    with pytest.raises(ValidationError, match="hour"):
        MessageAction.model_validate(
            {
                "id": "daily",
                "messages": ["私聊定时推送"],
                "hour": 23,
                "minute": 5,
            }
        )


def test_scheduled_push_ids_are_globally_unique() -> None:
    with pytest.raises(ValidationError, match="消息 id 必须全局唯一: daily"):
        MessageConfig(
            messages=[
                MessageAction(
                    feature="text_push",
                    id="daily",
                    messages=["私聊定时推送"],
                    time="23:00",
                ),
                MessageAction(
                    feature="text_push",
                    id="daily",
                    messages=["群聊定时推送"],
                    time="23:00",
                ),
            ],
        )


def test_dynamic_message_commands_require_stable_ids() -> None:
    with pytest.raises(
        ValidationError,
        match="command message action requires a non-empty id",
    ):
        MessageAction(
            commands=["hello"],
            messages=["world"],
        )

    with pytest.raises(
        ValidationError,
        match="command message action id may only contain",
    ):
        MessageAction(
            id="daily reminder",
            commands=["hello"],
            messages=["world"],
        )


def test_message_actions_reject_removed_singular_message_field() -> None:
    with pytest.raises(ValidationError, match="message"):
        MessageAction.model_validate(
            {"id": "hello", "commands": ["hello"], "message": "world"}
        )


def test_outbound_rate_limit_requires_distinct_nonempty_windows() -> None:
    with pytest.raises(
        ValidationError,
        match=r"outbound_rate_limit\.windows must not be empty",
    ):
        OutboundRateLimitConfig(windows=[])

    window = OutboundRateLimitWindowConfig(
        window_seconds=60,
        max_messages=10,
    )
    with pytest.raises(
        ValidationError,
        match=r"contains duplicate window_seconds",
    ):
        OutboundRateLimitConfig(windows=[window, window])


def test_command_cooldown_rejects_unknown_message_placeholders() -> None:
    with pytest.raises(
        ValidationError,
        match=r"only supports \{remaining_seconds\}",
    ):
        CommandCooldownConfig(cooldown_message="{unknown}")


def test_command_cooldown_requires_distinct_default_windows() -> None:
    window = CommandCooldownWindowConfig(
        window_seconds=60,
        max_requests=3,
    )
    with pytest.raises(
        ValidationError,
        match=r"command_cooldown\.windows must not be empty",
    ):
        CommandCooldownConfig(windows=[])
    with pytest.raises(
        ValidationError,
        match=r"contains duplicate window_seconds",
    ):
        CommandCooldownConfig(windows=[window, window])


def test_bot_routing_config_accepts_aliases_and_numeric_bot_ids() -> None:
    config = OneBotRoutingConfig(
        enabled=True,
        default_bot="main_bot",
        bot_aliases={"main_bot": MAIN_BOT_ID},
        groups={"group_a": "main_bot", "987654321": MAIN_BOT_ID},
        users={"owner": "111111111"},
    )

    assert config.resolve_bot_reference("main_bot") == MAIN_BOT_ID
    assert config.resolve_bot_reference(str(MAIN_BOT_ID)) == MAIN_BOT_ID


def test_bot_routing_config_rejects_unknown_bot_alias() -> None:
    with pytest.raises(
        ValidationError,
        match=r"bot\.onebot\.routing\.groups\.group_a",
    ):
        OneBotRoutingConfig(
            enabled=True,
            bot_aliases={"main_bot": MAIN_BOT_ID},
            groups={"group_a": "missing_bot"},
        )


def test_rank_page_refresh_interval_offset_must_be_smaller_than_interval() -> None:
    with pytest.raises(ValidationError):
        RankPageRefreshConfig(interval_minutes=10, interval_offset_minutes=10)


def test_rank_page_refresh_min_pages_must_not_exceed_max_pages() -> None:
    with pytest.raises(ValidationError):
        RankPageRefreshConfig(pages_per_run=2, pages_per_run_min=3)


def test_rank_page_refresh_active_window_requires_start_and_end() -> None:
    with pytest.raises(ValidationError):
        RankPageRefreshConfig(active_start="07:30")


def test_missing_app_config_fails_without_mutating_disk(tmp_path: Path) -> None:
    config_path = tmp_path / "config" / "ironsbot.toml"
    with pytest.raises(ConfigFileNotFoundError, match="未找到 IronsBot 配置文件"):
        load_settings(config_path, env={})
    assert not config_path.exists()


def test_missing_app_config_error_explains_expected_path(tmp_path: Path) -> None:
    config_path = tmp_path / "config" / "ironsbot.toml"

    with pytest.raises(ConfigFileNotFoundError) as exc_info:
        load_settings(config_path, env={})

    assert str(config_path) in str(exc_info.value)
    assert CONFIG_ENV in str(exc_info.value)
    assert "config.example.toml" in str(exc_info.value)


def test_config_path_is_selected_by_single_environment_variable() -> None:
    config = load_settings(env={CONFIG_ENV: str(ROOT / "config.example.toml")})
    assert config.ai.providers["deepseek"].models == ["deepseek-v4-pro"]


def test_unknown_app_config_fields_are_ignored_with_paths(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
unknown_top_level = "value-that-must-not-be-logged"

[seer.player]
old_player_setting = true

[[messaging.messages]]
id = "hello"
commands = ["hello"]
messages = ["world"]
feature = "text_push"
unknown_command_field = true
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    assert config.messaging.command_actions[0].id == "hello"
    assert not hasattr(config, "unknown_top_level")
    assert "unknown_top_level" in caplog.text
    assert "value-that-must-not-be-logged" not in caplog.text
    assert "seer.player.old_player_setting" in caplog.text
    assert "messaging.messages[0].unknown_command_field" in caplog.text


@pytest.mark.parametrize("with_new_route", [False, True])
def test_onebot_routes_only_load_from_bot_namespace(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    with_new_route: bool,
) -> None:
    config_path = tmp_path / "routing.toml"
    new_route = (
        """
[bot.onebot.routing]
enabled = true
default_bot = "primary"
bot_aliases = { primary = 111111111 }
groups = { sample = "primary" }
"""
        if with_new_route
        else ""
    )
    config_path.write_text(
        new_route
        + """
[identities.groups]
sample = 222222222

[messaging.bot_routing]
enabled = true
default_bot = "retired-value-must-not-be-logged"
""",
        encoding="utf-8",
    )
    settings = load_settings(config_path, env={})
    assert settings.bot.onebot.routing.enabled is with_new_route
    assert settings.bot.onebot.routing.default_bot == (
        "primary" if with_new_route else None
    )
    assert "bot_routing" not in MessageConfig.model_fields
    assert "messaging.bot_routing" in caplog.text
    assert "retired-value-must-not-be-logged" not in caplog.text


def test_removed_pre_command_mention_settings_are_ignored_with_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[bot.matcher_priority]
ai_group_at = -10
bot_mention_block = -5

[messaging.command_cooldown]
mention_initial_window_seconds = 600.0
mention_initial_max_responses = 3
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    assert config.bot.onebot.notice_priority == OneBotNoticePriorityConfig()
    assert config.messaging.command_cooldown == CommandCooldownConfig()
    assert "bot.matcher_priority" in caplog.text
    assert "messaging.command_cooldown.mention_initial_window_seconds" in caplog.text
    assert "messaging.command_cooldown.mention_initial_max_responses" in caplog.text


def test_notice_priorities_preserve_explicit_order_and_ties(tmp_path: Path) -> None:
    config_path = tmp_path / "notice.toml"
    config_path.write_text(
        "[bot.onebot.notice_priority]\npoke_reply=2\nred_packet_notice=2\nteam_audit=1\n",
        encoding="utf-8",
    )
    priorities = load_settings(config_path).bot.onebot.notice_priority
    assert priorities.model_dump() == {
        "poke_reply": 2,
        "red_packet_notice": 2,
        "team_audit": 1,
    }


@pytest.mark.parametrize("field", ["poke_reply", "red_packet_notice", "team_audit"])
def test_notice_priorities_reject_negative_values(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        OneBotNoticePriorityConfig.model_validate({field: -1})


def test_unknown_fields_do_not_hide_invalid_known_fields(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[bot]
port = 0
old_bot_setting = true
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError) as exc_info:
        load_settings(config_path)

    assert exc_info.value.errors()[0]["loc"] == ("bot", "port")
    assert "bot.old_bot_setting" in caplog.text


def test_unified_message_actions_parse_as_toml_arrays_of_tables(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[[messaging.messages]]
id = "activity_link"
commands = ["activity"]
messages = ["activity link"]
feature = "web_activity"
at_user_ids = [123456789]

[[messaging.messages]]
id = "daily_reminder"
name = "Daily reminder"
time = "23:00"
messages = ["daily message"]
feature = "text_push"
at_user_ids = [123456789]
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)
    assert config.messaging.command_actions[0].id == "activity_link"
    assert config.messaging.command_actions[0].at_user_ids == [123456789]
    assert config.messaging.scheduled_actions[0].id == "daily_reminder"
    assert config.messaging.scheduled_actions[0].at_user_ids == [123456789]


def test_keyword_reply_actions_parse_and_register_features(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.groups]
main = 123456789

[features.group_policy]
main = ["chuchu_reply"]

[[messaging.messages]]
id = "chuchu_reply"
keywords = ["出出"]
messages = ["出出是蛆"]
feature = "chuchu_reply"
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    assert config.messaging.keyword_actions[0].keywords == ["出出"]
    assert config.messaging.command_feature_keys == frozenset({"chuchu_reply"})


def test_mention_reply_actions_use_identity_aliases_and_message_sequences(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.users.example]
qq = 234567890

[[messaging.mention_replies]]
id = "example_mention"
name = "Example mention"
users = ["example"]
messages = ["first", "second"]
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    assert config.messaging.mention_replies == [
        MessageMentionReplyAction(
            id="example_mention",
            name="Example mention",
            users=["example"],
            messages=["first", "second"],
        )
    ]


def test_mention_reply_ignores_removed_user_ids_field(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.users.example]
qq = 123456789

[[messaging.mention_replies]]
id = "legacy"
user_ids = [123456789]
users = ["example"]
messages = ["reply"]
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    assert config.messaging.mention_replies[0].users == ["example"]
    assert "messaging.mention_replies[0].user_ids" in caplog.text


def test_mention_reply_rejects_raw_ids_instead_of_identity_aliases(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[[messaging.mention_replies]]
id = "raw-id"
users = ["123456789"]
messages = ["reply"]
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="unknown identity user alias"):
        load_settings(config_path)


def test_message_command_feature_registers_for_bundle_and_group_policy(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.groups]
main = 123456789

[features.bundles]
standard = ["seerinfo_link"]

[features.group_policy]
main = ["standard"]

[[messaging.messages]]
id = "seerinfo_page"
commands = ["xm", "xrym"]
messages = ["https://seerinfo.yuyuqaq.cn/"]
feature = "seerinfo_link"
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)
    features = build_feature_service(
        config.features,
        frozenset(),
        command_features=config.messaging.command_feature_keys,
        schedule_features=config.messaging.schedule_feature_keys,
        references=config.platform_references,
    )

    assert config.messaging.command_feature_keys == frozenset({"seerinfo_link"})
    assert features.is_feature_allowed(
        ActorRef(Platform.ONEBOT, "999"),
        ConversationRef(Platform.ONEBOT, "group", "123456789"),
        "seerinfo_link",
    )


def test_message_schedule_feature_registers_for_user_policy(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.users]
owner = 123456789

[features.user_policy]
owner = ["custom_reminder"]

[[messaging.messages]]
id = "custom_reminder"
time = "23:00"
messages = ["remember"]
feature = "custom_reminder"
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    assert config.messaging.schedule_feature_keys == frozenset({"custom_reminder"})


def test_blacklist_feature_loads_user_and_group_aliases(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.groups]
blocked_group = 987654321

[identities.users]
blocked_user = 123456789

[features.group_policy]
blocked_group = ["blacklist"]

[features.user_policy]
blocked_user = ["blacklist"]
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    features = build_feature_service(
        config.features,
        config.superuser_ids,
        references=config.platform_references,
    )
    assert features.is_message_blocked(
        ActorRef(Platform.ONEBOT, "123456789"),
        ConversationRef(Platform.ONEBOT, "private", "123456789"),
    )
    assert features.is_message_blocked(
        ActorRef(Platform.ONEBOT, "1"),
        ConversationRef(Platform.ONEBOT, "group", "987654321"),
    )


def test_all_bundle_declares_custom_extension_feature(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.groups]
main = 123456789

[features.bundles]
all = ["private_extension"]

[features.group_policy]
main = ["all"]
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)
    features = build_feature_service(
        config.features,
        config.superuser_ids,
        references=config.platform_references,
    )

    assert features.is_feature_allowed(
        ActorRef(Platform.ONEBOT, "1"),
        ConversationRef(Platform.ONEBOT, "group", "123456789"),
        "private_extension",
    )


def test_onebot_config_references_accept_aliases_and_numeric_ids(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[bot]
superusers = ["owner", "300"]

[identities.groups]
main_group = 100

[identities.users]
owner = 200
at_user = 201

[features.bundles]
all = ["private_extension"]

[features.group_policy]
main_group = ["all"]

[features.user_policy]
owner = ["blacklist"]

[features.help]
poke_replies = { main_group = "group reply" }
poke_user_replies = { owner = "user reply" }

[bilibili.push.groups.main_group]
accounts = []

[bilibili.push.users.owner]
accounts = []

[bot.onebot.routing]
bot_aliases = { primary = 400 }

[bot.onebot.routing.groups]
main_group = "primary"

[bot.onebot.routing.users]
owner = "primary"

[[messaging.messages]]
id = "custom_command"
commands = ["custom"]
messages = ["custom reply"]
feature = "private_extension"
at_user_ids = ["at_user", "202"]

[[messaging.messages]]
id = "custom_schedule"
time = "12:00"
messages = ["scheduled reply"]
feature = "private_extension"
at_user_ids = ["at_user", 202]

[seer.rank]
display_limits = { main_group = 5 }

[seer.team_resource]
default_at_users = ["at_user", "202"]
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    assert config.superuser_ids == frozenset({200, 300})
    assert config.qq_references.resolve_groups(
        ["main_group", "100"],
        location="test.groups",
    ) == [100]
    assert config.qq_references.resolve_users(
        ["at_user", 202],
        location="test.users",
    ) == [201, 202]


@pytest.mark.parametrize(
    ("toml", "expected_path"),
    [
        (
            """
[features.group_policy]
unknown_group = ["seer"]
""",
            "features.group_policy.unknown_group",
        ),
        (
            """
[identities.groups]
"123" = 100
""",
            "identity aliases must be nonempty and nonnumeric",
        ),
        (
            """
[[messaging.messages]]
id = "custom_command"
commands = ["custom"]
messages = ["custom reply"]
feature = "text"
at_user_ids = ["unknown_user"]
""",
            "messaging.messages[0].at_user_ids[0]",
        ),
    ],
)
def test_invalid_onebot_config_reference_reports_exact_path(
    tmp_path: Path,
    toml: str,
    expected_path: str,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(toml.strip(), encoding="utf-8")

    with pytest.raises(ValidationError, match=re.escape(expected_path)):
        load_settings(config_path)


def test_unregistered_feature_policy_warns_with_exact_path(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.groups]
main = { qq = 200000201 }
[features.group_policy]
main = ["seer_player", "rank"]
""".strip(),
        encoding="utf-8",
    )

    settings = load_settings(config_path, env={})
    assert settings.features.group_policy["main"] == ["seer_player", "rank"]
    assert "features.group_policy.main[1]" in caplog.text


def test_unknown_bilibili_account_is_rejected_with_exact_path(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[bilibili.push.groups.main]
accounts = ["missing_account"]
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError) as exc_info:
        load_settings(config_path)

    assert exc_info.value.errors()[0]["loc"] == ("bilibili",)
    assert "bilibili.push.groups.main.accounts[0]" in str(exc_info.value)


def test_unknown_seer_section_is_rejected_with_exact_path(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[seer.player]
sections = ["basic", "unknown_section"]
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError) as exc_info:
        load_settings(config_path)

    assert exc_info.value.errors()[0]["loc"] == ("seer", "player", "sections")
    assert "seer.player.sections contains unknown section(s)" in str(exc_info.value)


def test_player_binding_uses_shared_qq_state_path(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[paths]
qq_state = "data/custom-player-state.sqlite"

[seer.player.binding]
change_cooldown_days = 5
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    assert config.paths.qq_state == Path("data/custom-player-state.sqlite")
    assert (
        config.seer.player.binding.change_cooldown_days
        == CUSTOM_PLAYER_BINDING_COOLDOWN_DAYS
    )


def test_cache_root_accepts_relative_and_absolute_paths(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[paths]
cache_root = "runtime-cache"
""".strip(),
        encoding="utf-8",
    )

    assert load_settings(config_path).paths.cache_root == Path("runtime-cache")

    absolute_root = tmp_path / "absolute-cache"
    config_path.write_text(
        f"""
[paths]
cache_root = "{absolute_root.as_posix()}"
""".strip(),
        encoding="utf-8",
    )

    assert load_settings(config_path).paths.cache_root == absolute_root


def test_removed_player_binding_field_is_ignored_with_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[seer.player.binding]
change_cooldown_hours = 72.0
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    assert (
        config.seer.player.binding.change_cooldown_days
        == DEFAULT_PLAYER_BINDING_COOLDOWN_DAYS
    )
    assert "seer.player.binding.change_cooldown_hours" in caplog.text


def test_removed_docker_restart_check_field_is_ignored_with_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[operations.docker_update]
check_on_restart = false
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    assert config.operations.docker_update == DockerUpdateConfig()
    assert "operations.docker_update.check_on_restart" in caplog.text


def test_player_background_refresh_loads(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[seer.player.background_refresh]
enabled = true
cache_ttl_seconds = 120.0
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path)

    assert config.seer.player.background_refresh.enabled
    assert (
        config.seer.player.background_refresh.cache_ttl_seconds == _REFRESH_TTL_SECONDS
    )


def test_player_background_refresh_defaults_disabled(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text("", encoding="utf-8")

    config = load_settings(config_path)

    assert not config.seer.player.background_refresh.enabled


def test_lucky_skin_window_resolves_user_alias_and_rejects_duplicates(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.users]
owner = 123456789

[seer.lucky_skin_window]
enabled = true
time = "0:2"
verify_onebot_history = true

[[seer.player_accounts]]
player_id = 712345678
name = "sample_account"

[[seer.lucky_skin_window.accounts]]
user = "owner"
account = "sample_account"
watched_skin_ids = [1400538]
""".strip(),
        encoding="utf-8",
    )

    account_password_env = f"{SEER_PASSWORD_ENV_PREFIX}{LUCKY_SKIN_WINDOW_PLAYER_ID}"
    env = {account_password_env: "secret"}
    config = load_settings(config_path, env=env)
    assert config.seer.lucky_skin_window.enabled
    assert config.seer.lucky_skin_window.verify_onebot_history
    assert config.seer.lucky_skin_window.time == "00:02:00"
    assert config.seer.lucky_skin_window.accounts[0].account == "sample_account"
    assert (
        config.player_accounts.resolve("sample_account", location="test").password
        == hashlib.md5(
            b"secret",
            usedforsecurity=False,
        ).hexdigest()
    )
    assert (
        config.qq_references.resolve_user(
            config.seer.lucky_skin_window.accounts[0].user,
            location="test",
        )
        == LUCKY_SKIN_WINDOW_OWNER_ID
    )

    config_path.write_text(
        config_path.read_text(encoding="utf-8")
        + """

[[seer.lucky_skin_window.accounts]]
user = 123456789
account = "sample_account"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="must not repeat a user"):
        load_settings(
            config_path,
            env={
                **env,
                f"{SEER_PASSWORD_ENV_PREFIX}712345679": "secret-2",
            },
        )


def test_lucky_skin_window_rejects_duplicate_configured_player_id(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.users]
owner = 123456789
friend = 987654321

[seer.lucky_skin_window]
enabled = true

[[seer.lucky_skin_window.accounts]]
user = "owner"
account = "sample_account"

[[seer.lucky_skin_window.accounts]]
user = "friend"
account = "sample_account"

[[seer.player_accounts]]
player_id = 712345678
name = "sample_account"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="must not repeat an account"):
        load_settings(
            config_path,
            env={
                (f"{SEER_PASSWORD_ENV_PREFIX}{LUCKY_SKIN_WINDOW_PLAYER_ID}"): "secret",
            },
        )


def test_lucky_skin_window_rejects_invalid_time(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[seer.lucky_skin_window]
time = "24:02"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="time must use HH:MM"):
        load_settings(config_path)


def test_lucky_skin_window_requires_dedicated_password(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[[seer.lucky_skin_window.accounts]]
user = 123456789
account = "sample_account"

[seer.lucky_skin_window]
enabled = true

[[seer.player_accounts]]
player_id = 712345678
name = "sample_account"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match=f"{SEER_PASSWORD_ENV_PREFIX}{LUCKY_SKIN_WINDOW_PLAYER_ID}",
    ):
        load_settings(config_path, env={})


def test_lucky_skin_window_requires_the_standard_account_password(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[[seer.lucky_skin_window.accounts]]
user = 123456789
account = "sample_account"

[seer.lucky_skin_window]
enabled = true

[[seer.player_accounts]]
player_id = 712345678
name = "sample_account"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match=f"{SEER_PASSWORD_ENV_PREFIX}{LUCKY_SKIN_WINDOW_PLAYER_ID}",
    ):
        load_settings(config_path, env={"OLD_PASSWORD_NAME": "secret"})


def test_lucky_skin_window_rejects_inline_credentials(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[[seer.lucky_skin_window.accounts]]
user = 123456789
account = "sample_account"
password = "secret"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match=r"seer\.lucky_skin_window\.accounts\[0\]\.password",
    ):
        load_settings(
            config_path,
            env={
                f"{SEER_PASSWORD_ENV_PREFIX}{LUCKY_SKIN_WINDOW_PLAYER_ID}": "secret",
            },
        )


def test_player_request_protection_loads(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[seer.player.request_protection]
max_queued_queries = 5
base_request_interval_seconds = 1.5
disconnect_pause_seconds = 45.0
repeat_disconnect_window_seconds = 480.0
repeat_disconnect_pause_seconds = 240.0
superuser_priority = false
superuser_bypass_pause = false
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path).seer.player.request_protection

    assert config.enabled
    assert config.max_queued_queries == CUSTOM_PLAYER_REQUEST_MAX_QUEUED
    assert (
        config.base_request_interval_seconds == CUSTOM_PLAYER_REQUEST_INTERVAL_SECONDS
    )
    assert config.disconnect_pause_seconds == CUSTOM_PLAYER_REQUEST_PAUSE_SECONDS
    assert (
        config.repeat_disconnect_window_seconds
        == CUSTOM_PLAYER_REQUEST_REPEAT_WINDOW_SECONDS
    )
    assert (
        config.repeat_disconnect_pause_seconds
        == CUSTOM_PLAYER_REQUEST_REPEAT_PAUSE_SECONDS
    )
    assert not config.superuser_priority
    assert not config.superuser_bypass_pause


def test_player_request_protection_defaults_are_safe(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text("", encoding="utf-8")

    config = load_settings(config_path).seer.player.request_protection

    _assert_default_player_request_protection(config)


def test_incomplete_unknown_ai_action_is_rejected_with_exact_path(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[ai.intent_actions.custom_action]
enabled = true
message = "hello"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError) as exc_info:
        load_settings(config_path)

    assert exc_info.value.errors()[0]["loc"] == ("ai",)
    assert "ai.intent_actions.custom_action:" in str(exc_info.value)
    assert "unknown AI intent action must configure" in str(exc_info.value)


def test_invalid_app_config_field_values_still_fail(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[seer.rank]
display_limit = "not an integer"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        load_settings(config_path)


def test_team_resource_config_accepts_runtime_subscription_defaults() -> None:
    config = TeamResourceConfig(
        times="08:30,23:00",  # type: ignore[arg-type]
        default_threshold=TEAM_RESOURCE_THRESHOLD,
        default_at_users="owner,1234567890",  # type: ignore[arg-type]
    )

    assert config.times == ["08:30:00", "23:00:00"]
    assert config.default_threshold == TEAM_RESOURCE_THRESHOLD
    assert config.default_at_users == ["owner", "1234567890"]


def test_environment_secrets_are_injected_into_single_settings_tree() -> None:
    env = {
        "ONEBOT_ACCESS_TOKEN": "token",
        "AI_KEY_DEEPSEEK": "sk-test",
        "SENDPIC_CNB_TOKEN": "cnb-token",
        "GITHUB_WORKFLOW_TOKEN": "gh-token",
    }

    settings = load_settings(ROOT / "config.example.toml", env=env)

    assert settings.bot.onebot_token == "token"
    assert settings.ai.providers["deepseek"].api_key == "sk-test"
    assert settings.messaging.sendpic.cnb_token == "cnb-token"
    assert settings.operations.data_sync.github_token == "gh-token"


def test_ai_provider_keys_are_injected_independently(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[ai]
provider_order = ["primary", "backup"]

[ai.providers.primary]
base_url = "https://primary.test/v1"
models = ["fast", "quality"]

[ai.providers.backup]
base_url = "https://backup.test/v1"
models = ["stable"]
""".strip(),
        encoding="utf-8",
    )

    settings = load_settings(
        config_path,
        env={"AI_KEY_PRIMARY": "first", "AI_KEY_BACKUP": "second"},
    )

    assert [name for name, _provider in settings.ai.configured_providers] == [
        "primary",
        "backup",
    ]
    assert settings.ai.providers["primary"].api_key == "first"
    assert settings.ai.providers["backup"].api_key == "second"


def test_legacy_ai_key_is_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text("[ai]", encoding="utf-8")

    with pytest.raises(ValueError, match="AI_KEY is retired"):
        load_settings(config_path, env={"AI_KEY": "legacy"})


def test_undeclared_ai_provider_key_is_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text("[ai]", encoding="utf-8")

    with pytest.raises(ValueError, match="undeclared providers: EXTRA"):
        load_settings(config_path, env={"AI_KEY_EXTRA": "secret"})


def test_player_accounts_resolve_names_and_hash_environment_passwords(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[[seer.player_accounts]]
player_id = 23456789
name = "worker_two"
aliases = ["worker alias", "测试无头"]
public = true

[operations.headless]
accounts = ["测试无头", "worker_two", 23456789]
""".strip(),
        encoding="utf-8",
    )

    plaintext = "worker secret"
    expected_digest = hashlib.md5(
        plaintext.encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()
    settings = load_settings(
        config_path,
        env={
            "SEER_PASSWORD_23456789": plaintext,
        },
    )

    worker = settings.player_accounts.resolve("测试无头", location="test")
    assert worker.name == "worker_two"
    assert worker.player_id == ADDITIONAL_HEADLESS_USER_ID
    assert worker.password == expected_digest
    assert settings.headless_accounts == (worker,)
    assert (
        settings.player_accounts.resolve_player_id("worker alias") == worker.player_id
    )

    hexadecimal_plaintext = "0123456789abcdef0123456789abcdef"
    hexadecimal_settings = load_settings(
        config_path,
        env={"SEER_PASSWORD_23456789": hexadecimal_plaintext},
    )
    assert (
        hexadecimal_settings.player_accounts.resolve(
            "worker_two",
            location="test",
        ).password
        == hashlib.md5(
            hexadecimal_plaintext.encode("utf-8"),
            usedforsecurity=False,
        ).hexdigest()
    )


def test_player_account_aliases_can_be_public_or_group_scoped(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.groups]
allowed_group = 123456789

[[seer.player_accounts]]
player_id = 23456789
name = "public_account"
aliases = ["公开账号"]
public = true

[[seer.player_accounts]]
player_id = 34567890
name = "private_account"
aliases = ["私有账号"]
public = false

[seer.player_account_aliases]
allowed_group = ["private_account"]
""".strip(),
        encoding="utf-8",
    )

    accounts = load_settings(config_path, env={}).player_accounts

    assert accounts.resolve_player_id("公开账号") == ADDITIONAL_HEADLESS_USER_ID
    assert accounts.resolve_player_id("public_account") == ADDITIONAL_HEADLESS_USER_ID
    assert accounts.resolve_player_id("私有账号") is None
    assert accounts.resolve_player_id("private_account") is None
    assert (
        accounts.resolve_player_id(
            "私有账号",
            conversation=ConversationRef(
                Platform.ONEBOT,
                "group",
                str(PLAYER_ALIAS_GROUP_ID),
            ),
        )
        == PRIVATE_ALIAS_PLAYER_ID
    )
    assert (
        accounts.resolve_player_id(
            "private_account",
            conversation=ConversationRef(
                Platform.ONEBOT,
                "group",
                str(PLAYER_ALIAS_GROUP_ID),
            ),
        )
        == PRIVATE_ALIAS_PLAYER_ID
    )
    assert (
        accounts.resolve_player_id(str(PRIVATE_ALIAS_PLAYER_ID))
        == PRIVATE_ALIAS_PLAYER_ID
    )


def test_player_account_alias_group_all_grants_every_private_account(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[identities.groups]
allowed_group = 123456789

[[seer.player_accounts]]
player_id = 23456789
name = "first_account"
aliases = ["第一个"]

[[seer.player_accounts]]
player_id = 34567890
name = "second_account"
aliases = ["第二个"]

[seer.player_account_aliases]
allowed_group = ["all"]
""".strip(),
        encoding="utf-8",
    )

    accounts = load_settings(config_path, env={}).player_accounts

    assert (
        accounts.resolve_player_id(
            "第一个",
            conversation=ConversationRef(
                Platform.ONEBOT,
                "group",
                str(PLAYER_ALIAS_GROUP_ID),
            ),
        )
        == ADDITIONAL_HEADLESS_USER_ID
    )
    assert (
        accounts.resolve_player_id(
            "second_account",
            conversation=ConversationRef(
                Platform.ONEBOT,
                "group",
                str(PLAYER_ALIAS_GROUP_ID),
            ),
        )
        == PRIVATE_ALIAS_PLAYER_ID
    )


def test_headless_account_requires_standard_password_environment(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[[seer.player_accounts]]
player_id = 23456789
name = "worker_two"

[operations.headless]
accounts = ["worker_two"]
""".strip(),
        encoding="utf-8",
    )
    with pytest.raises(
        ValueError,
        match=r"operations\.headless\.accounts\[0\].*SEER_PASSWORD_23456789",
    ):
        load_settings(config_path, env={})


def test_headless_accounts_reject_unknown_references(tmp_path: Path) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[[seer.player_accounts]]
player_id = 23456789
name = "worker_two"

[operations.headless]
accounts = ["missing_worker"]
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(
        ValidationError,
        match=r"operations\.headless\.accounts\[0\].*unknown player account",
    ):
        load_settings(config_path, env={})


def test_legacy_query_worker_is_ignored_with_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[[seer.player_accounts]]
player_id = 23456789
name = "worker_two"
query_worker = true
""".strip(),
        encoding="utf-8",
    )

    config = load_settings(config_path, env={})

    assert config.seer.player_accounts[0].name == "worker_two"
    assert "seer.player_accounts[0].query_worker" in caplog.text


def test_player_query_limits_reject_legacy_limit_field() -> None:
    with pytest.raises(ValidationError, match="other_target_action_daily_limit"):
        PlayerQueryLimitsConfig.model_validate(
            {"other_target_action_daily_limit": 1},
        )


def test_player_accounts_reject_inline_credentials(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[[seer.player_accounts]]
player_id = 23456789
name = "worker_two"
password = "md5-worker-2"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r"seer\.player_accounts\[0\]\.password"):
        load_settings(config_path, env={})


def test_player_accounts_require_unique_player_ids_and_aliases(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[[seer.player_accounts]]
player_id = 23456789
name = "worker_two"

[[seer.player_accounts]]
player_id = 23456789
name = "worker_three"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="repeats player_id"):
        load_settings(config_path, env={})

    config_path.write_text(
        """
[[seer.player_accounts]]
player_id = 23456789
name = "worker_two"
aliases = ["shared_alias"]

[[seer.player_accounts]]
player_id = 34567890
name = "shared_alias"
""".strip(),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="repeats player account name or alias"):
        load_settings(config_path, env={})

    config_path.write_text(
        """
[[seer.player_accounts]]
player_id = 23456789
name = "123456"
""".strip(),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="must not use a numeric name or alias"):
        load_settings(config_path, env={})


def test_docker_registry_token_must_be_set_in_environment(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[operations.docker_update]
registry_token = "registry-token"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="DOCKER_REGISTRY_TOKEN"):
        load_settings(config_path)


def test_docker_registry_credentials_read_from_environment(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "ironsbot.toml"
    config_path.write_text(
        """
[operations.docker_update]
""".strip(),
        encoding="utf-8",
    )

    settings = load_settings(
        config_path,
        env={
            "DOCKER_REGISTRY_USERNAME": "owner",
            "DOCKER_REGISTRY_TOKEN": "registry-token",
        },
    )

    docker_update = settings.operations.docker_update
    assert docker_update.registry_username == "owner"
    assert docker_update.registry_token == "registry-token"


def test_app_config_defaults_cover_runtime_services() -> None:
    app_config = load_settings(ROOT / "config.example.toml")

    assert app_config.ai.providers["deepseek"].models == ["deepseek-v4-pro"]
    assert app_config.ai.intent_actions
    assert app_config.seer.team_resource.commands == ["战队"]
    assert (
        app_config.features.help.hint_max_per_window == DEFAULT_HELP_HINT_MAX_PER_WINDOW
    )
    assert app_config.activity.lead_hours == [11, 1]
    assert not app_config.messaging.command_cooldown.enabled
    assert not app_config.messaging.outbound_rate_limit.enabled
    assert app_config.messaging.proactive_delivery == ProactiveDeliveryConfig()
    assert "seerapi" in app_config.operations.data_sync.sources
    assert (
        app_config.messaging.outbound_rate_limit.windows[0].max_messages
        == DEFAULT_OUTBOUND_MAX_MESSAGES
    )
    assert app_config.messaging.meeting.commands == ["开播", "会议"]
    assert "aliases" in app_config.operations.data_sync.sources
    assert app_config.paths.cache_root == Path("cache")
    assert (
        app_config.seer.render.final_cache_max_size_mb
        == DEFAULT_FINAL_RENDER_CACHE_MAX_SIZE_MB
    )
    assert (
        app_config.seer.render.native_timeout_seconds
        == DEFAULT_RENDER_NATIVE_TIMEOUT_SECONDS
    )
    assert (
        app_config.seer.render.asset_memory_max_size_mb
        == DEFAULT_ASSET_MEMORY_CACHE_MAX_SIZE_MB
    )
    assert (
        app_config.seer.render.asset_cache_max_size_mb
        == DEFAULT_ASSET_DISK_CACHE_MAX_SIZE_MB
    )
    assert (
        app_config.seer.render.asset_fetch_max_concurrent
        == DEFAULT_ASSET_FETCH_MAX_CONCURRENT
    )
    assert (
        app_config.seer.render.asset_negative_ttl_seconds
        == DEFAULT_ASSET_NEGATIVE_TTL_SECONDS
    )
