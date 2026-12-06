# SPDX-License-Identifier: MIT
"""Command contracts owned by the pet-configuration query domain."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Literal

from ironsbot.core.affix_commands import AffixCommand
from ironsbot.core.command_catalog import (
    CommandAccess,
    CommandContract,
    parsed_command_input_matcher,
)
from ironsbot.core.features import Feature
from ironsbot.services.seer.query_commands import is_reserved_query

if TYPE_CHECKING:
    from ironsbot.config.models.pet_config import PetConfigConfig
    from ironsbot.core.command_catalog import CommandContext
    from ironsbot.core.feature_policy import FeatureService


@dataclass(frozen=True, slots=True)
class PetConfigRouting:
    config: PetConfigConfig
    features: FeatureService

    def image_allowed(self, context: CommandContext) -> bool:
        return self.config.enabled and self.features.is_feature_allowed(
            context.actor, context.conversation, Feature.PET_CONFIG.value
        )

    def notice_allowed(self, context: CommandContext) -> bool:
        return (
            bool(self.config.deny_message.strip())
            and context.is_group
            and self.features.conversation_has_feature(
                context.conversation, Feature.DENY_PET_CONFIG.value
            )
            and self.features.is_feature_allowed(
                context.actor, context.conversation, Feature.DENY_PET_CONFIG.value
            )
        )

    def select(self, context: CommandContext) -> Literal["image", "notice"] | None:
        for route in self.config.route_priority:
            if (route == "image" and self.image_allowed(context)) or (
                route == "notice" and self.notice_allowed(context)
            ):
                return route
        return None

    def available(self, context: CommandContext) -> bool:
        return self.select(context) is not None


def pet_config_input(image_commands: frozenset[str] = frozenset()) -> AffixCommand:
    return AffixCommand(
        ("精灵配置", "配置"),
        ("配置",),
        reject=partial(is_reserved_query, image_commands=image_commands),
    )


def pet_config_command_contracts(
    *,
    enabled: bool,
    image_commands: frozenset[str] = frozenset(),
    routing: PetConfigRouting | None = None,
) -> tuple[CommandContract, ...]:
    """Describe direct pet-configuration commands when the domain is enabled."""

    notice_enabled = routing is not None and bool(routing.config.deny_message.strip())
    if not (enabled or notice_enabled):
        return ()
    access = (
        *(
            (CommandAccess(features_any=(Feature.PET_CONFIG.value,)),)
            if enabled
            else ()
        ),
        *(
            (
                CommandAccess(
                    scope="group", features_any=(Feature.DENY_PET_CONFIG.value,)
                ),
            )
            if notice_enabled
            else ()
        ),
    )
    return (
        CommandContract(
            id="pet_config.query",
            plugin_id="pet_config",
            section="查询",
            examples=("雷伊配置", "配置雷伊", "4923配置"),
            description="查询已收录的精灵配置图",
            access=access,
            visible=routing.available if routing is not None else None,
            show_in_poke=True,
            routing_matcher=parsed_command_input_matcher(
                pet_config_input(image_commands)
            ),
        ),
    )
