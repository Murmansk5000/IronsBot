# SPDX-License-Identifier: MIT
"""Persist game outage observations and completed recovery notifications."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ironsbot.integrations.storage.sqlite import SqliteDatabase, SqliteMigration
from ironsbot.services.operations.headless_maintenance import (
    RECOVERY_NOTICE_TTL,
    RECOVERY_STABLE,
    UNAVAILABLE_MAX_GAP,
    UNAVAILABLE_MIN,
    GameRecovery,
)

if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path

    from ironsbot.core.tasks import TaskSpawner


class SqliteGameRecoveryStore:
    def __init__(self, path: Path, *, spawn: TaskSpawner) -> None:
        self._db = SqliteDatabase(
            path,
            migration_namespace="game_availability",
            spawn=spawn,
            migrations=(
                SqliteMigration(
                    1,
                    (
                        "CREATE TABLE game_availability (scope TEXT PRIMARY KEY,"
                        " first_failure REAL, last_failure REAL, last_login REAL,"
                        " qualified INTEGER NOT NULL DEFAULT 0)",
                        "CREATE TABLE game_recovery_notice (scope TEXT NOT NULL,"
                        " outage_at REAL NOT NULL, confirmed_at REAL NOT NULL,"
                        " PRIMARY KEY (scope, outage_at))",
                    ),
                ),
            ),
        )

    async def clear_previous_run(self, scope: str) -> None:
        def clear(db: sqlite3.Connection) -> None:
            db.execute("DELETE FROM game_availability WHERE scope = ?", (scope,))
            db.execute("DELETE FROM game_recovery_notice WHERE scope = ?", (scope,))

        await self._db.run_transaction(clear)

    async def record_unavailable(self, scope: str, at: datetime) -> None:
        observed = at.timestamp()

        def update(db: sqlite3.Connection) -> None:
            db.execute(
                "INSERT OR IGNORE INTO game_availability (scope) VALUES (?)", (scope,)
            )
            first, last, login = db.execute(
                "SELECT first_failure, last_failure, last_login"
                " FROM game_availability WHERE scope = ?",
                (scope,),
            ).fetchone()
            if (login is not None and observed <= login) or (
                last is not None and observed <= last
            ):
                return
            if (
                first is None
                or last is None
                or (login is not None and login > last)
                or observed - last > UNAVAILABLE_MAX_GAP.total_seconds()
            ):
                first = observed
            db.execute(
                "UPDATE game_availability SET first_failure = ?, last_failure = ?,"
                " qualified = ? WHERE scope = ?",
                (
                    first,
                    observed,
                    observed - first >= UNAVAILABLE_MIN.total_seconds(),
                    scope,
                ),
            )

        await self._db.run_transaction(update)

    async def record_login(self, scope: str, at: datetime) -> None:
        await self._db.run_transaction(
            lambda db: (
                db.execute(
                    "INSERT INTO game_availability (scope, last_login) VALUES (?, ?)"
                    " ON CONFLICT(scope) DO UPDATE SET"
                    " last_login = excluded.last_login,"
                    " first_failure = CASE WHEN qualified THEN first_failure END,"
                    " last_failure = CASE WHEN qualified THEN last_failure END"
                    " WHERE (last_login IS NULL OR last_login < excluded.last_login)"
                    " AND (last_failure IS NULL OR last_failure < excluded.last_login)",
                    (scope, at.timestamp()),
                ).rowcount
            )
        )

    async def confirm_recovery(
        self, scope: str, logged_at: datetime, checked_at: datetime
    ) -> None:
        logged, checked = logged_at.timestamp(), checked_at.timestamp()
        if checked - logged < RECOVERY_STABLE.total_seconds():
            return

        def confirm(db: sqlite3.Connection) -> None:
            row = db.execute(
                "UPDATE game_availability SET qualified = 0, last_failure = NULL"
                " WHERE scope = ? AND qualified = 1 AND last_failure < ?"
                " AND last_failure >= ? AND last_login >= ? AND last_login <= ?"
                " RETURNING first_failure",
                (
                    scope,
                    logged,
                    logged - UNAVAILABLE_MAX_GAP.total_seconds(),
                    logged,
                    checked,
                ),
            ).fetchone()
            if row is None:
                return
            db.execute(
                "UPDATE game_availability SET first_failure = NULL WHERE scope = ?",
                (scope,),
            )
            db.execute(
                "DELETE FROM game_recovery_notice WHERE confirmed_at <= ?",
                (checked - RECOVERY_NOTICE_TTL.total_seconds(),),
            )
            db.execute(
                "INSERT OR IGNORE INTO game_recovery_notice VALUES (?, ?, ?)",
                (scope, row[0], checked),
            )

        await self._db.run_transaction(confirm)

    async def pending(self, scope: str, now: datetime) -> GameRecovery | None:
        def select(db: sqlite3.Connection) -> GameRecovery | None:
            row = db.execute(
                "SELECT outage_at, confirmed_at FROM game_recovery_notice"
                " WHERE scope = ? AND confirmed_at > ? AND confirmed_at <= ?"
                " ORDER BY confirmed_at LIMIT 1",
                (scope, (now - RECOVERY_NOTICE_TTL).timestamp(), now.timestamp()),
            ).fetchone()
            if row is None:
                return None
            return GameRecovery(
                datetime.fromtimestamp(row[0], UTC), datetime.fromtimestamp(row[1], UTC)
            )

        return await self._db.run_transaction(select)

    async def finish(self, scope: str, event: GameRecovery) -> None:
        await self._db.run_transaction(
            lambda db: (
                db.execute(
                    "DELETE FROM game_recovery_notice"
                    " WHERE scope = ? AND outage_at = ?",
                    (scope, event.outage_at.timestamp()),
                ).rowcount
            )
        )
