# SPDX-License-Identifier: MIT
"""Durable claims and bounded retries, with conservative legacy recovery."""

from __future__ import annotations

import json
import time
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from ironsbot.core.delivery_attempt import delivery_execution
from ironsbot.core.outbound import DeliveryFailureKind, ExecutionIdentity, SendResult
from ironsbot.core.platform import ConversationRef, Platform
from ironsbot.integrations.storage.bilibili_conversation_queue import (
    ConversationQueueStore,
    initialize_queue,
)
from ironsbot.integrations.storage.bilibili_delivery_lifecycle import (
    TERMINAL_STATES,
    predecessors,
)
from ironsbot.integrations.storage.bilibili_media_cleanup import cleanup_media
from ironsbot.integrations.storage.bilibili_media_manifest import (
    decode_media,
    encode_media,
)
from ironsbot.integrations.storage.frozen_message import freeze_message, thaw_message
from ironsbot.services.bilibili.delivery_rounds import BILI_RETRY_DELAYS
from ironsbot.services.bilibili.parser import dynamic_content, dynamic_image_urls
from ironsbot.services.bilibili.revisions import delivery_key, revision_meta

if TYPE_CHECKING:
    from pathlib import Path

    from ironsbot.core.outbound import OutboundMessage
    from ironsbot.services.bilibili.delivery_ledger import MediaCleanupResult
    from ironsbot.services.bilibili.target_models import BiliPushTargets

RETENTION_SECONDS = 86400
RETRY_DELAYS = BILI_RETRY_DELAYS
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1


class SqliteDynamicDeliveryLedger(ConversationQueueStore):
    def __init__(self, path: Path, *, media_root: Path | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.media_root = media_root or path.parent / "delivery_media"
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS deliveries (
                    id TEXT PRIMARY KEY, created REAL NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS stages (
                    dynamic_id TEXT NOT NULL, target TEXT NOT NULL, stage TEXT NOT NULL,
                    state TEXT NOT NULL, result TEXT,
                    PRIMARY KEY(dynamic_id, target, stage));
                CREATE TABLE IF NOT EXISTS notifications (dynamic_id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS recovery_reports (
                    dynamic_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS media_manifests (
                    dynamic_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS text_manifests (
                    dynamic_id TEXT PRIMARY KEY, payload TEXT);
                CREATE TABLE IF NOT EXISTS unit_messages (
                    dynamic_id TEXT NOT NULL, target TEXT NOT NULL,
                    stage TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(dynamic_id,target,stage));
                CREATE TABLE IF NOT EXISTS delivery_rounds (
                    dynamic_id TEXT PRIMARY KEY, count INTEGER NOT NULL,
                    completed INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS delivery_executions (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS media_preparations (
                    dynamic_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                    started REAL NOT NULL, deadline REAL NOT NULL,
                    attempts INTEGER NOT NULL, status TEXT NOT NULL,
                    diagnostics TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS media_sources (
                    dynamic_id TEXT NOT NULL, source_key TEXT NOT NULL,
                    payload TEXT NOT NULL, PRIMARY KEY(dynamic_id,source_key));
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(stages)")}
            for name, definition in (
                ("attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("next_retry", "REAL NOT NULL DEFAULT 0"),
                ("retry_enabled", "INTEGER NOT NULL DEFAULT 0"),
                ("last_round", "INTEGER NOT NULL DEFAULT 0"),
                ("started_at", "REAL NOT NULL DEFAULT 0"),
                ("deadline_at", "REAL NOT NULL DEFAULT 0"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE stages ADD COLUMN {name} {definition}")
            initialize_queue(db)

    def _now(self) -> float:
        return time.time()

    def prepare(
        self,
        item: dict[str, Any],
        pub_ts: int,
        uid: int,
        targets: BiliPushTargets,
        categories: tuple[str, ...],
    ) -> bool:
        dynamic_id = delivery_key(item)
        payload = json.dumps(
            {
                "item": item,
                "pub_ts": pub_ts,
                "uid": uid,
                "targets": asdict(targets),
                "categories": categories,
            }
        )
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "INSERT OR IGNORE INTO deliveries VALUES (?, ?, ?)",
                (dynamic_id, time.time(), payload),
            )
            if cursor.rowcount == 0:
                return False
            for name, conversations in asdict(targets).items():
                phases = ["link"]
                if name.startswith("full"):
                    edited = revision_meta(item)
                    if (
                        bool(edited.get("text_changed"))
                        if edited
                        else bool(dynamic_content(item).strip())
                    ):
                        phases.append("text")
                    if (dynamic_image_urls(item) or edited.get("images_changed")) and (
                        not edited or edited.get("images_changed")
                    ):
                        phases.append("image")
                for target in conversations:
                    db.execute(
                        "INSERT OR IGNORE INTO conversation_queue(dynamic_id,target) "
                        "VALUES (?,?)",
                        (dynamic_id, json.dumps(target, sort_keys=True)),
                    )
                    for phase in phases:
                        db.execute(
                            "INSERT OR IGNORE INTO stages "
                            "(dynamic_id,target,stage,state,result,retry_enabled) "
                            "VALUES (?, ?, ?, 'pending', NULL, 1)",
                            (dynamic_id, json.dumps(target, sort_keys=True), phase),
                        )
        return True

    def recover(self) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE stages SET state='uncertain' WHERE state='sending' "
                "AND dynamic_id NOT IN "
                "(SELECT id FROM delivery_executions WHERE expires>?)",
                (time.time(),),
            )
            db.execute(
                "UPDATE stages SET state='failed' WHERE state='retry' AND attempts>=?",
                (MAX_ATTEMPTS,),
            )
            db.execute(
                "UPDATE stages SET state='expired' "
                "WHERE state IN ('pending','retry','waiting') AND dynamic_id IN "
                "(SELECT id FROM deliveries WHERE created < ? "
                "OR json_extract(payload, '$.pub_ts') < ?)",
                (time.time() - RETENTION_SECONDS, time.time() - RETENTION_SECONDS),
            )

    def pending(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM deliveries WHERE created >= ? AND id IN "
                    "(SELECT dynamic_id FROM stages "
                    "WHERE state IN ('pending','retry','waiting') OR "
                    "(retry_enabled=1 AND state IN ('failed','uncertain') "
                    "AND dynamic_id NOT IN (SELECT dynamic_id FROM notifications))) "
                    "ORDER BY created",
                    (time.time() - RETENTION_SECONDS,),
                )
            ]

    def cleanup_media(self) -> MediaCleanupResult:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return cleanup_media(db, self.media_root, time.time(), RETENTION_SECONDS)

    def claim_notification(self, dynamic_id: str) -> bool:
        with self._connect() as db:
            return (
                db.execute(
                    "INSERT OR IGNORE INTO notifications VALUES (?)",
                    (dynamic_id,),
                ).rowcount
                == 1
            )

    def claim_recovery_report(self, dynamic_id: str, counts: dict[str, int]) -> bool:
        payload = json.dumps(counts, sort_keys=True)
        with self._connect() as db:
            return (
                db.execute(
                    "INSERT INTO recovery_reports VALUES (?,?) "
                    "ON CONFLICT(dynamic_id) DO UPDATE SET payload=excluded.payload "
                    "WHERE recovery_reports.payload!=excluded.payload",
                    (dynamic_id, payload),
                ).rowcount
                == 1
            )

    def claim(self, dynamic_id: str, target: ConversationRef, stage: str) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            ownership = delivery_execution.get()
            if ownership is not None and ownership[0] == dynamic_id:
                owner = db.execute(
                    "SELECT 1 FROM delivery_executions "
                    "WHERE id=? AND owner=? AND expires>?",
                    (*ownership, time.time()),
                ).fetchone()
                if owner is None:
                    return False
                if (
                    db.execute(
                        "SELECT 1 FROM conversation_queue WHERE dynamic_id=? "
                        "AND target=? AND state='running'",
                        (dynamic_id, self._target(target)),
                    ).fetchone()
                    is None
                ):
                    return False
            for previous in () if stage == "image" else predecessors(stage):
                row = db.execute(
                    "SELECT state FROM stages WHERE dynamic_id=? "
                    "AND target=? AND stage=?",
                    (dynamic_id, self._target(target), previous),
                ).fetchone()
                if row and row[0] not in TERMINAL_STATES:
                    return False
            return (
                db.execute(
                    "UPDATE stages SET state='sending', attempts=attempts+1, "
                    "last_round=COALESCE((SELECT count FROM delivery_rounds "
                    "WHERE dynamic_id=stages.dynamic_id),0) "
                    "WHERE dynamic_id=? "
                    "AND target=? AND stage=? "
                    "AND state IN ('pending','retry','waiting') "
                    "AND (deadline_at=0 OR deadline_at>?) "
                    "AND next_retry<=? AND attempts<4 AND dynamic_id IN "
                    "(SELECT id FROM deliveries WHERE created>=? "
                    "AND json_extract(payload,'$.pub_ts')>=?) "
                    "AND (COALESCE((SELECT count FROM delivery_rounds "
                    "WHERE dynamic_id=stages.dynamic_id),0)=0 OR "
                    "last_round < (SELECT count FROM delivery_rounds "
                    "WHERE dynamic_id=stages.dynamic_id))",
                    (
                        dynamic_id,
                        self._target(target),
                        stage,
                        time.time(),
                        time.time(),
                        time.time() - RETENTION_SECONDS,
                        time.time() - RETENTION_SECONDS,
                    ),
                ).rowcount
                == 1
            )

    def unattempted(self, dynamic_id: str, target: ConversationRef, stage: str) -> bool:
        with self._connect() as db:
            return (
                db.execute(
                    "SELECT 1 FROM stages WHERE dynamic_id=? AND target=? "
                    "AND (stage=? OR (?='image' AND stage LIKE 'image:%')) "
                    "AND state IN ('pending','retry','waiting') AND attempts<?",
                    (dynamic_id, self._target(target), stage, stage, MAX_ATTEMPTS),
                ).fetchone()
                is not None
            )

    def finish(
        self, dynamic_id: str, target: ConversationRef, stage: str, result: SendResult
    ) -> None:
        state = "success" if result.delivered else "failed"
        if result.failure_kind is DeliveryFailureKind.TRANSPORT_UNAVAILABLE:
            state = "waiting"
        elif not result.attempted:
            state = (
                "skipped"
                if result.failure_kind is DeliveryFailureKind.PERMANENT
                else "pending"
            )
        elif result.error_code == "bot_unavailable":
            state = "pending"
        elif (
            result.failure_kind is not None and result.failure_kind.value == "uncertain"
        ):
            state = "uncertain"
        with self._connect() as db:
            row = db.execute(
                "SELECT attempts,retry_enabled FROM stages WHERE dynamic_id=? "
                "AND target=? AND stage=? AND state='sending'",
                (dynamic_id, self._target(target), stage),
            ).fetchone()
            if row is None:
                current = db.execute(
                    "SELECT state FROM stages WHERE dynamic_id=? "
                    "AND target=? AND stage=?",
                    (dynamic_id, self._target(target), stage),
                ).fetchone()
                if current and current[0] == "uncertain":
                    self._block_following_db(
                        db, dynamic_id, self._target(target), stage
                    )
                    db.execute(
                        "UPDATE stages SET state=?,result=? WHERE dynamic_id=? "
                        "AND target=? AND stage=? AND state='uncertain'",
                        (
                            "success"
                            if result.delivered
                            else "failed"
                            if result.failure_kind
                            in {
                                DeliveryFailureKind.PERMANENT,
                                DeliveryFailureKind.RETRYABLE,
                            }
                            else "uncertain",
                            json.dumps(asdict(result)),
                            dynamic_id,
                            self._target(target),
                            stage,
                        ),
                    )
                return
            next_retry = 0.0
            if (
                result.attempted
                and result.failure_kind is DeliveryFailureKind.RETRYABLE
                and row[1]
                and row[0] < MAX_ATTEMPTS
            ):
                state = "retry"
                next_retry = time.time() + RETRY_DELAYS[max(0, row[0] - 1)]
            db.execute(
                "UPDATE stages SET state=?, result=?, next_retry=? "
                "WHERE dynamic_id=? AND target=? "
                "AND stage=? AND state='sending'",
                (
                    state,
                    json.dumps(asdict(result)),
                    next_retry,
                    dynamic_id,
                    self._target(target),
                    stage,
                ),
            )
            if (
                not result.attempted
                or result.error_code == "bot_unavailable"
                or result.failure_kind is DeliveryFailureKind.TRANSPORT_UNAVAILABLE
            ):
                db.execute(
                    "UPDATE stages SET attempts=MAX(0,attempts-1),last_round=0 "
                    "WHERE dynamic_id=? AND target=? AND stage=?",
                    (dynamic_id, self._target(target), stage),
                )

    def round_count(self, dynamic_id: str) -> int:
        with self._connect() as db:
            row = db.execute(
                "SELECT count FROM delivery_rounds WHERE dynamic_id=?", (dynamic_id,)
            ).fetchone()
            return row[0] if row else 0

    def state_counts(self, dynamic_id: str) -> dict[str, int]:
        with self._connect() as db:
            return dict(
                db.execute(
                    "SELECT state,COUNT(*) FROM stages WHERE dynamic_id=? "
                    "AND state!='delegated' GROUP BY state",
                    (dynamic_id,),
                )
            )

    def completed_round_count(self, dynamic_id: str) -> int:
        with self._connect() as db:
            row = db.execute(
                "SELECT count,completed FROM delivery_rounds WHERE dynamic_id=?",
                (dynamic_id,),
            ).fetchone()
            return max(0, row[0] - (not row[1])) if row else 0

    def begin_round(self, dynamic_id: str) -> bool:
        self.expire_due(dynamic_id)
        ownership = delivery_execution.get()
        if (
            ownership is not None
            and ownership[0] == dynamic_id
            and not self.renew_execution(*ownership)
        ):
            return False
        with self._connect() as db:
            if (
                db.execute(
                    "SELECT 1 FROM stages WHERE dynamic_id=? "
                    "AND state IN ('pending','retry','waiting') "
                    "AND attempts<? AND next_retry<=? AND dynamic_id IN "
                    "(SELECT id FROM deliveries WHERE created>=? "
                    "AND json_extract(payload,'$.pub_ts')>=?) LIMIT 1",
                    (
                        dynamic_id,
                        MAX_ATTEMPTS,
                        time.time(),
                        time.time() - RETENTION_SECONDS,
                        time.time() - RETENTION_SECONDS,
                    ),
                ).fetchone()
                is None
            ):
                return False
            db.execute(
                "INSERT OR IGNORE INTO delivery_rounds (dynamic_id,count) VALUES (?,0)",
                (dynamic_id,),
            )
            row = db.execute(
                "SELECT completed FROM delivery_rounds WHERE dynamic_id=?",
                (dynamic_id,),
            ).fetchone()
            if row is not None and not row[0]:
                ownership = delivery_execution.get()
                return (
                    ownership is not None
                    and ownership[0] == dynamic_id
                    and db.execute(
                        "SELECT 1 FROM delivery_executions "
                        "WHERE id=? AND owner=? AND expires>?",
                        (*ownership, time.time()),
                    ).fetchone()
                    is not None
                )
            return (
                db.execute(
                    "UPDATE delivery_rounds SET count=count+1,completed=0 "
                    "WHERE dynamic_id=?",
                    (dynamic_id,),
                ).rowcount
                == 1
            )

    def finish_round(self, dynamic_id: str) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE delivery_rounds SET completed=1, "
                "count=CASE WHEN EXISTS (SELECT 1 FROM stages "
                "WHERE stages.dynamic_id=delivery_rounds.dynamic_id "
                "AND last_round=delivery_rounds.count AND attempts>0) "
                "THEN count ELSE MAX(0,count-1) END "
                "WHERE dynamic_id=? AND completed=0",
                (dynamic_id,),
            )

    def attempts(self, dynamic_id: str, target: ConversationRef, stage: str) -> int:
        with self._connect() as db:
            row = db.execute(
                "SELECT attempts FROM stages "
                "WHERE dynamic_id=? AND target=? AND stage=?",
                (dynamic_id, self._target(target), stage),
            ).fetchone()
            return row[0] if row else 0

    def retry_delay(self, dynamic_id: str) -> float | None:
        self.expire_due(dynamic_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT MIN(CASE WHEN deadline_at>0 "
                "THEN MIN(next_retry,deadline_at) ELSE next_retry END) FROM stages "
                "WHERE dynamic_id=? AND state='retry'",
                (dynamic_id,),
            ).fetchone()
            return (
                max(0.0, row[0] - time.time()) if row and row[0] is not None else None
            )

    def failures(
        self, dynamic_id: str
    ) -> list[tuple[ConversationRef, str, SendResult]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT target,stage,result,state FROM stages WHERE dynamic_id=? "
                "AND retry_enabled=1 "
                "AND state IN ('failed','uncertain','retry','waiting','blocked')",
                (dynamic_id,),
            ).fetchall()
        result = []
        for raw_target, stage, raw_result, state in rows:
            target = json.loads(raw_target)
            target["platform"] = Platform(target["platform"])
            data = (
                json.loads(raw_result)
                if raw_result
                else {
                    "delivered": False,
                    "error_code": "interrupted_send",
                    "failure_kind": "uncertain",
                }
            )
            if state == "blocked" and raw_result is None:
                data = {
                    "delivered": False,
                    "error_code": "preceding_image_failed",
                    "failure_kind": "permanent",
                    "attempt_count": 0,
                }
            if state == "failed" and data.get("failure_kind") == "retryable":
                data["failure_kind"] = "permanent"
            if data.get("failure_kind"):
                data["failure_kind"] = DeliveryFailureKind(data["failure_kind"])
            if identity := data.get("execution_identity"):
                identity["platform"] = Platform(identity["platform"])
                data["execution_identity"] = ExecutionIdentity(**identity)
            result.append((ConversationRef(**target), stage, SendResult(**data)))
        return result

    def load_media(self, dynamic_id: str) -> tuple[bool, OutboundMessage | None]:
        with self._connect() as db:
            row = db.execute(
                "SELECT payload FROM media_manifests WHERE dynamic_id=?", (dynamic_id,)
            ).fetchone()
        return (True, decode_media(row[0], self.media_root)) if row else (False, None)

    def freeze_unit(
        self,
        dynamic_id: str,
        target: ConversationRef,
        stage: str,
        message: OutboundMessage,
    ) -> OutboundMessage:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT payload FROM unit_messages "
                "WHERE dynamic_id=? AND target=? AND stage=?",
                (dynamic_id, self._target(target), stage),
            ).fetchone()
            if previous:
                return thaw_message(previous[0], self.media_root)
            db.execute(
                "INSERT INTO unit_messages VALUES (?,?,?,?)",
                (
                    dynamic_id,
                    self._target(target),
                    stage,
                    freeze_message(message, self.media_root),
                ),
            )
        return message

    def load_text(self, dynamic_id: str) -> tuple[bool, OutboundMessage | None]:
        with self._connect() as db:
            row = db.execute(
                "SELECT payload FROM text_manifests WHERE dynamic_id=?",
                (dynamic_id,),
            ).fetchone()
        return (
            (True, thaw_message(row[0], self.media_root) if row[0] else None)
            if row
            else (False, None)
        )

    def freeze_text(
        self, dynamic_id: str, message: OutboundMessage | None
    ) -> OutboundMessage | None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT payload FROM text_manifests WHERE dynamic_id=?", (dynamic_id,)
            ).fetchone()
            if previous:
                return (
                    thaw_message(previous[0], self.media_root) if previous[0] else None
                )
            payload = freeze_message(message, self.media_root) if message else None
            db.execute(
                "INSERT OR IGNORE INTO text_manifests VALUES (?,?)",
                (dynamic_id, payload),
            )
            return thaw_message(payload, self.media_root) if payload else None

    def freeze_media(
        self, dynamic_id: str, message: OutboundMessage | None
    ) -> OutboundMessage | None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT payload FROM media_manifests WHERE dynamic_id=?", (dynamic_id,)
            ).fetchone()
            if previous:
                return decode_media(previous[0], self.media_root)
            payload = encode_media(message, self.media_root)
            db.execute(
                "INSERT OR IGNORE INTO media_manifests VALUES (?,?)",
                (dynamic_id, payload),
            )
            return decode_media(payload, self.media_root)

    def image_units(
        self,
        dynamic_id: str,
        target: ConversationRef,
        count: int,
        *,
        separate_upload_budget: bool = False,
    ) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Preparation is proven not to have submitted a chat message.
            row = db.execute(
                "SELECT state,result FROM stages "
                "WHERE dynamic_id=? AND target=? AND stage='image'",
                (dynamic_id, self._target(target)),
            ).fetchone()
            if row is None:
                return False
            prepared_retry = (
                row[0] == "retry"
                and row[1] is not None
                and str(json.loads(row[1]).get("error_code", "")).startswith(
                    "media_prepare:"
                )
                and json.loads(row[1]).get("failure_kind") == "retryable"
            )
            if not ((row[0] == "pending" and row[1] is None) or prepared_retry):
                return False
            db.execute(
                "UPDATE stages SET state='delegated' "
                "WHERE dynamic_id=? AND target=? AND stage='image'",
                (dynamic_id, self._target(target)),
            )
            for index in range(count):
                db.execute(
                    "INSERT OR IGNORE INTO stages "
                    "(dynamic_id,target,stage,state,retry_enabled) "
                    "VALUES (?,?,?,'pending',1)",
                    (dynamic_id, self._target(target), f"image:{index + 1}"),
                )
            if separate_upload_budget:
                return True
            db.execute(
                "UPDATE stages SET started_at=(SELECT started_at FROM stages AS p "
                "WHERE p.dynamic_id=stages.dynamic_id AND p.target=stages.target "
                "AND p.stage='image'),"
                "deadline_at=(SELECT deadline_at FROM stages AS p "
                "WHERE p.dynamic_id=stages.dynamic_id "
                "AND p.target=stages.target AND p.stage='image') "
                "WHERE dynamic_id=? AND target=? AND stage='image:1' AND deadline_at=0",
                (dynamic_id, self._target(target)),
            )
            return True

    def fail_media(
        self, dynamic_id: str, target: ConversationRef, result: SendResult
    ) -> None:
        if result.failure_kind is not DeliveryFailureKind.PERMANENT:
            msg = "Only permanent media preparation failures can terminate image units"
            raise ValueError(msg)
        with self._connect() as db:
            db.execute(
                "UPDATE stages SET state='failed',result=?,next_retry=0 "
                "WHERE dynamic_id=? AND target=? "
                "AND (stage='image' OR stage LIKE 'image:%') "
                "AND state IN ('pending','retry','waiting')",
                (json.dumps(asdict(result)), dynamic_id, self._target(target)),
            )

    def skip_stage(self, dynamic_id: str, target: ConversationRef, stage: str) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE stages SET state='skipped',result=NULL,next_retry=0 "
                "WHERE dynamic_id=? AND target=? "
                "AND (stage=? OR (?='image' AND stage LIKE 'image:%')) "
                "AND state IN ('pending','retry','waiting')",
                (dynamic_id, self._target(target), stage, stage),
            )

    def skip_remaining(self, dynamic_id: str) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM conversation_queue WHERE dynamic_id=? "
                "AND state IN ('queued','running','waiting') LIMIT 1",
                (dynamic_id,),
            ).fetchone():
                return False
            if (
                db.execute(
                    "SELECT 1 FROM stages WHERE dynamic_id=? "
                    "AND state IN ('sending','waiting','retry')",
                    (dynamic_id,),
                ).fetchone()
                is not None
            ):
                return False
            db.execute(
                "UPDATE stages SET state='blocked' WHERE dynamic_id=? "
                "AND stage LIKE 'image:%' AND state='pending' AND result IS NULL",
                (dynamic_id,),
            )
            db.execute(
                "UPDATE stages SET state='skipped' "
                "WHERE dynamic_id=? AND state='pending' "
                "AND result IS NULL",
                (dynamic_id,),
            )
            return True
