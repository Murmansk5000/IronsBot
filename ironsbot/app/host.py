# SPDX-License-Identifier: MIT
"""One ASGI lifespan owns startup, failed-start cleanup and shutdown."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Coroutine
    from typing import Any

    from fastapi import FastAPI

    from ironsbot.app.lifecycle import ApplicationLifecycle


@asynccontextmanager
async def application_lifespan(
    lifecycle: ApplicationLifecycle,
    _app: FastAPI,
    *,
    startup_update: Callable[[], Coroutine[Any, Any, None]] | None = None,
) -> AsyncIterator[None]:
    try:
        await lifecycle.startup()
        if startup_update is not None:
            lifecycle.task_owner.create(startup_update(), name="docker.startup_update")
        yield
    finally:
        await lifecycle.shutdown()
