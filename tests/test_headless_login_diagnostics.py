import asyncio
import logging
from unittest.mock import AsyncMock

import pytest

from ironsbot.app.lifecycle import TaskOwner
from ironsbot.integrations.headless_seer.command_id import COMMAND_ID
from ironsbot.integrations.headless_seer.core.connect import (
    LoginReplyHeader,
    SeerConnect,
    SeerEncryptConnect,
)
from ironsbot.integrations.headless_seer.login_diagnostics import LoginDiagnostics
from ironsbot.integrations.headless_seer.packets.head import HeadInfo
from ironsbot.integrations.headless_seer.type_hint import (
    CommandID,
    SocketRecvPacketBody,
)
from ironsbot.services.operations.headless_errors import SocketRecvError


@pytest.mark.asyncio
@pytest.mark.parametrize("game_socket", [False, True])
async def test_capture_matching_header_before_decode(
    monkeypatch: pytest.MonkeyPatch, *, game_socket: bool
) -> None:
    owner = TaskOwner()
    connect = (SeerEncryptConnect if game_socket else SeerConnect)(
        asyncio.get_running_loop(), spawn=owner.create
    )
    command = COMMAND_ID.LOGIN_IN if game_socket else COMMAND_ID.COMMEND_ONLINE
    send = AsyncMock()
    monkeypatch.setattr(connect, "send", send)
    task = asyncio.create_task(connect.send_and_wait(command))
    await asyncio.sleep(0)
    other = HeadInfo("1", COMMAND_ID.RANGE_ONLINE, 12345678, 12)
    connect._capture_login_reply(other)
    assert connect.login_reply(command) is None
    header = HeadInfo("1", command, 12345678, 1555)
    monkeypatch.setattr(connect, "recv_bytes", AsyncMock(return_value=header.pack()))
    expected = SocketRecvError if game_socket else Exception
    with pytest.raises(expected):
        await connect.recv_packet()
    with pytest.raises(expected):
        await task
    assert connect.login_reply(command) == LoginReplyHeader(
        int(command), 1555, 1555 if game_socket else None, late=False
    )
    send.assert_awaited_once_with(command)


@pytest.mark.asyncio
async def test_login_reply_arriving_during_timeout_drain_is_labeled_late(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = TaskOwner()
    connect = SeerEncryptConnect(asyncio.get_running_loop(), spawn=owner.create)
    command = COMMAND_ID.LOGIN_IN
    monkeypatch.setattr(connect, "send", AsyncMock())
    header = HeadInfo("1", command, 12345678, 1555)
    monkeypatch.setattr(connect, "recv_bytes", AsyncMock(return_value=header.pack()))
    drain = connect._drain_timed_out_request

    async def receive_during_drain(
        command_id: CommandID,
        future: asyncio.Future[tuple[HeadInfo, SocketRecvPacketBody]],
    ) -> bool:
        with pytest.raises(SocketRecvError):
            await connect.recv_packet()
        return await drain(command_id, future)

    monkeypatch.setattr(connect, "_drain_timed_out_request", receive_during_drain)
    with pytest.raises(TimeoutError):
        await connect.send_and_wait(command, timeout=0)
    assert connect.login_reply(command) == LoginReplyHeader(
        int(command), 1555, 1555, late=True
    )


def test_diagnostic_reports_missing_and_late_without_payload(
    caplog: pytest.LogCaptureFixture,
) -> None:
    diagnostics = LoginDiagnostics()
    error = TimeoutError("sensitive-test-marker")
    with caplog.at_level(logging.WARNING):
        diagnostics.failure("game_login", 1001, None, error)
        diagnostics.failure("game_login", 1001, None, error)
        diagnostics.failure(
            "game_login", 1001, LoginReplyHeader(1001, 6, None, late=True), error
        )
    assert len(caplog.records) == 2  # noqa: PLR2004 - one line per signature
    assert (
        "received_cmd=None raw_header_result=None result_code=None reply=no_reply"
        in caplog.text
    )
    assert (
        "received_cmd=1001 raw_header_result=6 result_code=None reply=late"
        in caplog.text
    )
    assert "sensitive-test-marker" not in caplog.text
