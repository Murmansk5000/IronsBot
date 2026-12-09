# SPDX-License-Identifier: MIT
from __future__ import annotations

from contextlib import contextmanager
from time import monotonic
from typing import TYPE_CHECKING

from httpx import ConnectTimeout, HTTPStatusError, ReadTimeout

from ironsbot.services.seer.asset_diagnostics import (
    AssetAttempt,
    asset_source,
    current_asset_progress,
)
from ironsbot.services.seer.images import ImageSourceError

if TYPE_CHECKING:
    from collections.abc import Iterator


def attempt_outcome(error: BaseException) -> str:
    if isinstance(error, HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    if isinstance(error, ConnectTimeout):
        return "连接超时"
    if isinstance(error, ReadTimeout):
        return "读取超时"
    if isinstance(error, TimeoutError):
        return "单路时限耗尽"
    if isinstance(error, ImageSourceError):
        return "校验失败"
    return type(error).__name__


@contextmanager
def asset_attempt(source: str) -> Iterator[None]:
    progress = current_asset_progress()
    if progress is None:
        yield
        asset_source.set(source)
        return
    progress.enter("上游请求")
    attempt = AssetAttempt(source)
    progress.attempts.append(attempt)
    try:
        yield
    except BaseException as error:
        attempt.outcome = attempt_outcome(error)
        raise
    else:
        attempt.outcome = "成功"
        asset_source.set(source)
    finally:
        attempt.elapsed = monotonic() - attempt.started
