# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""What MDN's methods send, and what its models read (RFC 9007, section 2)."""

from typing import Any

import pytest
from jmapy.capability.mail.email import Email
from jmapy.orm.base import DEFAULT_ACCOUNT, MethodCall
from pydantic import TypeAdapter, ValidationError

from jmapy.capability.mdn import (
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

type JSON = dict[str, Any]

DISPOSITION: JSON = {
    "actionMode": "manual-action",
    "sendingMode": "mdn-sent-manually",
    "type": "displayed",
}


def displayed() -> Disposition:
    return Disposition(
        action_mode=ActionMode.MANUAL,
        sending_mode=SendingMode.MANUALLY,
        type=DispositionType.DISPLAYED,
    )


def only_call(calls: list[MethodCall]) -> MethodCall:
    [call] = calls
    return call


def test_the_keyword_and_the_header() -> None:
    # Lowercase, always (section 1.2); the header of RFC 8098, section 2.1
    assert MDN_SENT == "$mdnsent"
    assert DISPOSITION_NOTIFICATION_TO == "Disposition-Notification-To"


def test_the_values_of_a_disposition() -> None:
    # Section 2: these strings and no others
    assert {mode.value for mode in ActionMode} == {"manual-action", "automatic-action"}
    assert {mode.value for mode in SendingMode} == {
        "mdn-sent-manually",
        "mdn-sent-automatically",
    }
    assert {kind.value for kind in DispositionType} == {
        "deleted",
        "dispatched",
        "displayed",
        "processed",
    }


def test_send_sends_each_mdn_and_sets_mdnsent_on_each_email() -> None:
    call = only_call(
        MDN.send(
            "i1",
            {
                "r1": MDN(for_email_id="e1", disposition=displayed()),
                "r2": MDN(for_email_id="e2", disposition=displayed()),
            },
        ).calls
    )

    assert call.method_name == "MDN/send"
    assert isinstance(call.args.pop("accountId"), DEFAULT_ACCOUNT)
    assert call.args == {
        "identityId": "i1",
        "send": {
            "r1": {"forEmailId": "e1", "disposition": DISPOSITION},
            "r2": {"forEmailId": "e2", "disposition": DISPOSITION},
        },
        # By a backward reference to each creation id (section 2.1)
        "onSuccessUpdateEmail": {
            "#r1": {"keywords/$mdnsent": True},
            "#r2": {"keywords/$mdnsent": True},
        },
    }
    assert call.resp_cls is MDNSendResponse
    # The request names mail in "using" too (section 2.1)
    assert call.refers_to == ("Email",)


def test_send_sends_every_property_by_its_name() -> None:
    call = only_call(
        MDN.send(
            "i1",
            {
                "r": MDN(
                    for_email_id="e1",
                    disposition=Disposition(
                        action_mode=ActionMode.AUTOMATIC,
                        sending_mode=SendingMode.AUTOMATICALLY,
                        type=DispositionType.PROCESSED,
                    ),
                    subject="Seen",
                    text_body="It was seen.",
                    include_original_message=True,
                    reporting_ua="Mailer 1.0",
                    final_recipient="rfc822; alice@example.com",
                    extension_fields={"X-Note": "hi"},
                )
            },
            account_id="a2",
        ).calls
    )

    assert call.args["accountId"] == "a2"
    assert call.args["send"] == {
        "r": {
            "forEmailId": "e1",
            "disposition": {
                "actionMode": "automatic-action",
                "sendingMode": "mdn-sent-automatically",
                "type": "processed",
            },
            "subject": "Seen",
            "textBody": "It was seen.",
            "includeOriginalMessage": True,
            # Not "reportingUa", as to_camel would write it
            "reportingUA": "Mailer 1.0",
            "finalRecipient": "rfc822; alice@example.com",
            "extensionFields": {"X-Note": "hi"},
        }
    }


def test_send_leaves_out_what_is_not_given() -> None:
    # The server fills it in (section 2.1); includeOriginalMessage's default is
    # false, which the server knows
    mdn = MDN(for_email_id="e1", disposition=displayed())

    assert mdn.to_dict() == {"forEmailId": "e1", "disposition": DISPOSITION}


def test_send_sends_the_email_update_given_as_it_is() -> None:
    call = only_call(
        MDN.send(
            "i1",
            {"r": MDN(for_email_id="e1", disposition=displayed())},
            on_success_update_email={
                "#r": {
                    Email.keywords[MDN_SENT]: True,
                    "keywords/$seen": True,
                }
            },
        ).calls
    )

    assert call.args["onSuccessUpdateEmail"] == {
        "#r": {"keywords/$mdnsent": True, "keywords/$seen": True}
    }


def test_parse_asks_for_each_blob() -> None:
    call = only_call(MDN.parse(["b1", "b2"], account_id="a2").calls)

    assert call.method_name == "MDN/parse"
    assert call.args == {"accountId": "a2", "blobIds": ["b1", "b2"]}
    assert call.resp_cls is MDNParseResponse
    # Only the MDN capability: the blobs are the account's
    assert call.refers_to == ()


def test_parse_takes_the_blobs_from_another_call() -> None:
    chain = Email.get(["e1"], properties=[Email.blob_id]).then(
        # Typed as one id, though it names the list of them
        lambda got: MDN.parse(got.list.all.blob_id)  # pyright: ignore[reportArgumentType]
    )
    get, parse = chain.calls

    assert parse.args["#blobIds"] == {
        "resultOf": get.call_id,
        "name": "Email/get",
        "path": "/list/*/blobId",
    }


def test_an_mdn_as_mdn_parse_gives_it() -> None:
    # Every property, as Stalwart 1.3 gives what an MDN has
    answer = TypeAdapter(MDNParseResponse).validate_python(
        {
            "accountId": "a1",
            "parsed": {
                "b1": {
                    "forEmailId": "e1",
                    "subject": "Read: Lunch",
                    "textBody": "Displayed.",
                    "includeOriginalMessage": True,
                    "reportingUA": "Mailer 1.0",
                    "disposition": {
                        "actionMode": "automatic-action",
                        "sendingMode": "mdn-sent-automatically",
                        "type": "deleted",
                    },
                    "mdnGateway": "dns; gateway.example.com",
                    "originalRecipient": "rfc822; alice@example.com",
                    "finalRecipient": "rfc822; alice@example.com",
                    "originalMessageId": "<m1@example.com>",
                    "error": ["mailbox full", "try again"],
                    "extensionFields": {"X-EXTENSION-EXAMPLE": "example.com"},
                }
            },
        }
    )

    assert answer.parsed is not None
    mdn = answer.parsed["b1"]
    assert mdn.for_email_id == "e1"
    assert mdn.subject == "Read: Lunch"
    assert mdn.text_body == "Displayed."
    assert mdn.include_original_message is True
    assert mdn.reporting_ua == "Mailer 1.0"
    assert mdn.disposition.action_mode is ActionMode.AUTOMATIC
    assert mdn.disposition.sending_mode is SendingMode.AUTOMATICALLY
    assert mdn.disposition.type is DispositionType.DELETED
    assert mdn.mdn_gateway == "dns; gateway.example.com"
    assert mdn.original_recipient == "rfc822; alice@example.com"
    assert mdn.final_recipient == "rfc822; alice@example.com"
    assert mdn.original_message_id == "<m1@example.com>"
    assert mdn.error == ["mailbox full", "try again"]
    assert mdn.extension_fields == {"X-EXTENSION-EXAMPLE": "example.com"}


def test_an_mdn_without_what_it_has_no_value_for() -> None:
    # Stalwart 1.3 leaves those out, and includeOriginalMessage when false: the
    # nullable ones read None, and includeOriginalMessage has to be asked for
    answer = TypeAdapter(MDNParseResponse).validate_python(
        {"accountId": "a1", "parsed": {"b1": {"disposition": DISPOSITION}}}
    )

    assert answer.parsed is not None
    mdn = answer.parsed["b1"]
    assert mdn.for_email_id is None
    assert mdn.subject is None
    assert mdn.extension_fields is None
    with pytest.raises(TypeError):
        _ = mdn.include_original_message
    assert mdn.value_of(MDN.include_original_message, default=False) is False


def test_a_disposition_mdn_parse_must_have_lowercased() -> None:
    # Case sensitive here, and MDN/parse lowercases (section 2): a server that
    # didn't is refused, not read as some other value
    with pytest.raises(ValidationError):
        _ = TypeAdapter(Disposition).validate_python(
            {**DISPOSITION, "sendingMode": "MDN-sent-manually"}
        )


def test_answers_left_out_read_as_none() -> None:
    # Stalwart 1.3 leaves out what RFC 9007 makes null when empty
    sent = TypeAdapter(MDNSendResponse).validate_python({"accountId": "a1"})
    parsed = TypeAdapter(MDNParseResponse).validate_python({"accountId": "a1"})

    assert (sent.sent, sent.not_sent) == (None, None)
    assert (parsed.parsed, parsed.not_parsable, parsed.not_found) == (None, None, None)


def test_the_answers_as_null() -> None:
    # As RFC 9007 writes them (sections 2.1 and 2.2)
    sent = TypeAdapter(MDNSendResponse).validate_python(
        {"accountId": "a1", "sent": None, "notSent": None}
    )
    parsed = TypeAdapter(MDNParseResponse).validate_python(
        {"accountId": "a1", "parsed": None, "notParsable": None, "notFound": None}
    )

    assert (sent.sent, sent.not_sent) == (None, None)
    assert (parsed.parsed, parsed.not_parsable, parsed.not_found) == (None, None, None)
