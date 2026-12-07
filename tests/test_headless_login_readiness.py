import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from ironsbot.app.lifecycle import TaskOwner
from ironsbot.integrations.headless_seer import game as game_module
from ironsbot.integrations.headless_seer.command_id import COMMAND_ID
from ironsbot.integrations.headless_seer.core.listener import EventListener
from ironsbot.integrations.headless_seer.game import Address, SeerGame
from ironsbot.services.operations.headless_activity import HeadlessOperationTracker


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["stable", "connect_failure", "read_timeout", "replaced"]
)
async def test_login_uses_connection_not_stale_maintenance_notice(  # noqa: C901, PLR0915 - two-stage login and read replay
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    announcement_requests: list[str] = []
    commands: list[object] = []
    timeout_read = False
    client_factory = httpx.AsyncClient

    def announcement(request: httpx.Request) -> httpx.Response:
        announcement_requests.append(str(request.url))
        return httpx.Response(200, json=[{"type": 3, "content": "旧维护公告"}])

    monkeypatch.setattr(
        game_module.httpx,
        "AsyncClient",
        lambda: client_factory(transport=httpx.MockTransport(announcement)),
    )

    async def session(*_args: object) -> bytes:
        return b"test-session"

    async def address(_url: str) -> Address:
        return Address("example.invalid", 1234)

    async def no_sleep(_seconds: float) -> None:
        return

    class Connection:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.event_listener: EventListener[Any, Any, Any] = EventListener()
            self.is_connected = False

        async def connect(self, _host: str, _port: int) -> None:
            if outcome == "connect_failure":
                raise ConnectionError
            self.is_connected = True

        def disconnect(self) -> None:
            self.is_connected = False

        async def send_and_wait(
            self, command: object, *_args: object, **_kwargs: object
        ) -> Any:
            commands.append(command)
            if command == COMMAND_ID.GET_USER_INFO and timeout_read:
                raise TimeoutError
            if command == COMMAND_ID.COMMEND_ONLINE:
                return None, SimpleNamespace(
                    svr_list=[
                        SimpleNamespace(
                            online_id=1,
                            ip=b"example.invalid",
                            port=1234,
                        )
                    ]
                )
            return None, b"ok"

    async def login_connection(*_args: object, **_kwargs: object) -> Connection:
        return Connection()

    monkeypatch.setattr(SeerGame, "_fetch_session_token", staticmethod(session))
    monkeypatch.setattr(SeerGame, "_fetch_login_server_addr", staticmethod(address))
    monkeypatch.setattr(game_module.SeerConnect, "new_client", login_connection)
    monkeypatch.setattr(game_module, "SeerEncryptConnect", Connection)
    monkeypatch.setattr(game_module.asyncio, "sleep", no_sleep)
    owner = TaskOwner()
    confirmed: list[datetime] = []
    stable: list[datetime] = []
    elapsed = 0.0
    monkeypatch.setattr(game_module, "time", SimpleNamespace(monotonic=lambda: elapsed))

    async def game_ready(confirmed_at: datetime) -> None:
        confirmed.append(confirmed_at)

    async def game_stable(logged_at: datetime, _checked_at: datetime) -> None:
        stable.append(logged_at)

    game = SeerGame(
        123456,
        "test-only",
        login_server_url="https://example.invalid",
        operations=HeadlessOperationTracker(),
        spawn=owner.create,
        game_login_notifier=game_ready,
        game_stable_notifier=game_stable,
    )
    if outcome == "connect_failure":
        with pytest.raises(ConnectionError):
            await game.login()
        assert not game.is_logged_in
    else:
        await game.login()
        assert game.is_logged_in
        await asyncio.gather(*tuple(owner.tasks))
        await game.login()
        assert len(confirmed) == 1 and confirmed[0].utcoffset() is not None
        elapsed = 5.0
        if outcome == "read_timeout":
            timeout_read = True
            with pytest.raises(TimeoutError):
                await game.send_and_wait(COMMAND_ID.GET_USER_INFO)
            timeout_read = False
        else:
            await game.send_and_wait(COMMAND_ID.GET_USER_INFO)
        assert not stable and not owner.tasks
        if outcome == "replaced":
            game.logout()
            await game.login()
            await asyncio.gather(*tuple(owner.tasks))
        elapsed = 60.0
        assert not stable and not owner.tasks
        await game.send_and_wait(COMMAND_ID.GET_USER_INFO)
        await asyncio.gather(*tuple(owner.tasks))
        login_commands = [
            COMMAND_ID.COMMEND_ONLINE,
            COMMAND_ID.RANGE_ONLINE,
            COMMAND_ID.LOGIN_IN,
        ]
        if outcome == "replaced":
            assert not stable
            assert commands == [
                *login_commands,
                COMMAND_ID.GET_USER_INFO,
                *login_commands,
                COMMAND_ID.GET_USER_INFO,
            ]
            elapsed = 65.0
            await game.send_and_wait(COMMAND_ID.GET_USER_INFO)
            await asyncio.gather(*tuple(owner.tasks))
            assert stable == confirmed[1:]
        else:
            assert stable == ([] if outcome == "read_timeout" else confirmed)
            assert commands == [
                *login_commands,
                COMMAND_ID.GET_USER_INFO,
                COMMAND_ID.GET_USER_INFO,
            ]
        game.logout()
    if outcome == "connect_failure":
        assert not confirmed
    assert announcement_requests == []
