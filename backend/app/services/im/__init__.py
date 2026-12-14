"""Pluggable IM bot provider layer & requirement monitor notification orchestrator."""

from app.services.im.base import (
    CreateGroupResult,
    IMProvider,
    ImError,
    IncomingImMessage,
    SendMessageResult,
    get_im_provider,
    list_supported_providers,
    register_im_provider,
)
from app.services.im.wps import WpsImProvider

register_im_provider("wps", WpsImProvider)

__all__ = [
    "CreateGroupResult",
    "IMProvider",
    "ImError",
    "IncomingImMessage",
    "SendMessageResult",
    "WpsImProvider",
    "get_im_provider",
    "list_supported_providers",
    "register_im_provider",
]
