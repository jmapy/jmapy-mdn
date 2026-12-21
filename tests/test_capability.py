# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

from jmapy.session import JMAPSession

from jmapy.capability.mdn import MDN, MDNCapability
from jmapy.capability.mdn import __all__ as exported
from tests.fakes import ACCOUNT, URN, FakeMDNServer, run


def test_the_capability() -> None:
    assert MDNCapability.URN == "urn:ietf:params:jmap:mdn"
    assert set(MDNCapability.DATA_TYPES) == {MDN}
    assert set(exported) == {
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
    }


def test_the_session_runs_the_capability(
    server: FakeMDNServer,
) -> None:
    async def scenario(session: JMAPSession) -> None:
        capability = session.capabilities[URN]
        assert isinstance(capability, MDNCapability)
        assert capability.session is session
        # Both are empty objects (RFC 9007, section 1.3)
        assert capability.settings.model_dump() == {}
        assert capability.account_settings(ACCOUNT).model_dump() == {}

    run(server, scenario)
