# SPDX-License-Identifier: GPL-3.0-or-later
"""Safe progress snapshots for shared assets and independent render waiters."""

from __future__ import annotations

import hashlib
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import monotonic
from typing import TYPE_CHECKING, get_args

from ironsbot.services.seer.images import ImageKind

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Iterator


_KINDS = frozenset(get_args(ImageKind))
_MAX_ASSET_KEY_LENGTH = 64


def safe_asset_identity(kind: str, key: str) -> tuple[str, str]:
    safe_key = (
        key
        if len(key) <= _MAX_ASSET_KEY_LENGTH
        and re.fullmatch(r"(?:[0-9]+(?:[_-][0-9]+)*|prop)", key)
        else "ref-" + hashlib.sha256(key.encode()).hexdigest()[:12]
    )
    return (kind if kind in _KINDS else "未确定", safe_key)


@dataclass(slots=True)
class AssetAttempt:
    source: str
    started: float = field(default_factory=monotonic)
    elapsed: float | None = None
    outcome: str = "进行中"

    def describe(self, now: float) -> str:
        elapsed = self.elapsed if self.elapsed is not None else now - self.started
        return f"{self.source} {elapsed:.3f}s {self.outcome}"


@dataclass(slots=True)
class AssetProgress:
    digest: str = "未确定"
    source: str = "unknown"
    stage: str = "未确定"
    stage_started: float = field(default_factory=monotonic)
    stages: list[str] = field(default_factory=list)
    attempts: list[AssetAttempt] = field(default_factory=list)

    def enter(self, stage: str) -> None:
        now = monotonic()
        if self.stage != "未确定":
            self.stages.append(f"{self.stage} {now - self.stage_started:.3f}s")
        self.stage = stage
        self.stage_started = now

    def describe(self, now: float) -> str:
        attempts = "、".join(
            f"#{index} {attempt.describe(now)}"
            for index, attempt in enumerate(self.attempts, 1)
        )
        return (
            f"共享任务={self.digest}，阶段={self.stage}"
            f"（{now - self.stage_started:.3f}s），"
            f"已过阶段={'、'.join(self.stages) or '未确定'}，"
            f"来源={attempts or '未确定'}"
        )


@dataclass(slots=True)
class AssetWait:
    progress: AssetProgress = field(default_factory=AssetProgress)
    started: float = field(default_factory=monotonic)
    task: asyncio.Task[bytes] | None = None

    def describe(self, kind: str, key: str) -> str:
        now = monotonic()
        kind, key = safe_asset_identity(kind, key)
        running = "未确定" if self.task is None else "否" if self.task.done() else "是"
        return (
            f"{kind}/{key}：等待={now - self.started:.3f}s，"
            f"后台仍运行={running}，{self.progress.describe(now)}"
        )


asset_wait: ContextVar[AssetWait | None] = ContextVar("asset_wait", default=None)
asset_source: ContextVar[str] = ContextVar("asset_source", default="unknown")
pet_info_portrait_fetch: ContextVar[bool] = ContextVar(
    "pet_info_portrait_fetch", default=False
)
PORTRAIT_ASSET_TIMEOUT_SECONDS = 32.0
shared_asset_progress: ContextVar[AssetProgress | None] = ContextVar(
    "shared_asset_progress", default=None
)


def current_asset_progress() -> AssetProgress | None:
    if (progress := shared_asset_progress.get()) is not None:
        return progress
    waiter = asset_wait.get()
    return waiter.progress if waiter is not None else None


def asset_stage(stage: str) -> None:
    if (progress := current_asset_progress()) is not None:
        progress.enter(stage)


@contextmanager
def bounded_portrait_fetch(kind: ImageKind) -> Iterator[None]:
    token = pet_info_portrait_fetch.set(kind == "pet_body")
    try:
        yield
    finally:
        pet_info_portrait_fetch.reset(token)
