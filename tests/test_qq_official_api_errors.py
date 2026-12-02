from __future__ import annotations

import httpx
import pytest

from ironsbot.core.delivery_attempt import (
    DeliveryProgress,
    controlled_delivery,
    delivery_progress,
)
from ironsbot.core.outbound import DeliveryFailureKind
from ironsbot.integrations.qq_official.api_errors import (
    QQOfficialApiError,
    QQOfficialHttpClient,
    QQOfficialPartialDeliveryError,
    qq_official_exception_result,
)
from ironsbot.integrations.qq_official.delivery_diagnostics import delivery_phase

_HTTP_TOO_MANY_REQUESTS_STATUS = 429


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("phase", "code", "already_submitted", "controlled", "expected"),
    [
        ("upload_complete", "850027", False, True, DeliveryFailureKind.RETRYABLE),
        ("upload_complete", "850027", True, True, DeliveryFailureKind.UNCERTAIN),
        ("upload_complete", "850027", False, False, DeliveryFailureKind.PERMANENT),
        ("upload_confirm", "850027", False, True, DeliveryFailureKind.PERMANENT),
        ("message_submit", "850027", False, True, DeliveryFailureKind.PERMANENT),
        ("upload_complete", "11255", False, True, DeliveryFailureKind.PERMANENT),
    ],
)
async def test_upload_timeout_retries_only_proven_pre_submit(
    *,
    phase: str,
    code: str,
    already_submitted: bool,
    controlled: bool,
    expected: DeliveryFailureKind,
) -> None:
    token = controlled_delivery.set(controlled)
    progress = delivery_progress.set(
        DeliveryProgress(may_have_submitted=already_submitted)
    )
    try:
        with pytest.raises(RuntimeError) as caught:
            async with delivery_phase(phase):
                raise QQOfficialApiError(
                    http_status=400, api_code=code, message="test", trace_id=None
                )
        result = qq_official_exception_result(caught.value)
        assert result.failure_kind is expected
        assert result.failure_phase == phase
    finally:
        delivery_progress.reset(progress)
        controlled_delivery.reset(token)


@pytest.mark.asyncio
async def test_http_boundary_preserves_api_code_status_and_trace() -> None:
    async def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            _HTTP_TOO_MANY_REQUESTS_STATUS,
            json={"code": 40034100, "message": "quota exceeded"},
            headers={"x-tps-trace-id": "trace-1"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as inner:
        client = QQOfficialHttpClient(inner)
        with pytest.raises(QQOfficialApiError) as raised:
            await client.request("POST", "https://example.test/messages")

    error = raised.value
    assert error.http_status == _HTTP_TOO_MANY_REQUESTS_STATUS
    assert error.api_code == "40034100"
    assert error.trace_id == "trace-1"


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (
            QQOfficialApiError(
                http_status=400,
                api_code="40034128",
                message="passive limit",
                trace_id="trace-permanent",
            ),
            DeliveryFailureKind.PERMANENT,
        ),
        (
            QQOfficialApiError(
                http_status=500,
                api_code="50055002",
                message="temporary failure",
                trace_id="trace-retry",
            ),
            DeliveryFailureKind.UNCERTAIN,
        ),
        (
            httpx.ConnectTimeout("uncertain"),
            DeliveryFailureKind.RETRYABLE,
        ),
    ],
)
def test_exception_classification_uses_typed_fields(
    error: Exception,
    kind: DeliveryFailureKind,
) -> None:
    result = qq_official_exception_result(error)

    assert not result.delivered
    assert result.failure_kind is kind


def test_wrapped_api_error_preserves_structured_failure_fields() -> None:
    api_error = QQOfficialApiError(
        http_status=400,
        api_code="11255",
        message="target unavailable",
        trace_id="trace-wrapped",
    )
    sdk_error = RuntimeError()
    sdk_error.__cause__ = api_error
    result = qq_official_exception_result(sdk_error)

    assert not result.delivered
    assert result.error_code == "11255"
    assert result.error_message == "target unavailable"
    assert result.trace_id == "trace-wrapped"
    assert result.failure_kind is DeliveryFailureKind.PERMANENT


def test_partial_delivery_is_uncertain_and_preserves_api_fields() -> None:
    api_error = QQOfficialApiError(
        http_status=400,
        api_code="11255",
        message="target unavailable",
        trace_id="trace-partial",
    )
    partial = QQOfficialPartialDeliveryError("first-message")
    partial.__cause__ = api_error

    result = qq_official_exception_result(partial)

    assert not result.delivered
    assert result.message_id == "first-message"
    assert result.error_code == "11255"
    assert result.error_message == "QQ Official message was only partially delivered"
    assert result.trace_id == "trace-partial"
    assert result.failure_kind is DeliveryFailureKind.UNCERTAIN
