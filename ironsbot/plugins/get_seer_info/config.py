# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path

from nonebot import get_plugin_config
from pydantic import BaseModel, Field

from ironsbot.weekly_content.index import NewContentCategory


class Config(BaseModel):
    weekly_content_local_path: Path | None = None
    weekly_content_expanded_categories: list[NewContentCategory] = Field(
        default_factory=list,
    )
    weekly_content_preview_max_items: int = Field(default=5, ge=0)
    weekly_content_group_categories: dict[int, list[NewContentCategory]] = Field(
        default_factory=dict,
    )
    render_cache_dir: Path | None = None
    render_cache_max_size_mb: int = 200
    render_cache_clear_on_startup: bool = True


plugin_config = get_plugin_config(Config)
