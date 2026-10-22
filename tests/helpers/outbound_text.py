from ironsbot.core.outbound import OutboundMessage
from ironsbot.core.platform import Platform
from ironsbot.integrations.onebot.message_rendering import (
    render_onebot_outbound_message,
)
from ironsbot.integrations.qq_official.message_rendering import (
    QQOfficialTextPayload,
    render_qq_official_outbound_message,
)


def render_outbound_text(platform: Platform, text: str) -> str:
    message = OutboundMessage.from_text(text)
    if platform is Platform.ONEBOT:
        segments = render_onebot_outbound_message(message)
        assert len(segments) == 1 and segments[0]["type"] == "text"
        return str(segments[0]["data"]["text"])
    assert platform is Platform.QQ_OFFICIAL
    payloads = render_qq_official_outbound_message(message)
    assert len(payloads) == 1 and isinstance(payloads[0], QQOfficialTextPayload)
    return payloads[0].content
