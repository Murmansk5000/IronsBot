# SPDX-License-Identifier: MIT
"""Build portable Bilibili dynamic bodies for queries and delivery."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ironsbot.core.outbound import OutboundMessage
from ironsbot.services.bilibili.image_messages import (
    prepare_dynamic_image_message,
    render_dynamic_image_message,
)
from ironsbot.services.bilibili.parser import dynamic_delivery_content

if TYPE_CHECKING:
    from ironsbot.services.messaging.image_collage import ImageCollageService

_LOGGER = logging.getLogger(__name__)


def render_dynamic_text_message(
    item: dict[str, Any],
    content_override: str | None = None,
) -> OutboundMessage | None:
    """Render dynamic body text independently from source images."""
    try:
        content = (content_override or dynamic_delivery_content(item)).strip()
    except (TypeError, ValueError, KeyError):
        _LOGGER.exception("failed to render Bilibili dynamic text")
        return None
    return OutboundMessage.from_text(content) if content else None


def render_dynamic_content_message(
    item: dict[str, Any],
    content_override: str | None = None,
) -> OutboundMessage | None:
    """Render the complete portable body used by interactive history queries."""
    text = render_dynamic_text_message(item, content_override)
    images = render_dynamic_image_message(item)
    parts = (
        *(text.parts if text is not None else ()),
        *(images.parts if images is not None else ()),
    )
    return OutboundMessage(parts) if parts else None


async def prepare_dynamic_content_messages(
    item: dict[str, Any],
    content_override: str | None,
    collage: ImageCollageService | None,
    *,
    combine_images: bool = True,
) -> tuple[OutboundMessage, ...]:
    text = render_dynamic_text_message(item, content_override)
    images = await prepare_dynamic_image_message(
        item,
        collage,
        combine_images=combine_images,
    )
    return tuple(part for part in (text, images) if part is not None)
