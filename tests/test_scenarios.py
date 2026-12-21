# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""Sending and parsing MDNs through the fake server, as a user would."""

import pytest
from jmapy.capability.mail import MailCapability
from jmapy.capability.mail.email import Addresses, Email, EmailAddress, Text
from jmapy.capability.submission import Identity, SubmissionCapability
from jmapy.errors import JMAPYError, JMAPYMethodError
from jmapy.models import ID
from jmapy.orm import and_
from jmapy.orm.set import SetResponse
from jmapy.session import JMAPSession

from jmapy.capability.mdn import (
    DISPOSITION_NOTIFICATION_TO,
    MDN,
    MDN_SENT,
    ActionMode,
    Disposition,
    DispositionType,
    MDNCapability,
    MDNParseResponse,
    MDNSendResponse,
    SendingMode,
)
from tests.fakes import (
    EMAIL,
    MAIL_URN,
    SENDER,
    SUBMISSION_URN,
    URN,
    FakeMDNServer,
    message,
    report,
    run,
)


def disposition(
    kind: DispositionType = DispositionType.DISPLAYED,
    *,
    automatic: bool = False,
) -> Disposition:
    return Disposition(
        action_mode=ActionMode.AUTOMATIC if automatic else ActionMode.MANUAL,
        sending_mode=SendingMode.AUTOMATICALLY if automatic else SendingMode.MANUALLY,
        type=kind,
    )


async def send(
    session: JMAPSession,
    server: FakeMDNServer,
    **mdns: MDN,
) -> MDNSendResponse:
    response = await session.execute(MDN.send(server.identity_id, mdns))
    return response.expect_first()


async def parse(session: JMAPSession, *blob_ids: ID) -> MDNParseResponse:
    return (await session.execute(MDN.parse(blob_ids))).expect_first()


def test_answering_an_email_that_asks_for_a_receipt(server: FakeMDNServer) -> None:
    asking = server.deliver(message())
    _ = server.deliver(message("No receipt asked", receipt_to=None))

    async def scenario(session: JMAPSession) -> None:
        # The emails that ask, and haven't had their MDN
        found = await session.execute(
            Email.query(
                filter=and_(
                    Email.header_contains(DISPOSITION_NOTIFICATION_TO),
                    Email.not_keyword(MDN_SENT),
                )
            ).then(Identity.get())
        )
        query, identities = found.expect_all()
        assert query.ids == [asking]
        identity = identities.list[0].id

        response = await session.execute(
            MDN.send(
                identity,
                {"r": MDN(for_email_id=asking, disposition=disposition())},
            )
        )

        answer = response.expect_first()
        assert answer.not_sent is None
        assert answer.sent is not None
        # What the server filled in, which the request left out (section 2.1)
        filled = answer.sent["r"]
        assert filled.subject == "Read: World domination"
        assert filled.text_body is not None
        assert filled.text_body.startswith('Your message "World domination" was')
        assert filled.final_recipient == f"rfc822; {EMAIL}"
        assert filled.original_message_id == "<199509192301.23456@example.org>"
        # The email now has $mdnsent, by the Email/set the call made
        emails = response.implicit(SetResponse[Email])
        assert list(emails.updated or {}) == [asking]
        assert server.emails[asking]["keywords"] == {MDN_SENT: True}

    run(server, scenario)

    [mdn] = server.outbox
    assert mdn.to == SENDER
    assert mdn.message["Subject"] == "Read: World domination"
    # RFC 8098 writes the sending mode with capitals (section 3.2.6)
    report_part = mdn.message.get_payload(1)
    assert "manual-action/MDN-sent-manually; displayed" in str(report_part)
    # mail's capability is in "using" with the MDN's (RFC 9007, section 2.1)
    using = server.using()
    assert {MAIL_URN, URN} <= using
    assert SUBMISSION_URN not in using


RETURN_PATH = ("Return-Path", f"<{SENDER}>")
"""Where the messages that ask for an MDN came from: the address that asks."""


def test_an_mdn_with_everything_given(server: FakeMDNServer) -> None:
    asking = server.deliver(message(headers=[RETURN_PATH]))

    async def scenario(session: JMAPSession) -> None:
        answer = await send(
            session,
            server,
            r=MDN(
                for_email_id=asking,
                disposition=disposition(DispositionType.PROCESSED, automatic=True),
                subject="Handled",
                text_body="A rule filed it.",
                include_original_message=True,
                reporting_ua="Mailer 1.0",
                final_recipient=f"rfc822; {EMAIL}",
                extension_fields={"X-Rule": "filing"},
            ),
        )

        # Nothing left to fill in but what only the server sets
        assert answer.sent is not None
        filled = answer.sent["r"]
        assert filled.original_message_id == "<199509192301.23456@example.org>"
        assert (filled.subject, filled.text_body, filled.final_recipient) == (
            None,
            None,
            None,
        )

    run(server, scenario)

    sent = server.outbox[0].message
    assert sent["Subject"] == "Handled"
    # Sent by an automatic action (RFC 8098, section 5)
    assert sent["Auto-Submitted"] == "auto-replied"
    # The text, the report and the original message
    assert len(list(sent.iter_parts())) == 3


def test_sending_an_mdn_and_parsing_it(server: FakeMDNServer) -> None:
    # What went out, read back as the sender would read it
    asking = server.deliver(message())

    async def scenario(session: JMAPSession) -> None:
        _ = await send(
            session,
            server,
            r=MDN(
                for_email_id=asking,
                disposition=disposition(DispositionType.DELETED),
                reporting_ua="Mailer 1.0",
                extension_fields={"X-Rule": "filing"},
            ),
        )
        received = server.deliver(server.outbox[0].raw)
        blob_id = server.blob_of(received)

        answer = await parse(session, blob_id)

        assert answer.parsed is not None
        mdn = answer.parsed[blob_id]
        assert mdn.subject == "Not read: World domination"
        assert mdn.reporting_ua == "Mailer 1.0"
        assert mdn.disposition.type is DispositionType.DELETED
        assert mdn.final_recipient == f"rfc822; {EMAIL}"
        assert mdn.original_message_id == "<199509192301.23456@example.org>"
        assert mdn.extension_fields == {"X-Rule": "filing"}
        # The account has the original message, as the one it answered
        assert mdn.for_email_id == asking
        # Not sent with the original
        assert mdn.value_of(MDN.include_original_message, default=False) is False

    run(server, scenario)


def test_a_receipt_is_sent_once(server: FakeMDNServer) -> None:
    answered = server.deliver(message(), keywords=[MDN_SENT])
    asking = server.deliver(message("Second"))

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            MDN.send(
                server.identity_id,
                {
                    "again": MDN(for_email_id=answered, disposition=disposition()),
                    "first": MDN(for_email_id=asking, disposition=disposition()),
                },
            )
        )

        answer = response.expect_first()
        assert answer.not_sent is not None
        assert answer.not_sent["again"].type == "mdnAlreadySent"
        assert list(answer.sent or {}) == ["first"]
        # Only the email of the one sent is changed
        assert list(response.implicit(SetResponse[Email]).updated or {}) == [asking]

    run(server, scenario)

    assert len(server.outbox) == 1


def test_what_the_server_refuses_to_send(server: FakeMDNServer) -> None:
    asking = server.deliver(message())
    not_asking = server.deliver(message(receipt_to=None))

    async def scenario(session: JMAPSession) -> None:
        answer = await send(
            session,
            server,
            # Section 2.1's notFound: no such email, or it doesn't ask for one
            gone=MDN(for_email_id="nowhere", disposition=disposition()),
            unasked=MDN(for_email_id=not_asking, disposition=disposition()),
            # Section 5: an address the identity may not use
            other=MDN(
                for_email_id=asking,
                disposition=disposition(),
                final_recipient="rfc822; mallory@example.com",
            ),
            # forEmailId MUST NOT be null for MDN/send (section 2)
            none=MDN(for_email_id=None, disposition=disposition()),
        )

        assert answer.sent is None
        assert answer.not_sent is not None
        refused = {key: error.type for key, error in answer.not_sent.items()}
        assert refused == {
            "gone": "notFound",
            "unasked": "notFound",
            "other": "forbiddenFrom",
            "none": "invalidProperties",
        }
        assert answer.not_sent["none"].properties == ["forEmailId"]

    run(server, scenario)

    assert server.outbox == []
    # No email was changed, so there is no Email/set
    assert server.emails[asking]["keywords"] == {}


def test_an_unknown_identity_refuses_the_call(server: FakeMDNServer) -> None:
    asking = server.deliver(message())

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            MDN.send(
                "nobody",
                {"r": MDN(for_email_id=asking, disposition=disposition())},
            )
        )

        with pytest.raises(JMAPYMethodError) as error:
            _ = response.expect_first()
        assert error.value.type == "invalidArguments"

    run(server, scenario)


def test_an_unknown_account_refuses_the_call(server: FakeMDNServer) -> None:
    # Stalwart's error, and RFC 8620's: RFC 9007 says invalidArguments
    asking = server.deliver(message())

    async def scenario(session: JMAPSession) -> None:
        sending = await session.execute(
            MDN.send(
                server.identity_id,
                {"r": MDN(for_email_id=asking, disposition=disposition())},
                account_id="a2",
            )
        )
        parsing = await session.execute(
            MDN.parse(
                [server.blob_of(asking)],
                account_id="a2",
            )
        )

        with pytest.raises(JMAPYMethodError) as error:
            _ = sending.expect_first()
        assert error.value.type == "accountNotFound"
        with pytest.raises(JMAPYMethodError) as error:
            _ = parsing.expect_first()
        assert error.value.type == "accountNotFound"

    run(server, scenario)
    assert server.outbox == []


def test_an_email_update_without_mdnsent_refuses_the_call(
    server: FakeMDNServer,
) -> None:
    # The server MUST reject it (section 2.1), with invalidArguments as Stalwart
    asking = server.deliver(message())

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            MDN.send(
                server.identity_id,
                {"r": MDN(for_email_id=asking, disposition=disposition())},
                on_success_update_email={"#r": {"keywords/$seen": True}},
            )
        )

        with pytest.raises(JMAPYMethodError) as error:
            _ = response.expect_first()
        assert error.value.type == "invalidArguments"

    run(server, scenario)

    assert server.outbox == []


def test_an_email_update_with_more_than_mdnsent(server: FakeMDNServer) -> None:
    asking = server.deliver(message())

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            MDN.send(
                server.identity_id,
                {"r": MDN(for_email_id=asking, disposition=disposition())},
                on_success_update_email={
                    "#r": {
                        Email.keywords[MDN_SENT]: True,
                        Email.keywords["$seen"]: True,
                    }
                },
            )
        )

        assert list(response.expect_first().sent or {}) == ["r"]

    run(server, scenario)

    assert server.emails[asking]["keywords"] == {MDN_SENT: True, "$seen": True}


def test_sending_needs_the_mail_capability(server: FakeMDNServer) -> None:
    # The request must name mail (section 2.1), which a session without it can't
    async def scenario(session: JMAPSession) -> None:
        with pytest.raises(JMAPYError):
            _ = await session.execute(
                MDN.send(
                    "i1",
                    {"r": MDN(for_email_id="e1", disposition=disposition())},
                )
            )

    run(server, scenario, MDNCapability)

    assert server.api_requests == []


def test_parsing_needs_only_the_mdn_capability(server: FakeMDNServer) -> None:
    blob_id = server.blob_of(server.deliver(message()))

    async def scenario(session: JMAPSession) -> None:
        answer = await parse(session, blob_id)

        assert answer.not_parsable == [blob_id]

    run(server, scenario, MDNCapability)

    assert server.using() == {
        "urn:ietf:params:jmap:core",
        URN,
    }


def test_reading_the_receipts_received(server: FakeMDNServer) -> None:
    # The account sent a message asking for a receipt, and got one back
    original = server.deliver(
        message(sender=EMAIL, to=SENDER, message_id="<lunch@example.com>"),
        role="sent",
    )
    receipt = server.deliver(
        report(
            fields=[
                ("Reporting-UA", "joes-pc.cs.example.com; Foomail 97.1"),
                ("MDN-Gateway", "dns; gateway.example.com"),
                ("Original-Recipient", f"rfc822; {SENDER}"),
                ("Final-Recipient", f"rfc822; {SENDER}"),
                ("Original-Message-ID", "<lunch@example.com>"),
                # Any case in a message; lowercase, without its modifier, parsed
                ("Disposition", "Manual-Action/MDN-Sent-Manually; Processed/error"),
                ("Error", "mailbox full"),
                ("X-EXTENSION-EXAMPLE", "example.com"),
            ],
            original=message(sender=EMAIL, to=SENDER),
        )
    )
    plain = server.deliver(message("Not a receipt"))

    async def scenario(session: JMAPSession) -> None:
        found = await session.execute(
            Email.query(
                filter=Email.header_contains("Content-Type", "disposition-notification")
            )
        )
        assert found.expect_first().ids == [receipt]
        blob_ids = [server.blob_of(i) for i in (receipt, plain)]

        answer = await parse(session, *blob_ids, "nowhere")

        assert answer.parsed is not None
        mdn = answer.parsed[blob_ids[0]]
        assert mdn.for_email_id == original
        assert mdn.subject == "Read receipt for: World domination"
        assert mdn.text_body == "Displayed."
        assert mdn.include_original_message is True
        assert mdn.reporting_ua == "joes-pc.cs.example.com; Foomail 97.1"
        assert mdn.mdn_gateway == "dns; gateway.example.com"
        assert mdn.original_recipient == f"rfc822; {SENDER}"
        assert mdn.final_recipient == f"rfc822; {SENDER}"
        assert mdn.original_message_id == "<lunch@example.com>"
        assert mdn.disposition.action_mode is ActionMode.MANUAL
        assert mdn.disposition.sending_mode is SendingMode.MANUALLY
        assert mdn.disposition.type is DispositionType.PROCESSED
        assert mdn.error == ["mailbox full"]
        assert mdn.extension_fields == {"X-EXTENSION-EXAMPLE": "example.com"}
        assert answer.not_parsable == [blob_ids[1]]
        assert answer.not_found == ["nowhere"]

    run(server, scenario)


def test_a_server_that_doesnt_find_the_original(server: FakeMDNServer) -> None:
    # Stalwart 1.3 gives no forEmailId, which section 2.2 allows
    server.finds_original = False
    _ = server.deliver(message(sender=EMAIL, to=SENDER), role="sent")
    receipt = server.deliver(
        report(
            fields=[
                ("Final-Recipient", f"rfc822; {SENDER}"),
                ("Original-Message-ID", "<199509192301.23456@example.org>"),
                ("Disposition", "manual-action/MDN-sent-manually; displayed"),
            ]
        )
    )
    blob_id = server.blob_of(receipt)

    async def scenario(session: JMAPSession) -> None:
        answer = await parse(session, blob_id)

        assert answer.parsed is not None
        mdn = answer.parsed[blob_id]
        assert mdn.for_email_id is None
        assert mdn.original_message_id == "<199509192301.23456@example.org>"

    run(server, scenario)


def test_too_many_blobs_at_once(server: FakeMDNServer) -> None:
    async def scenario(session: JMAPSession) -> None:
        # Ten at most on Stalwart 1.3, which the session doesn't say
        ten = await session.execute(MDN.parse([f"b{n}" for n in range(10)]))
        eleven = await session.execute(MDN.parse([f"b{n}" for n in range(11)]))

        assert len(ten.expect_first().not_found or []) == 10
        with pytest.raises(JMAPYMethodError) as error:
            _ = eleven.expect_first()
        assert error.value.type == "requestTooLarge"

    run(server, scenario)


def test_an_mdn_sent_automatically(server: FakeMDNServer) -> None:
    # Only to the address of the Return-Path, the one that asks (RFC 8098, 2.1)
    other = ("Return-Path", "<bounces@example.com>")
    emails = {
        "none": server.deliver(message()),
        "other": server.deliver(message(headers=[other])),
        "same": server.deliver(message(headers=[RETURN_PATH])),
    }
    automatically = Disposition(
        action_mode=ActionMode.MANUAL,
        sending_mode=SendingMode.AUTOMATICALLY,
        type=DispositionType.DISPLAYED,
    )

    async def scenario(session: JMAPSession) -> None:
        answer = await send(
            session,
            server,
            **{
                key: MDN(for_email_id=email_id, disposition=automatically)
                for key, email_id in emails.items()
            },
        )

        assert list(answer.sent or {}) == ["same"]
        refused = {key: error.type for key, error in (answer.not_sent or {}).items()}
        assert refused == {"none": "forbidden", "other": "forbidden"}

    run(server, scenario)

    assert server.outbox[0].message["Auto-Submitted"] == "auto-replied"


@pytest.mark.parametrize(
    ("kind", "subject"),
    [
        (DispositionType.DISPLAYED, "Read: World domination"),
        (DispositionType.DELETED, "Not read: World domination"),
        (DispositionType.DISPATCHED, "Dispatched: World domination"),
        (DispositionType.PROCESSED, "Processed: World domination"),
    ],
)
def test_the_subject_the_server_gives(
    server: FakeMDNServer,
    kind: DispositionType,
    subject: str,
) -> None:
    # Stalwart 1.3's, by what happened to the message
    asking = server.deliver(message())

    async def scenario(session: JMAPSession) -> None:
        answer = await send(
            session,
            server,
            r=MDN(for_email_id=asking, disposition=disposition(kind)),
        )

        assert (answer.sent or {})["r"].subject == subject

    run(server, scenario)


@pytest.mark.parametrize("parses_references", [True, False])
def test_parsing_the_blobs_of_another_call(
    server: FakeMDNServer,
    *,
    parses_references: bool,
) -> None:
    server.parses_references = parses_references
    receipt = server.deliver(
        report(fields=[("Disposition", "manual-action/MDN-sent-manually; displayed")])
    )

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            Email.get([receipt], properties=[Email.blob_id]).then(
                # Typed as one id, though it names the list of them
                lambda got: MDN.parse(got.list.all.blob_id)  # pyright: ignore[reportArgumentType]
            )
        )

        _, answer = response.expect_all()
        # Stalwart 1.3 answers as if no blob were asked for
        expected = [server.blob_of(receipt)] if parses_references else []
        assert list(answer.parsed or {}) == expected

    run(server, scenario)


def test_asking_for_a_receipt(server: FakeMDNServer) -> None:
    # As section 3.2 does: a Disposition-Notification-To header on the email
    drafts = server.mailbox_id("drafts")

    async def scenario(session: JMAPSession) -> None:
        draft = Email(
            mailbox_ids={drafts: True},
            from_=[EmailAddress(name="Alice", email=EMAIL)],
            to=[EmailAddress(name="Joe", email=SENDER)],
            subject="Lunch?",
        )
        Email.header(header=DISPOSITION_NOTIFICATION_TO, as_type=Addresses).__set__(
            draft, [EmailAddress(name=None, email=EMAIL)]
        )
        created = await session.execute(Email.set(create={"d": draft}))
        email_id = (created.expect_first().created or {})["d"].id

        got = await session.execute(
            Email.get(
                [email_id],
                properties=[
                    Email.header(header=DISPOSITION_NOTIFICATION_TO, as_type=Text)
                ],
            )
        )

        [email] = got.expect_first().list
        asked = email.header(header=DISPOSITION_NOTIFICATION_TO, as_type=Text)
        assert asked == EMAIL

    run(server, scenario, MDNCapability, MailCapability, SubmissionCapability)
