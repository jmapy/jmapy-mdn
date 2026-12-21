# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from typing import ClassVar

from jmapy.capability.base import CapabilityType
from jmapy.orm import DataType
from jmapy.session import JMAPSession
from pydantic import BaseModel

from jmapy.capability.mdn.mdn import (
    DISPOSITION_NOTIFICATION_TO,
    MDN,
    MDN_SENT,
    ActionMode,
    Disposition,
    DispositionType,
    MDNParseResponse,
    MDNSendResponse,
    SendingMode,
)

__all__ = (
    "DISPOSITION_NOTIFICATION_TO",
    "MDN",
    "MDN_SENT",
    "ActionMode",
    "Disposition",
    "DispositionType",
    "MDNAccountSettings",
    "MDNCapability",
    "MDNParseResponse",
    "MDNSendResponse",
    "MDNSessionSettings",
    "SendingMode",
)


class MDNSessionSettings(BaseModel):
    """Its object in the session's capabilities: empty (RFC 9007, section 1.3)."""


class MDNAccountSettings(BaseModel):
    """Its object in an account's accountCapabilities: empty (RFC 9007, 1.3)."""


class MDNCapability[S: JMAPSession](
    CapabilityType[
        S,
        MDNSessionSettings,
        MDNAccountSettings,
    ]
):
    """
    The JMAP MDN capability (RFC 9007).

    Its URN is ``urn:ietf:params:jmap:mdn``.

    A session started with it can send `MDN` objects, read receipts, for the
    emails that ask for one, and parse the MDNs the account receives. Sending
    one changes the email too, so start the session with jmapy-mail's
    ``MailCapability`` as well, and with jmapy-submission's
    ``SubmissionCapability`` to find the ``Identity`` to send it as.

    The capability has no settings: an account that has it can send and parse
    MDNs.
    """

    URN: ClassVar[str] = "urn:ietf:params:jmap:mdn"
    SessionInformation: ClassVar[type[BaseModel]] = MDNSessionSettings
    AccountInformation: ClassVar[type[BaseModel]] = MDNAccountSettings
    # Each type the session sends a request about names this capability in it.
    DATA_TYPES: Sequence[type[DataType]] = (MDN,)

    def __init__(self, session: S) -> None:  # pyright: ignore[reportMissingSuperCall]
        self.session: S = session

    @asynccontextmanager
    async def lifespan(self) -> AsyncGenerator[None]:
        yield
