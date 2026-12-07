# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, payload-free login diagnostics."""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core.connect import LoginReplyHeader

logger = logging.getLogger(__name__)
_INTERVAL_SECONDS = 60
_SIGNATURE_LIMIT = 32


class LoginDiagnostics:
    def __init__(self) -> None:
        self._recent: OrderedDict[tuple[object, ...], tuple[float, int]] = OrderedDict()
        self.attempt = 0

    def failure(
        self,
        stage: str,
        command: int | None,
        reply: LoginReplyHeader | None,
        error: Exception,
    ) -> None:
        reason = (
            "timeout"
            if isinstance(error, TimeoutError)
            else "transport"
            if isinstance(error, OSError)
            else type(error).__name__
        )
        fields = (
            stage,
            command,
            reply.command if reply else None,
            reply.raw_result if reply else None,
            reply.result_code if reply else None,
            "late" if reply and reply.late else "received" if reply else "no_reply",
            reason,
        )
        now = time.monotonic()
        last, suppressed = self._recent.get(fields, (float("-inf"), 0))
        self._recent[fields] = (
            (last, suppressed + 1) if now - last < _INTERVAL_SECONDS else (now, 0)
        )
        self._recent.move_to_end(fields)
        if len(self._recent) > _SIGNATURE_LIMIT:
            self._recent.popitem(last=False)
        if now - last >= _INTERVAL_SECONDS:
            logger.warning(
                "game login diagnostic: stage=%s requested_cmd=%s received_cmd=%s "
                "raw_header_result=%s result_code=%s reply=%s failure=%s "
                "attempt=%s suppressed=%s",
                *fields,
                self.attempt,
                suppressed,
            )
