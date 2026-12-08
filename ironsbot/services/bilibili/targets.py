from dataclasses import dataclass, field

from ironsbot.core.bilibili import (
    BiliAccountCategorySubscriptionConfig,
    BiliConfig,
    BiliPushMode,
)
from ironsbot.core.feature_policy import FeatureService
from ironsbot.core.platform import (
    ActorRef,
    ConversationRef,
    Platform,
    private_conversation_for_actor,
)
from ironsbot.services.bilibili.accounts import (
    BiliAccountNames,
    configured_account_alias_lookup,
)
from ironsbot.services.bilibili.live_preview import (
    DEFAULT_LIVE_REMINDER_UIDS,
    LIVE_ALL_SUBSCRIPTION,
    LIVE_PREVIEW_CATEGORY,
    LIVE_REMINDER_PREFERENCE,
    live_subscription_key,
)
from ironsbot.services.bilibili.preferences import (
    BILI_STAGE_LABELS,
    BiliPushPreferenceStore,
    bili_all_subscription_key,
    bili_category_submenu_key,
    bili_category_subscription_key,
    bili_push_subscription_key,
    bili_push_subscription_label,
    bili_stage_subscription_key,
    normalize_push_mode_text,
    push_mode_label,
)
from ironsbot.services.messaging.subscription_options import (
    build_push_subscription_menu,
)
from ironsbot.services.messaging.subscriptions import (
    PushSubscriptionOption,
    PushSubscriptionRepository,
)

from .private_routes import BiliPrivateRoutes
from .target_models import BiliConfiguredTargets, BiliPushTargets, BiliTargetRule
from .target_rules import default_bili_target_rule

ACCOUNT_NAMES_UNAVAILABLE = (
    "❌ 暂时无法获取当前会话订阅账号的 B站公开昵称，请稍后重试。"
)
ACCOUNT_NAMES_MENU_WARNING = (
    "⚠️ 暂时无法刷新部分 B站公开昵称，以下账号使用缓存名称或 UID 显示。"
)


@dataclass(frozen=True, slots=True)
class BiliTargetService:
    config: BiliConfig
    features: FeatureService
    configured_targets: BiliConfiguredTargets
    preferences: BiliPushPreferenceStore
    unsubscribe_store: PushSubscriptionRepository
    account_names: BiliAccountNames = field(default_factory=BiliAccountNames)
    private_routes: BiliPrivateRoutes = field(default_factory=BiliPrivateRoutes)
    linked_group_rules: dict[ConversationRef, BiliTargetRule] = field(
        default_factory=dict,
        compare=False,
        repr=False,
    )

    def register_group_link(
        self,
        *,
        official_app_id: str,
        official_group_openid: str,
        onebot_group_id: str,
    ) -> None:
        source = ConversationRef(Platform.ONEBOT, "group", onebot_group_id)
        rule = self.configured_targets.group_rules.get(source)
        if rule is None:
            return
        target = ConversationRef(
            Platform.QQ_OFFICIAL,
            "group",
            official_group_openid,
            account_id=official_app_id,
        )
        self.linked_group_rules[target] = rule

    def configured_group_rules(self) -> dict[ConversationRef, BiliTargetRule]:
        return {
            **self.configured_targets.group_rules,
            **self.linked_group_rules,
        }

    def configured_user_rules(self) -> dict[ConversationRef, BiliTargetRule]:
        configured = dict(self.configured_targets.private_rules)
        return {
            **{
                self.private_routes.resolve(source): rule
                for source, rule in configured.items()
            },
            **configured,
        }

    def push_group_rules(self) -> dict[ConversationRef, BiliTargetRule]:
        default_rule = default_bili_target_rule(self.config)
        configured = self.configured_group_rules()
        return {
            conversation: configured.get(conversation, default_rule)
            for conversation in self.features.conversations_for_feature("bili_push")
        }

    def push_user_rules(self) -> dict[ConversationRef, BiliTargetRule]:
        default_rule = default_bili_target_rule(self.config)
        configured = self.configured_user_rules()
        return {
            conversation: configured.get(conversation, default_rule)
            for conversation in (
                self.private_routes.resolve(private_conversation_for_actor(actor))
                for actor in self.features.private_actors_for_feature("bili_push")
            )
        }

    def monitored_uids(self) -> list[int]:
        uids = set(default_bili_target_rule(self.config).uids)
        for rule in [
            *self.configured_group_rules().values(),
            *self.configured_user_rules().values(),
        ]:
            uids.update(rule.uids)
        return [uid for uid in sorted(uids) if uid > 0]

    def query_uids(
        self,
        actor: ActorRef,
        conversation: ConversationRef,
    ) -> list[int]:
        """Resolve readable Bilibili accounts for one platform conversation.

        TOML account-target mappings are resolved to typed platform and bot
        account references at the configuration boundary.
        """

        private_superuser_query = (
            conversation.kind == "private" and self.features.is_actor_superuser(actor)
        )
        if not (
            self.features.is_feature_allowed(actor, conversation, "bili_query")
            or private_superuser_query
        ):
            return []

        if conversation.kind == "group":
            return self._query_group_uids(conversation)
        if conversation.kind == "private":
            return self._query_private_uids(actor)
        return []

    def _query_group_uids(self, conversation: ConversationRef) -> list[int]:
        rule = self.configured_group_rules().get(conversation)
        return sorted((rule or default_bili_target_rule(self.config)).uids)

    def _query_private_uids(self, actor: ActorRef) -> list[int]:
        rule = self.configured_user_rules().get(private_conversation_for_actor(actor))
        if rule is not None:
            return sorted(rule.uids)
        return self.monitored_uids()

    def can_conversation_query_history(self, conversation: ConversationRef) -> bool:
        """Whether recipients of a push can use the ``动态`` history command."""

        if conversation.kind == "group":
            return self.features.conversation_has_feature(conversation, "bili_query")
        if conversation.kind == "private":
            return self.features.is_actor_feature_allowed(
                ActorRef(
                    conversation.platform,
                    conversation.id,
                    account_id=conversation.account_id,
                ),
                "bili_query",
            )
        return False

    def _rules_for_conversation(
        self,
        conversation: ConversationRef,
    ) -> dict[ConversationRef, BiliTargetRule] | None:
        if conversation.kind == "group":
            return self.push_group_rules()
        if conversation.kind == "private":
            return self.push_user_rules()
        return None

    def mode_for_uid(
        self,
        conversation: ConversationRef,
        uid: int,
    ) -> BiliPushMode | None:
        rules = self._rules_for_conversation(conversation)
        if rules is None:
            return None
        rule = rules.get(conversation)
        if rule is None or uid not in rule.uids:
            return None
        return (
            self.preferences.get_mode(conversation, uid)
            or rule.mode_for_uid(uid)
            or rule.default_mode
        )

    def mode_display_for_uid(
        self,
        conversation: ConversationRef,
        uid: int,
    ) -> str | None:
        rule = self.target_rule(conversation)
        if rule is None or uid not in rule.uids:
            return None
        runtime_mode = self.preferences.get_mode(conversation, uid)
        if runtime_mode is not None:
            return f"已自定义（{push_mode_label(runtime_mode)}）"
        configured_mode = rule.configured_mode_for_uid(uid)
        if configured_mode is not None:
            return f"配置（{push_mode_label(configured_mode)}）"
        return f"默认（{push_mode_label(rule.default_mode)}）"

    def target_rule(
        self,
        conversation: ConversationRef,
    ) -> BiliTargetRule | None:
        rules = self._rules_for_conversation(conversation)
        return None if rules is None else rules.get(conversation)

    def subscription_options(
        self,
        conversation: ConversationRef,
    ) -> list[PushSubscriptionOption]:
        rule = self.target_rule(conversation)
        if rule is None or not rule.uids:
            return []

        unsubscribed = self.unsubscribe_store.unsubscribed_keys(conversation)
        return [
            *[
                PushSubscriptionOption(
                    key=(key := bili_all_subscription_key(stage)),
                    label=f"所有B站{label}",
                    feature="bili_push",
                    unsubscribed=key in unsubscribed,
                    group_superuser_only=stage == "link",
                )
                for stage, label in BILI_STAGE_LABELS.items()
            ],
            PushSubscriptionOption(
                LIVE_ALL_SUBSCRIPTION,
                "所有B站直播提醒",
                "bili_push",
                unsubscribed=LIVE_ALL_SUBSCRIPTION in unsubscribed,
            ),
        ] + [
            PushSubscriptionOption(
                key=bili_push_subscription_key(uid),
                label=self._subscription_label(uid),
                feature="bili_push",
                unsubscribed=all(
                    bili_stage_subscription_key(uid, stage) in unsubscribed
                    for stage in BILI_STAGE_LABELS
                )
                and not self.live_enabled(conversation, uid),
                submenu_key=bili_category_submenu_key(uid),
            )
            for uid in sorted(rule.uids)
        ]

    def subscription_submenu(
        self,
        conversation: ConversationRef,
        option: PushSubscriptionOption,
        *,
        read_only: bool,
    ) -> tuple[list[PushSubscriptionOption], str] | None:
        if option.submenu_key is None:
            return None
        uid = _subscription_uid(option.submenu_key)
        if uid is None or self.mode_for_uid(conversation, uid) is None:
            return None
        config = self.category_config_for_uid(uid)
        title = f"📺【{self.account_display_name(uid)} 推送设置】"
        options = [
            *[
                PushSubscriptionOption(
                    key=bili_stage_subscription_key(uid, stage),
                    label=label,
                    feature="bili_push",
                    unsubscribed=self.unsubscribe_store.is_unsubscribed(
                        conversation, bili_stage_subscription_key(uid, stage)
                    ),
                    group_superuser_only=stage == "link",
                )
                for stage, label in BILI_STAGE_LABELS.items()
            ],
            PushSubscriptionOption(
                live_subscription_key(uid),
                "直播提醒",
                "bili_push",
                unsubscribed=not self.live_enabled(
                    conversation, uid, include_global=False
                ),
            ),
            PushSubscriptionOption(
                bili_category_subscription_key(uid, LIVE_PREVIEW_CATEGORY),
                "直播预告",
                "bili_push",
                unsubscribed=self._category_muted(
                    conversation, uid, LIVE_PREVIEW_CATEGORY
                ),
            ),
            *[
                PushSubscriptionOption(
                    key=bili_category_subscription_key(uid, category),
                    label=definition.label,
                    feature="bili_push",
                    unsubscribed=self._category_muted(conversation, uid, category),
                )
                for category, definition in (
                    config.categories.items() if config else ()
                )
                if category != LIVE_PREVIEW_CATEGORY
            ],
        ]
        return options, build_push_subscription_menu(
            title=title,
            options=options,
            read_only=read_only,
            conversation_kind=conversation.kind,
        )

    def toggle_subscription(
        self,
        conversation: ConversationRef,
        option: PushSubscriptionOption,
    ) -> str | None:
        if option.key.startswith("bili_live:"):
            raw_uid = option.key.removeprefix("bili_live:")
            if (
                not raw_uid.isdecimal()
                or self.mode_for_uid(conversation, int(raw_uid)) is None
            ):
                return "订阅选项已调整，请重新打开 TD。"
            uid = int(raw_uid)
            muted = self.live_enabled(conversation, uid, include_global=False)
            self.preferences.set_category_muted(
                conversation,
                uid,
                LIVE_REMINDER_PREFERENCE,
                muted=muted,
            )
            if muted:
                self.unsubscribe_store.unsubscribe(
                    conversation, option.key, option.feature
                )
            else:
                self.unsubscribe_store.restore(conversation, option.key)
            return f"已{'退订' if muted else '恢复订阅'}：直播提醒。"
        parsed = _category_subscription(option.key)
        if parsed is None:
            return self._toggle_media_subscription(conversation, option)
        uid, category = parsed
        config = self.category_config_for_uid(uid)
        if category != LIVE_PREVIEW_CATEGORY and (
            config is None or category not in config.categories
        ):
            return "订阅选项已调整，请重新打开 TD。"
        muted = not self._category_muted(conversation, uid, category)
        self.preferences.set_category_muted(
            conversation,
            uid,
            category,
            muted=muted,
        )
        action = "退订" if muted else "恢复订阅"
        label = (
            "直播预告"
            if category == LIVE_PREVIEW_CATEGORY
            else config.categories[category].label
            if config
            else category
        )
        return f"已{action}：{label}。"

    def live_enabled(
        self, conversation: ConversationRef, uid: int, *, include_global: bool = True
    ) -> bool:
        if self.mode_for_uid(conversation, uid) is None:
            return False
        if include_global and self.unsubscribe_store.is_unsubscribed(
            conversation, LIVE_ALL_SUBSCRIPTION
        ):
            return False
        muted = self.preferences.category_muted(
            conversation, uid, LIVE_REMINDER_PREFERENCE
        )
        return not muted if muted is not None else uid in DEFAULT_LIVE_REMINDER_UIDS

    def live_targets(self, uid: int) -> list[ConversationRef]:
        return list(
            dict.fromkeys(
                conversation
                for conversation in (*self.push_group_rules(), *self.push_user_rules())
                if self.live_enabled(conversation, uid)
                and not self.features.conversation_has_feature(
                    conversation, "blacklist"
                )
                and (
                    conversation.kind != "private"
                    or not self.features.actor_has_feature(
                        ActorRef(
                            conversation.platform,
                            conversation.id,
                            account_id=conversation.account_id,
                        ),
                        "blacklist",
                    )
                )
            )
        )

    def _toggle_media_subscription(
        self,
        conversation: ConversationRef,
        option: PushSubscriptionOption,
    ) -> str | None:
        parsed = _media_subscription(option.key)
        if parsed is None:
            return None
        uid, media = parsed
        if (
            media not in BILI_STAGE_LABELS
            or self.mode_for_uid(conversation, uid) is None
        ):
            return None
        if self.unsubscribe_store.is_unsubscribed(conversation, option.key):
            self.unsubscribe_store.restore(conversation, option.key)
            return f"已恢复订阅：{option.label}。"
        self.unsubscribe_store.unsubscribe(conversation, option.key, option.feature)
        return f"已退订：{option.label}。"

    async def prepare_account_names(
        self,
        conversation: ConversationRef,
    ) -> str | None:
        rule = self.target_rule(conversation)
        if rule is None:
            return None
        if await self.account_names.refresh(rule.uids):
            return None
        return ACCOUNT_NAMES_UNAVAILABLE

    async def prepare_subscription_labels(
        self,
        conversation: ConversationRef,
    ) -> str | None:
        if await self.prepare_account_names(conversation) is None:
            return None
        return ACCOUNT_NAMES_MENU_WARNING

    async def account_summary(
        self,
        conversation: ConversationRef,
    ) -> str:
        lines = ["📺【B站账号】"]
        rule = self.target_rule(conversation)
        if rule is None:
            lines.append("当前会话未开启 B站推送。")
            return "\n".join(lines)
        if error := await self.prepare_account_names(conversation):
            lines.append(error)
            return "\n".join(lines)

        unsubscribed = self.unsubscribe_store.unsubscribed_keys(conversation)
        scope = "当前群" if conversation.kind == "group" else "当前私聊"
        lines.append(f"{scope}订阅：")
        for uid in sorted(rule.uids):
            mode_display = self.mode_display_for_uid(conversation, uid)
            muted = [
                label
                for stage, label in BILI_STAGE_LABELS.items()
                if bili_stage_subscription_key(uid, stage) in unsubscribed
                or bili_all_subscription_key(stage) in unsubscribed
            ]
            if not self.live_enabled(conversation, uid):
                muted.append("直播提醒")
            if self._category_muted(conversation, uid, LIVE_PREVIEW_CATEGORY):
                muted.append("直播预告")
            td_text = f"，已退订：{'、'.join(muted)}" if muted else ""
            account_name = self.account_names.name_for_uid(uid)
            if account_name is None:
                return "\n".join([*lines, ACCOUNT_NAMES_UNAVAILABLE])
            lines.append(f"- {account_name}：{mode_display}{td_text}")
        manager = "群主/管理员可发送" if conversation.kind == "group" else "可发送"
        lines.append(f"{manager}：B站推送模式 <账号别名|公开昵称|UID> <内容|链接|默认>")
        return "\n".join(lines)

    async def update_push_mode(  # noqa: PLR0911 - command errors return directly
        self,
        conversation: ConversationRef,
        account_ref: str,
        raw_mode: str,
    ) -> str:
        if not account_ref.strip() or not raw_mode.strip():
            return _push_mode_usage()

        rule = self.target_rule(conversation)
        if rule is None:
            return "❌ 当前会话未开启 B站推送。"

        configured_aliases = configured_account_alias_lookup(
            self.config,
            rule.aliases,
        )
        uid = configured_aliases.resolve_alias(account_ref).unique_value
        if uid is None:
            uid = (
                self.account_names.public_name_alias_lookup(
                    rule.uids,
                )
                .resolve_alias(account_ref)
                .unique_value
            )
        if uid is None:
            if error := await self.prepare_account_names(conversation):
                return error
            uid = (
                self.account_names.public_name_alias_lookup(
                    rule.uids,
                )
                .resolve_alias(account_ref)
                .unique_value
            )
        if uid is None or self.mode_for_uid(conversation, uid) is None:
            return "❌ 当前会话没有订阅该 B站账号。\n可发送“B站账号”查看当前会话订阅。"

        try:
            mode = normalize_push_mode_text(raw_mode)
        except ValueError:
            return _push_mode_usage()

        if mode is None:
            self.preferences.clear_mode(conversation, uid)
        else:
            self.preferences.set_mode(conversation, uid, mode)

        effective_display = self.mode_display_for_uid(conversation, uid)
        scope = "当前群" if conversation.kind == "group" else "当前私聊"
        await self.account_names.refresh([uid])
        account_name = self.account_names.name_for_uid(uid)
        account_text = f"“{account_name}”" if account_name else ""
        if mode is None:
            return (
                f"已恢复{scope} B站账号{account_text}的默认推送方式。\n"
                f"当前生效模式：{effective_display}。"
            )
        return (
            f"已设置{scope} B站账号{account_text}的推送模式："
            f"{push_mode_label(mode)}。\n"
            f"当前生效模式：{effective_display}。"
        )

    def push_targets_for_uid(self, uid: int) -> BiliPushTargets:
        return self.push_targets_for_dynamic(uid)

    def stage_eligible(
        self,
        conversation: ConversationRef,
        uid: int,
        stage: str,
        categories: tuple[str, ...],
    ) -> bool:
        targets = self.push_targets_for_dynamic(uid, categories=categories)
        full = (*targets.full_group_conversations, *targets.full_private_conversations)
        if stage == "link":
            return conversation in (
                *full,
                *targets.link_group_conversations,
                *targets.link_private_conversations,
            )
        return conversation in full

    def push_targets_for_dynamic(
        self,
        uid: int,
        *,
        categories: tuple[str, ...] = (),
    ) -> BiliPushTargets:
        full_group_conversations: list[ConversationRef] = []
        link_group_conversations: list[ConversationRef] = []
        for conversation in self.push_group_rules():
            mode = self.mode_for_uid(conversation, uid)
            if not self._categories_allowed(conversation, uid, categories):
                continue
            if mode == "full":
                full_group_conversations.append(conversation)
            elif mode == "link":
                link_group_conversations.append(conversation)

        full_private_conversations: list[ConversationRef] = []
        link_private_conversations: list[ConversationRef] = []
        for conversation in self.push_user_rules():
            mode = self.mode_for_uid(conversation, uid)
            if not self._categories_allowed(conversation, uid, categories):
                continue
            if mode == "full":
                full_private_conversations.append(conversation)
            elif mode == "link":
                link_private_conversations.append(conversation)

        return BiliPushTargets(
            full_group_conversations=list(dict.fromkeys(full_group_conversations)),
            link_group_conversations=list(dict.fromkeys(link_group_conversations)),
            full_private_conversations=list(dict.fromkeys(full_private_conversations)),
            link_private_conversations=list(dict.fromkeys(link_private_conversations)),
        )

    def category_config_for_uid(
        self,
        uid: int,
    ) -> BiliAccountCategorySubscriptionConfig | None:
        """Return category rules for one configured account, if any."""
        if not self.config.category_subscriptions.enabled:
            return None
        for (
            alias,
            category_config,
        ) in self.config.category_subscriptions.accounts.items():
            account = self.config.accounts.get(alias)
            if account is not None and account.uid == uid:
                return category_config
        return None

    def suppress_patterns_for_uid(self, uid: int) -> list[str]:
        """Category-managed accounts decide delivery per category, not globally."""

        return (
            []
            if self.category_config_for_uid(uid) is not None
            else list(self.config.filters.suppress_push_patterns)
        )

    def _categories_allowed(
        self,
        conversation: ConversationRef,
        uid: int,
        categories: tuple[str, ...],
    ) -> bool:
        if LIVE_PREVIEW_CATEGORY in categories and self._category_muted(
            conversation, uid, LIVE_PREVIEW_CATEGORY
        ):
            return False
        config = self.category_config_for_uid(uid)
        if config is None or not categories:
            return True
        return any(
            not self._category_muted(conversation, uid, category)
            for category in categories
        )

    def _category_muted(
        self,
        conversation: ConversationRef,
        uid: int,
        category: str,
    ) -> bool:
        if category == LIVE_PREVIEW_CATEGORY:
            return bool(self.preferences.category_muted(conversation, uid, category))
        configured = self.category_config_for_uid(uid)
        if configured is None or category not in configured.categories:
            return False
        stored = self.preferences.category_muted(conversation, uid, category)
        if stored is not None:
            return stored
        return category in configured.default_muted_categories

    def _subscription_label(self, uid: int) -> str:
        return bili_push_subscription_label(uid, self.account_display_name(uid))

    def account_display_name(self, uid: int) -> str | None:
        configured = self.category_config_for_uid(uid)
        return self.account_names.name_for_uid(uid) or (
            configured.label if configured is not None else None
        )


def _push_mode_usage() -> str:
    return (
        "用法：B站推送模式 <账号别名|公开昵称|UID> <内容|链接|默认>\n"
        "例：B站推送模式 赛尔号官号 链接\n"
        "例：B站推送模式 赛尔号官号 内容\n"
        "例：B站推送模式 赛尔号官号 默认"
    )


def _subscription_uid(key: str) -> int | None:
    prefix = "bili_category:"
    if not key.startswith(prefix) or ":" in key.removeprefix(prefix):
        return None
    try:
        return int(key.removeprefix(prefix))
    except ValueError:
        return None


def _category_subscription(key: str) -> tuple[int, str] | None:
    prefix = "bili_category:"
    if not key.startswith(prefix):
        return None
    raw_uid, separator, category = key.removeprefix(prefix).partition(":")
    if not separator or not category:
        return None
    try:
        return int(raw_uid), category
    except ValueError:
        return None


def _media_subscription(key: str) -> tuple[int, str] | None:
    prefix = "bili_media:"
    if not key.startswith(prefix):
        return None
    raw_uid, separator, media = key.removeprefix(prefix).partition(":")
    if not separator or not media:
        return None
    try:
        return int(raw_uid), media
    except ValueError:
        return None
