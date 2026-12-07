# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import json
import logging
import random
import time
from datetime import UTC, datetime
from typing import NamedTuple, overload

import httpx

from ironsbot.core.platform import reference_digest
from ironsbot.core.tasks import TaskSpawner
from ironsbot.integrations.headless_seer.command_id import COMMAND_ID
from ironsbot.integrations.headless_seer.core.connect import (
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    SeerConnect,
    SeerEncryptConnect,
)
from ironsbot.integrations.headless_seer.login_diagnostics import LoginDiagnostics
from ironsbot.integrations.headless_seer.packets.head import HeadInfo
from ironsbot.integrations.headless_seer.packets.login import SessionPackct
from ironsbot.integrations.headless_seer.packets.maintenance import (
    decode_maintenance_notice,
)
from ironsbot.integrations.headless_seer.packets.peak import (
    DailyRankList,
    DailyRankParam,
)
from ironsbot.integrations.headless_seer.packets.team import SimpleTeamInfo
from ironsbot.integrations.headless_seer.packets.user import (
    MoreInfo,
    OnLineInfo,
    UserInfo,
)
from ironsbot.integrations.headless_seer.type_hint import (
    CommandID,
    SocketRecvPacketBody,
    T_Deserializable,
)
from ironsbot.services.operations.headless import HeadlessStateNotifier
from ironsbot.services.operations.headless_activity import HeadlessOperationTracker
from ironsbot.services.operations.headless_errors import (
    ClientNotInitializedError,
    DisconnectedError,
)
from ironsbot.services.operations.headless_maintenance import (
    RECOVERY_STABLE,
    HeadlessGameLoginNotifier,
    HeadlessGameStableNotifier,
    HeadlessMaintenanceEvent,
    HeadlessMaintenanceNotifier,
)
from ironsbot.services.seer.peak import (
    PEAK_PET_KEY_MAP,
    PEAK_SUIT_KEY_MAP,
    PEAK_TITLE_KEY_MAP,
    PeakItemData,
    PeakType,
)
from ironsbot.services.seer.rank_models import RankEntry

logger = logging.getLogger(__name__)
_STABILITY_READS = {COMMAND_ID.GET_USER_INFO, COMMAND_ID.GET_MORE_USER_INFO}


class Address(NamedTuple):
    host: str
    port: int


def _merge_win_and_count_rank(
    win_body: DailyRankList,
    count_body: DailyRankList,
    *,
    length: int = 10,
) -> list[PeakItemData]:
    dict_map = {item.id: item for item in win_body.rank_list}
    items = [
        PeakItemData(
            id=item.id,
            count=item.score,
            win=dict_map[item.id].score if item.id in dict_map else 0,
        )
        for item in count_body.rank_list[:length]
    ]
    return sorted(items, key=lambda x: x.count, reverse=True)


def _rank_entries(body: DailyRankList) -> list[RankEntry]:
    return [
        RankEntry(id=item.id, nick=item.nick, score=item.score)
        for item in body.rank_list
    ]


class SeerGame:
    def __init__(
        self,
        user_id: int,
        password: str,
        *,
        login_server_url: str,
        heartbeat_interval: float | None = None,
        request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        reconnect_retries: int = 0,
        reconnect_delay: float = 5.0,
        reconnect_delay_max: float = 120.0,
        request_interval_seconds: float = 0.0,
        state_notifier: HeadlessStateNotifier | None = None,
        maintenance_notifier: HeadlessMaintenanceNotifier | None = None,
        game_login_notifier: HeadlessGameLoginNotifier | None = None,
        game_stable_notifier: HeadlessGameStableNotifier | None = None,
        operations: HeadlessOperationTracker,
        spawn: TaskSpawner,
    ) -> None:
        self.user_id = user_id
        self._password: str = password
        self._impl: SeerEncryptConnect | None = None
        self._is_logged_in = False
        self._lock = asyncio.Lock()
        self._heartbeat_interval = heartbeat_interval
        self._request_timeout_seconds = request_timeout_seconds
        self._reconnect_retries = reconnect_retries
        self._reconnect_delay = reconnect_delay
        self._reconnect_delay_max = reconnect_delay_max
        self._request_interval_seconds = max(request_interval_seconds, 0.0)
        self._request_gate = asyncio.Lock()
        self._somua_read_gate = asyncio.Lock()
        self._somua_read_client: SeerEncryptConnect | None = None
        self._next_request_at = 0.0
        self._reconnect_task: asyncio.Task[None] | None = None
        self._shutdown_requested = False
        self._login_server_url: str = login_server_url
        self._state_notifier = state_notifier
        self._maintenance_notifier = maintenance_notifier
        self._game_login_notifier = game_login_notifier
        self._game_stable_notifier = game_stable_notifier
        self._stability_login: tuple[datetime, float] | None = None
        self._login_diagnostics = LoginDiagnostics()
        self.operations = operations
        self._spawn = spawn

    @property
    def is_logged_in(self) -> bool:
        return self._impl is not None and self._impl.is_connected and self._is_logged_in

    @property
    def client(self) -> SeerEncryptConnect:
        if self._impl is None:
            raise ClientNotInitializedError
        return self._impl

    @overload
    async def send_and_wait(
        self,
        command_id: CommandID[T_Deserializable],
        *body: object,
        timeout: float | None = None,
    ) -> tuple[HeadInfo, T_Deserializable]: ...
    @overload
    async def send_and_wait(
        self,
        command_id: CommandID,
        *body: object,
        timeout: float | None = None,
    ) -> tuple[HeadInfo, SocketRecvPacketBody]: ...
    async def send_and_wait(
        self,
        command_id: CommandID,
        *body: object,
        timeout: float | None = None,
    ) -> tuple[HeadInfo, SocketRecvPacketBody]:
        """发送封包并等待响应，自动附加 user_id。"""
        if int(command_id) in {45965, 45969}:
            await self._prepare_somua_read(timeout)
        async with self._request_gate:
            delay = self._next_request_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                if (
                    int(command_id) in {45965, 45969}
                    and self._somua_read_client is not self.client
                ):
                    raise DisconnectedError("苏摩查询排队期间连接已更换")
                client = self.client
                result = await client.send_and_wait(
                    command_id,
                    self.user_id,
                    *body,
                    timeout=(
                        self._request_timeout_seconds if timeout is None else timeout
                    ),
                )
            except (TimeoutError, ConnectionError, DisconnectedError):
                self._stability_login = None
                raise
            else:
                if command_id in _STABILITY_READS and self._impl is client:
                    self._observe_stable_reply()
                return result
            finally:
                self._next_request_at = (
                    time.monotonic() + self._request_interval_seconds
                )

    async def _prepare_somua_read(self, timeout: float | None) -> None:
        # The client reads the instance list before using public arena queries.
        async with asyncio.timeout(
            self._request_timeout_seconds if timeout is None else timeout
        ):
            async with self._somua_read_gate:
                client = self.client
                if self._somua_read_client is client:
                    return
                await self.send_and_wait(CommandID(45941), 0, timeout=timeout)
                if self.client is not client:
                    raise DisconnectedError("苏摩查询准备期间连接已更换")
                self._somua_read_client = client

    async def _send_heartbeat(self) -> None:
        """心跳回调，由连接层周期性调用。"""
        logger.debug("headless heartbeat: worker_ref=%s", self._worker_ref)
        with self.operations.track("心跳", source="无头心跳", background=True):
            await self.get_user_info(self.user_id)

    async def login(self) -> None:
        """完整的登录流程：登录服务器认证 -> 获取服务器列表 -> 连接游戏服务器。"""
        async with self._lock:
            if self.is_logged_in:
                return

            self._shutdown_requested = False
            self._stability_login = None
            diagnostics = self._login_diagnostics
            diagnostics.attempt += 1
            try:
                session = await self._fetch_session_token(
                    str(self.user_id),
                    self._password,
                )
            except Exception as error:
                diagnostics.failure("account_auth", None, None, error)
                raise
            if self._impl is not None:
                self._impl.disconnect()
                self._impl = None

            try:
                address = await self._fetch_login_server_addr(self._login_server_url)
                login_client = await SeerConnect.new_client(*address, spawn=self._spawn)
            except Exception as error:
                diagnostics.failure("directory_connect", None, None, error)
                raise

            directory_command: CommandID = COMMAND_ID.COMMEND_ONLINE
            try:
                _head, svr_list_info = await login_client.send_and_wait(
                    COMMAND_ID.COMMEND_ONLINE,
                    self.user_id,
                    SessionPackct(session=session),
                    timeout=20.0,
                )
                logger.info("登录认证成功")
                if not svr_list_info.svr_list:
                    raise RuntimeError("登录失败，服务器列表为空")

                servers = [
                    server for server in svr_list_info.svr_list if server.online_id > 0
                ]
                if not servers:
                    raise RuntimeError("登录失败，服务器列表为空")

                server = random.choice(servers)  # nosec B311
                directory_command = COMMAND_ID.RANGE_ONLINE
                await login_client.send_and_wait(
                    COMMAND_ID.RANGE_ONLINE,
                    self.user_id,
                    server.online_id,
                    server.online_id,
                    0,
                    timeout=20.0,
                )

                ip = server.ip.strip(b"\x00").decode("utf-8")
                port = server.port
            except Exception as error:
                diagnostics.failure(
                    "directory_reply",
                    int(directory_command),
                    login_client.login_reply(directory_command),
                    error,
                )
                raise
            finally:
                login_client.disconnect()

            impl = SeerEncryptConnect(
                asyncio.get_running_loop(),
                spawn=self._spawn,
                heartbeat_interval=self._heartbeat_interval,
                on_heartbeat=self._send_heartbeat,
                on_disconnect=self._handle_disconnect,
                request_context=self.operations.format_current,
            )
            impl.event_listener.add_listener(
                COMMAND_ID.SERVER_MAINTENANCE_NOTICE,
                self._handle_maintenance_packet,
            )
            game_command = None
            try:
                await impl.connect(ip, port)
                await asyncio.sleep(5)
                game_command = COMMAND_ID.LOGIN_IN
                _head, res = await impl.send_and_wait(
                    COMMAND_ID.LOGIN_IN,
                    self.user_id,
                    self.build_login_packet(session),
                )
                if len(res) == 0:
                    raise RuntimeError("登录失败，响应为空")
            except BaseException as error:
                if isinstance(error, Exception):
                    diagnostics.failure(
                        "game_connect" if game_command is None else "game_login",
                        int(game_command) if game_command is not None else None,
                        impl.login_reply(game_command)
                        if game_command is not None
                        else None,
                        error,
                    )
                impl.disconnect()
                raise

            if self._shutdown_requested:
                impl.disconnect()
                raise RuntimeError("Headless Seer login cancelled by shutdown")

            # self._impl.key = decrypt.clac_encrypt_key(res, self.user_id)
            self._impl = impl
            self._is_logged_in = True
            logger.info("成功进入游戏服务器")
            logged_at = datetime.now(UTC)
            if self._game_stable_notifier is not None:
                self._stability_login = (logged_at, time.monotonic())
            if self._game_login_notifier is not None:
                coroutine = self._notify_game_login(logged_at)
                try:
                    self._spawn(coroutine, name="headless-game-login")
                except Exception:
                    coroutine.close()
                    logger.exception("headless game login task scheduling failed")

    async def _notify_game_login(self, confirmed_at: datetime) -> None:
        if self._game_login_notifier is None:
            return
        try:
            await self._game_login_notifier(confirmed_at)
        except Exception:
            logger.exception("headless game login observer failed")

    def _observe_stable_reply(self) -> None:
        state = self._stability_login
        if state is None or not self.is_logged_in:
            return
        logged_at, started = state
        if time.monotonic() - started < RECOVERY_STABLE.total_seconds():
            return
        self._stability_login = None
        coroutine = self._notify_game_stable(logged_at, datetime.now(UTC))
        try:
            self._spawn(coroutine, name="headless-game-stable")
        except Exception:
            coroutine.close()
            logger.exception("headless stability task scheduling failed")

    async def _notify_game_stable(
        self, logged_at: datetime, checked_at: datetime
    ) -> None:
        if self._game_stable_notifier is not None:
            try:
                await self._game_stable_notifier(logged_at, checked_at)
            except Exception:
                logger.exception("headless stable game observer failed")

    def _handle_maintenance_packet(
        self, _head: HeadInfo, body: SocketRecvPacketBody
    ) -> None:
        if self._shutdown_requested:
            return
        try:
            if not isinstance(body, (bytes, bytearray)):
                raise TypeError("unexpected maintenance payload type")
            event = decode_maintenance_notice(body)
        except (ValueError, TypeError):
            logger.warning("headless maintenance payload rejected: command=41457")
            return
        logger.warning("headless maintenance received: command=41457")
        if self._maintenance_notifier is not None:
            coroutine = self._notify_maintenance(event)
            try:
                self._spawn(coroutine, name="headless-maintenance")
            except Exception:
                coroutine.close()
                logger.exception("headless maintenance task scheduling failed")

    async def _notify_maintenance(self, event: HeadlessMaintenanceEvent) -> None:
        if self._shutdown_requested or self._maintenance_notifier is None:
            return
        try:
            await self._maintenance_notifier(event)
        except Exception:
            logger.exception("headless maintenance observer failed")

    def logout(self) -> None:
        self._shutdown_requested = True
        self._stop_reconnect()
        if self._impl is not None:
            self._impl.disconnect()
        self._is_logged_in = False

    async def _handle_disconnect(self) -> None:
        """连接断开回调，由传输层触发。"""
        self._is_logged_in = False
        if self._shutdown_requested:
            return
        operation = self.operations.format_recent()
        semantic = self.operations.format_recent_semantic()
        request_history = self._format_request_history(limit=3)
        request_history_log = self._format_request_history()
        reason = "连接已断开"
        if request_history:
            reason = f"{reason}\n断线前实际封包：\n{request_history}"
        if operation:
            reason = f"{reason}\n疑似触发操作：{operation}"
        if semantic:
            reason = f"{reason}\n对应语义请求：{semantic}"
        logger.warning(
            "headless disconnected: worker_ref=%s%s",
            self._worker_ref,
            f" ({operation})" if operation else "",
        )
        if request_history_log:
            logger.warning(
                "headless request history before disconnect: worker_ref=%s history=%s",
                self._worker_ref,
                request_history_log.replace("\n", "；"),
            )
        await self._notify_state(connected=False, reason=reason, source="无头连接")
        if not self._shutdown_requested:
            self.schedule_reconnect()

    def _format_request_history(self, *, limit: int = 8) -> str:
        impl = self._impl
        return (
            impl.format_recent_request_history(limit=limit) if impl is not None else ""
        )

    async def _notify_state(
        self,
        *,
        connected: bool,
        reason: str,
        source: str,
    ) -> None:
        if self._state_notifier is None:
            return
        try:
            await self._state_notifier(
                connected=connected,
                reason=reason,
                source=source,
                user_id=int(self.user_id),
            )
        except Exception:
            logger.warning("headless state notifier failed", exc_info=True)

    def schedule_reconnect(self) -> None:
        """触发自动重连。若重连任务已在运行或未启用重连则跳过。"""
        if self._shutdown_requested or self._reconnect_retries == 0:
            return
        if self._reconnect_task is not None and not self._reconnect_task.done():
            logger.debug(
                "headless reconnect already active: worker_ref=%s",
                self._worker_ref,
            )
            return
        self._reconnect_task = self._spawn(
            self._auto_reconnect(),
            name=f"headless-reconnect-{self._worker_ref}",
        )

    async def _auto_reconnect(self) -> None:
        """带指数退避的游戏级自动重连，重新执行完整登录流程。

        reconnect_retries < 0 时无限重试，> 0 时重试指定次数。
        """
        if self._password is None or self._login_server_url is None:
            raise RuntimeError
        delay = self._reconnect_delay
        infinite = self._reconnect_retries < 0
        attempt = 0
        while infinite or attempt < self._reconnect_retries:
            attempt += 1
            retries_label = "∞" if infinite else str(self._reconnect_retries)
            logger.info(
                "headless reconnect scheduled: worker_ref=%s delay=%.1fs attempt=%s/%s",
                self._worker_ref,
                delay,
                attempt,
                retries_label,
            )

            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return

            try:
                await self.login()
            except asyncio.CancelledError:
                return
            except Exception as error:
                logger.warning(
                    "headless reconnect failed: worker_ref=%s attempt=%s/%s error_type=%s",
                    self._worker_ref,
                    attempt,
                    retries_label,
                    type(error).__name__,
                )
            else:
                logger.info(
                    "headless reconnect succeeded: worker_ref=%s",
                    self._worker_ref,
                )
                await self._notify_state(
                    connected=True,
                    reason="",
                    source="无头自动重连",
                )
                return

            delay = min(delay * 2, self._reconnect_delay_max)

        logger.error(
            "headless reconnect exhausted: worker_ref=%s retries=%s",
            self._worker_ref,
            self._reconnect_retries,
        )

    @property
    def _worker_ref(self) -> str:
        return reference_digest(str(self.user_id))

    def _stop_reconnect(self) -> None:
        if self._reconnect_task is not None and not self._reconnect_task.done():
            self._reconnect_task.cancel()
        self._reconnect_task = None

    async def get_team_info(self, team_id: int) -> SimpleTeamInfo:
        """获取战队信息。"""
        _head, body = await self.send_and_wait(COMMAND_ID.TEAM_GET_INFO, team_id)
        return body

    async def get_user_info(self, user_id: int) -> UserInfo:
        """获取用户信息。"""
        _head, body = await self.send_and_wait(COMMAND_ID.GET_USER_INFO, user_id)
        return body

    async def get_more_user_info(self, user_id: int) -> MoreInfo:
        """获取用户详细信息（注册时间、成就、精灵数等）。"""
        _head, body = await self.send_and_wait(COMMAND_ID.GET_MORE_USER_INFO, user_id)
        return body

    async def get_limit_pool_vote(self, sub_key: int) -> list[RankEntry]:
        """获取巅峰限制池投票排行榜信息。"""
        _head, body = await self.send_and_wait(
            COMMAND_ID.GET_DAILY_RANK_INFO,
            DailyRankParam(key=191, sub_key=sub_key, start=0, end=19),
        )
        return _rank_entries(body)

    async def get_semi_limit_pool_vote(self, sub_key: int) -> list[RankEntry]:
        """获取巅峰准限制池投票排行榜信息。"""
        _head, body = await self.send_and_wait(
            COMMAND_ID.GET_DAILY_RANK_INFO,
            DailyRankParam(key=192, sub_key=sub_key, start=0, end=29),
        )
        return _rank_entries(body)

    async def get_peak_suit_rank(
        self, sub_key: int, peak_type: PeakType
    ) -> list[PeakItemData]:
        count_key, win_key = PEAK_SUIT_KEY_MAP[peak_type]
        count_body, win_body = await asyncio.gather(
            self.send_and_wait(
                COMMAND_ID.GET_DAILY_RANK_INFO,
                DailyRankParam(key=count_key, sub_key=sub_key, start=0, end=19),
            ),
            self.send_and_wait(
                COMMAND_ID.GET_DAILY_RANK_INFO,
                DailyRankParam(key=win_key, sub_key=sub_key, start=0, end=19),
            ),
        )  # 胜场数
        return _merge_win_and_count_rank(win_body[1], count_body[1])

    async def get_peak_title_rank(
        self, sub_key: int, peak_type: PeakType
    ) -> list[PeakItemData]:
        count_key, win_key = PEAK_TITLE_KEY_MAP[peak_type]
        count_body, win_body = await asyncio.gather(
            self.send_and_wait(
                COMMAND_ID.GET_DAILY_RANK_INFO,
                DailyRankParam(key=count_key, sub_key=sub_key, start=0, end=19),
            ),
            self.send_and_wait(
                COMMAND_ID.GET_DAILY_RANK_INFO,
                DailyRankParam(key=win_key, sub_key=sub_key, start=0, end=19),
            ),
        )
        return _merge_win_and_count_rank(win_body[1], count_body[1])

    async def get_peak_pet_rank(
        self, sub_key: int, peak_type: PeakType
    ) -> tuple[list[PeakItemData], list[RankEntry]]:
        key_1, key_2, key_3 = PEAK_PET_KEY_MAP[peak_type]
        win_body, count_body, ban_body = await asyncio.gather(
            self.send_and_wait(
                COMMAND_ID.GET_DAILY_RANK_INFO,
                DailyRankParam(key=key_1, sub_key=sub_key, start=0, end=29),
            ),
            self.send_and_wait(
                COMMAND_ID.GET_DAILY_RANK_INFO,
                DailyRankParam(key=key_2, sub_key=sub_key, start=0, end=29),
            ),
            self.send_and_wait(
                COMMAND_ID.GET_DAILY_RANK_INFO,
                DailyRankParam(key=key_3, sub_key=sub_key, start=0, end=19),
            ),
        )
        return (
            _merge_win_and_count_rank(win_body[1], count_body[1], length=20),
            _rank_entries(ban_body[1]),
        )

    async def get_user_online_info(self, user_id: int) -> OnLineInfo | None:
        """当用户不在线时返回 None。"""
        _head, body = await self.send_and_wait(COMMAND_ID.SEE_ONLINE, 1, user_id)
        try:
            return body.infos[0]
        except IndexError:
            return None

    @staticmethod
    async def _fetch_login_server_addr(url: str) -> Address:
        async with httpx.AsyncClient() as http:
            resp = await http.get(url)
            resp.raise_for_status()
            text = resp.text.strip()
        all_server_addr = text.split("|")
        addr = random.choice(all_server_addr).split(":")  # nosec B311
        return Address(addr[0], int(addr[1]))

    @staticmethod
    async def _fetch_session_token(account: str, password: str) -> bytes:
        timestamp = str(int(time.time() * 1000))
        callback = f"jQuery19008830978978300397_{timestamp}"
        params = {
            "r": "userIdentity/authenticate",
            "callback": callback,
            "account": account,
            "rememberAcc": "false",
            "passwd": password,
            "rememberPwd": "true",
            "vericode": "",
            "game": "02",
            "tad": "none",
            "_": timestamp,
        }

        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                "https://account-co.61.com/index.php", params=params
            )
            response.raise_for_status()

        payload = SeerGame.parse_jsonp(response.text.strip(), callback)
        if payload.get("result") != 0:
            err_msg = payload.get("err_desc") or payload
            raise ValueError(f"登录失败: {err_msg}")
        data = payload.get("data") or {}
        if not (session := data.get("session")):
            raise ValueError("响应中缺少 session")
        try:
            return bytes.fromhex(session)
        except ValueError as exc:
            raise ValueError("session 格式错误") from exc

    @staticmethod
    def parse_jsonp(response_text: str, expected_callback: str | None = None) -> dict:
        suffix = ");"
        if not response_text.endswith(suffix):
            raise ValueError("回调格式不正确")
        open_paren = response_text.find("(")
        if open_paren == -1:
            raise ValueError("响应缺少括号")
        actual_callback = response_text[:open_paren]
        if expected_callback and not actual_callback.startswith(expected_callback):
            raise ValueError(f"回调名称不匹配: {actual_callback}")
        json_text = response_text[open_paren + 1 : -len(suffix)]
        return json.loads(json_text)

    @staticmethod
    def build_login_packet(session_bytes: bytes) -> bytes:
        return session_bytes + bytearray.fromhex(
            "74616F6D65650000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000B38000000015043000000000000000000000000000000002710000000010000000100000002756E6974795F6170705F74616F6D656500000000000000000000000000000000636F6D2E74616F6D65652E736565722E6D6F62696C65000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000004E6974726F414E3531352D35352841636572290000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
        )
