# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-render asset quality and final-cache eligibility."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from ironsbot.services.seer.asset_diagnostics import AssetWait, asset_wait
from ironsbot.services.seer.images import (
    ImageKind,
    ImageSourceError,
    MissingImageRepositoryError,
    placeholder_image,
    validate_image_data,
)
from ironsbot.services.seer.render_cache import RenderCacheEntry
from ironsbot.services.seer.render_pipeline import (
    current_render,
    mark_render_degraded,
    publish_render_cache,
)

if TYPE_CHECKING:
    from ironsbot.services.seer.images import SeerImageSource
    from ironsbot.services.seer.render_cache import RenderCache

logger = logging.getLogger(__name__)


def _record_asset_issue(detail: str) -> str:
    if (execution := current_render.get()) is not None:
        execution.asset_issues.append(detail)
        return f"出图编号={execution.trace_id}，{detail}"
    logger.warning("Render asset issue: render=未确定 %s", detail)
    return detail


def _validated_alternative(data: bytes | None) -> bytes | None:
    if data:
        try:
            validate_image_data(data)
        except ImageSourceError:
            return None
    return data or None


@dataclass
class RenderAssetSession:
    """Only presentation callers may substitute unavailable source images."""

    source: SeerImageSource
    cache: RenderCache
    failures: dict[tuple[ImageKind, str], ImageSourceError] = field(
        default_factory=dict
    )
    timeout_seconds: float = 45.0

    @property
    def complete(self) -> bool:
        return not self.failures

    async def fetch(self, kind: ImageKind, key: str, *, fallback: bool = True) -> bytes:
        del fallback
        return await self.fetch_with_alternative(kind, key, alternative=None)

    async def fetch_with_alternative(
        self, kind: ImageKind, key: str, *, alternative: bytes | None
    ) -> bytes:
        """Judge quality only after a caller's authoritative alternative is tried."""
        waiter = AssetWait()
        token = asset_wait.set(waiter)
        try:
            async with asyncio.timeout(self.timeout_seconds):
                data = await self.source.fetch(kind, key, fallback=False)
            waiter.progress = replace(
                waiter.progress, stages=list(waiter.progress.stages)
            )
            waiter.progress.enter("校验与解码")
            validate_image_data(data)
        except asyncio.CancelledError:
            if current_render.get() is not None:
                _record_asset_issue("等待中断，" + waiter.describe(kind, key))
            raise
        except MissingImageRepositoryError:
            _record_asset_issue("素材仓库不可用，" + waiter.describe(kind, key))
            raise
        except (ImageSourceError, TimeoutError) as error:
            if (recovered := _validated_alternative(alternative)) is not None:
                if isinstance(error, TimeoutError):
                    detail = waiter.describe(kind, key)
                    _record_asset_issue(f"素材准备超时，已回退，{detail}")
                return recovered
            reason = (
                "素材准备超时" if isinstance(error, TimeoutError) else "素材获取失败"
            )
            detail = _record_asset_issue(f"{reason}，{waiter.describe(kind, key)}")
            self.failures[kind, key] = ImageSourceError(detail)
            mark_render_degraded()
            return placeholder_image(kind)
        except Exception as error:
            detail = waiter.describe(kind, key)
            _record_asset_issue(f"素材准备失败（{type(error).__name__}），{detail}")
            raise
        else:
            return data
        finally:
            asset_wait.reset(token)

    def entry(self, category: str, content_key: str) -> RenderCacheEntry:
        if (execution := current_render.get()) is not None:
            execution.cache_key = f"{category}:{content_key}"
        entry = self.cache.entry(category, content_key)

        def put(data: bytes) -> None:
            if self.complete:
                publish_render_cache(lambda: entry.put(data))

        return RenderCacheEntry(get=entry.get, put=put)
