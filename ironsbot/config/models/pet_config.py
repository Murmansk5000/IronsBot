# SPDX-License-Identifier: MIT
from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict


class PetConfigConfig(BaseModel):
    """Configuration for locally maintained pet build images."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    image_dir: Path = Path("data/pet_configs")
    route_priority: (
        tuple[Literal["image"], Literal["notice"]]
        | tuple[Literal["notice"], Literal["image"]]
    ) = ("image", "notice")
    deny_message: str = ""
