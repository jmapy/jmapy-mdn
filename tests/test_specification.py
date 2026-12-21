# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""
The examples of RFC 9007, each as a test.

For each request the specification prints, the library builds the same request:
`sent` gives a chain's calls as they go to the server, to compare with the
example's JSON whole. For each response it prints, `answered` reads it as a
session would read the answer to that chain. The JSON here is copied from the
specification, not written from the library's classes, so a name the library has
wrong fails.

The examples are those of section 3: sending an MDN, with the two answers a
server may give (3.1); asking for one when creating an email (3.2); and parsing
one, with the three answers (3.3). Sections 1 and 2 print none. Where the
specification prints something that isn't JSON, or a name its section 2 doesn't
define, the test says so.
"""

import json
from typing import Any

from jmapy.capability.mail.email import (
    Email,
    EmailAddress,
    Keywords,
    Text,
)
from jmapy.models import JMAPResponse
from jmapy.orm.base import DEFAULT_ACCOUNT, AnyChain, MethodChain
from jmapy.orm.set import SetResponse
from jmapy.response import Response

from jmapy.capability.mdn import (
    DISPOSITION_NOTIFICATION_TO,
    MDN,
    MDN_SENT,
    ActionMode,
    Disposition,
    DispositionType,
    MDNSendResponse,
    SendingMode,
)

type JSON = dict[str, Any]

ACCOUNT = "ue150411c"
"""The account of every example."""

TEXT = (
    "This receipt shows that the email has been displayed on your recipient's "
    "computer.  There is no guarantee it has been read or understood."
)
"""
The textBody of sections 3.1 and 3.3, which the specification prints over three
lines, inside a JSON string, which can't hold a line break: here as one line, each
break a space. Between its sentences are the two spaces it prints there.
"""


def sent(chain: AnyChain, account: str) -> list[list[object]]:
    """
    Return the calls of `chain` as a request sends them: its methodCalls.

    In `account` where a call names none, as a session fills in. The call ids
    are "0", "1" and so on, in the result references too, as the examples of
    the specification number them: jmapy's own are random, and a client may use
    any (RFC 8620, section 3.2). Through JSON, as the request goes.
    """
    ids = {call.call_id: str(place) for place, call in enumerate(chain.calls)}
    calls = [
        [
            call.method_name,
            {
                # A result reference is the value of an argument named "#..."
                key: {**value, "resultOf": ids[value["resultOf"]]}
                if key.startswith("#")
                else account
                if isinstance(value, DEFAULT_ACCOUNT)
                else value
                for key, value in call.args.items()  # pyright: ignore[reportAny]
            },
            ids[call.call_id],
        ]
        for call in chain.calls
    ]
    return json.loads(json.dumps(calls))  # pyright: ignore[reportAny]


def answered[*Ts](
    chain: MethodChain[*Ts],
    responses: list[list[object]],
) -> Response[*Ts]:
    """
    Read an example's responses, its methodResponses, as the answer to `chain`.

    Each response's call id is a number, the place of the call it answers, as
    `sent` numbers them. Read as a session reads the server's answer, so that a
    response the server adds to a call is its implicit one.
    """
    invocations = [
        [name, args, chain.calls[int(str(call_id))].call_id]
        for name, args, call_id in responses
    ]
    return Response(
        JMAPResponse.model_validate(
            {"methodResponses": invocations, "sessionState": "s1"}
        ),
        tuple(chain.calls),
    )


def displayed() -> Disposition:
    """Give the disposition of the examples: displayed, by the user's own action."""
    return Disposition(
        action_mode=ActionMode.MANUAL,
        sending_mode=SendingMode.MANUALLY,
        type=DispositionType.DISPLAYED,
    )


def receipt() -> MethodChain[MDNSendResponse]:
    """Build the MDN/send of section 3.1."""
    return MDN.send(
        identity_id="I64588216",
        send={
            "k1546": MDN(
                for_email_id="Md45b47b4877521042cec0938",
                subject="Read receipt for: World domination",
                text_body=TEXT,
                reporting_ua="joes-pc.cs.example.com; Foomail 97.1",
                disposition=displayed(),
                extension_fields={"EXTENSION-EXAMPLE": "example.com"},
            )
        },
    )


SEND_EXAMPLE: list[list[object]] = [
    [
        "MDN/send",
        {
            "accountId": "ue150411c",
            "identityId": "I64588216",
            "send": {
                "k1546": {
                    "forEmailId": "Md45b47b4877521042cec0938",
                    "subject": "Read receipt for: World domination",
                    "textBody": TEXT,
                    "reportingUA": "joes-pc.cs.example.com; Foomail 97.1",
                    "disposition": {
                        "actionMode": "manual-action",
                        "sendingMode": "mdn-sent-manually",
                        "type": "displayed",
                    },
                    "extension": {"EXTENSION-EXAMPLE": "example.com"},
                }
            },
            "onSuccessUpdateEmail": {"#k1546": {"keywords/$mdnsent": True}},
        },
        "0",
    ]
]
"""The request of section 3.1, as printed."""


def as_section_2_names(example: list[list[object]]) -> list[list[object]]:
    """
    Rename the "extension" of the request of section 3.1 "extensionFields".

    Section 2 defines no MDN property "extension": the extension fields are
    "extensionFields". The library sends what section 2 defines. (Stalwart 1.3
    ignores the "extension", and sends the MDN without the field.)
    """
    copied = json.loads(json.dumps(example))  # pyright: ignore[reportAny]
    mdn = copied[0][1]["send"]["k1546"]  # pyright: ignore[reportAny]
    mdn["extensionFields"] = mdn.pop("extension")  # pyright: ignore[reportAny]
    return copied  # pyright: ignore[reportAny]


def test_sending_an_mdn_for_a_received_email() -> None:
    # Section 3.1. onSuccessUpdateEmail is the one the library makes when it
    # isn't given: $mdnsent set on the email of each MDN.
    assert sent(receipt(), ACCOUNT) == as_section_2_names(SEND_EXAMPLE)


def test_sending_an_mdn_with_the_email_update_given() -> None:
    # Section 3.1, with onSuccessUpdateEmail as the example gives it
    chain = MDN.send(
        identity_id="I64588216",
        send={
            "k1546": MDN(
                for_email_id="Md45b47b4877521042cec0938",
                subject="Read receipt for: World domination",
                text_body=TEXT,
                reporting_ua="joes-pc.cs.example.com; Foomail 97.1",
                disposition=displayed(),
                extension_fields={"EXTENSION-EXAMPLE": "example.com"},
            )
        },
        on_success_update_email={"#k1546": {Email.keywords[MDN_SENT]: True}},
    )

    assert sent(chain, ACCOUNT) == as_section_2_names(SEND_EXAMPLE)


def test_the_answer_to_an_mdn_sent() -> None:
    # Section 3.1: the MDN/send answered, and the Email/set it made after it
    response = answered(
        receipt(),
        [
            [
                "MDN/send",
                {
                    "accountId": "ue150411c",
                    "sent": {
                        "k1546": {
                            "finalRecipient": "rfc822; john@example.com",
                            "originalMessageId": "<199509192301.23456@example.org>",
                        }
                    },
                },
                "0",
            ],
            [
                "Email/set",
                {
                    "accountId": "ue150411c",
                    "oldState": "23",
                    "newState": "42",
                    "updated": {"Md45b47b4877521042cec0938": {}},
                },
                "0",
            ],
        ],
    )

    answer = response.expect_first()
    assert answer.account_id == "ue150411c"
    assert answer.not_sent is None
    assert answer.sent is not None
    mdn = answer.sent["k1546"]
    assert mdn.final_recipient == "rfc822; john@example.com"
    assert mdn.original_message_id == "<199509192301.23456@example.org>"
    # Only what the server filled in
    assert mdn.subject is None
    emails = response.implicit(SetResponse[Email])
    assert (emails.old_state, emails.new_state) == ("23", "42")
    assert list(emails.updated or {}) == ["Md45b47b4877521042cec0938"]


def test_the_answer_to_an_mdn_already_sent() -> None:
    # Section 3.1: $mdnsent was set already
    response = answered(
        receipt(),
        [
            [
                "MDN/send",
                {
                    "accountId": "ue150411c",
                    "notSent": {
                        "k1546": {
                            "type": "mdnAlreadySent",
                            "description": "$mdnsent keyword is already present",
                        }
                    },
                },
                "0",
            ]
        ],
    )

    answer = response.expect_first()
    assert answer.sent is None
    assert answer.not_sent is not None
    error = answer.not_sent["k1546"]
    assert error.type == "mdnAlreadySent"
    assert error.description == "$mdnsent keyword is already present"


def test_asking_for_an_mdn_when_sending_an_email() -> None:
    # Section 3.2, an Email/set of jmapy-mail's. The example is abridged: the
    # "..." after the subject stands for the rest of the email, which this
    # leaves out too. jmapy-mail's Email takes no header property when created,
    # so the header is set through the property's descriptor.
    draft = Email(
        mailbox_ids={"2ea1ca41b38e": True},
        keywords={Keywords.SEEN: True, Keywords.DRAFT: True},
        from_=[EmailAddress(name="Joe Bloggs", email="joe@example.com")],
        to=[EmailAddress(name="John", email="john@example.com")],
        subject="World domination",
    )
    asks = Email.header(header=DISPOSITION_NOTIFICATION_TO, as_type=Text)
    asks.__set__(draft, "joe@example.com")

    assert sent(Email.set(create={"k2657": draft}), ACCOUNT) == [
        [
            "Email/set",
            {
                "accountId": "ue150411c",
                "create": {
                    "k2657": {
                        "mailboxIds": {"2ea1ca41b38e": True},
                        "keywords": {"$seen": True, "$draft": True},
                        "from": [{"name": "Joe Bloggs", "email": "joe@example.com"}],
                        "to": [{"name": "John", "email": "john@example.com"}],
                        "header:Disposition-Notification-To:asText": (
                            "joe@example.com"
                        ),
                        "subject": "World domination",
                    }
                },
            },
            "0",
        ]
    ]


BLOB = "0f9f65ab-dc7b-4146-850f-6e4881093965"
"""The blob of section 3.3."""


def test_parsing_a_received_mdn() -> None:
    # Section 3.3
    assert sent(MDN.parse([BLOB]), ACCOUNT) == [
        [
            "MDN/parse",
            {
                "accountId": "ue150411c",
                "blobIds": ["0f9f65ab-dc7b-4146-850f-6e4881093965"],
            },
            "0",
        ]
    ]


def test_the_answer_to_an_mdn_parsed() -> None:
    # Section 3.3
    response = answered(
        MDN.parse([BLOB]),
        [
            [
                "MDN/parse",
                {
                    "accountId": "ue150411c",
                    "parsed": {
                        "0f9f65ab-dc7b-4146-850f-6e4881093965": {
                            "forEmailId": "Md45b47b4877521042cec0938",
                            "subject": "Read receipt for: World domination",
                            "textBody": TEXT,
                            "reportingUA": "joes-pc.cs.example.com; Foomail 97.1",
                            "disposition": {
                                "actionMode": "manual-action",
                                "sendingMode": "mdn-sent-manually",
                                "type": "displayed",
                            },
                            "finalRecipient": "rfc822; john@example.com",
                            "originalMessageId": "<199509192301.23456@example.org>",
                        }
                    },
                },
                "0",
            ]
        ],
    )

    answer = response.expect_first()
    assert answer.not_found is None
    assert answer.not_parsable is None
    assert answer.parsed is not None
    mdn = answer.parsed[BLOB]
    assert mdn.for_email_id == "Md45b47b4877521042cec0938"
    assert mdn.subject == "Read receipt for: World domination"
    assert mdn.text_body == TEXT
    assert mdn.reporting_ua == "joes-pc.cs.example.com; Foomail 97.1"
    assert mdn.disposition.action_mode is ActionMode.MANUAL
    assert mdn.disposition.sending_mode is SendingMode.MANUALLY
    assert mdn.disposition.type is DispositionType.DISPLAYED
    assert mdn.final_recipient == "rfc822; john@example.com"
    assert mdn.original_message_id == "<199509192301.23456@example.org>"
    # What the example leaves out reads as None, and includeOriginalMessage as
    # its default, false (section 2)
    assert mdn.mdn_gateway is None
    assert mdn.original_recipient is None
    assert mdn.error is None
    assert mdn.extension_fields is None
    assert mdn.value_of(MDN.include_original_message, default=False) is False


def test_the_answer_to_a_blob_not_found() -> None:
    # Section 3.3
    response = answered(
        MDN.parse([BLOB]),
        [
            [
                "MDN/parse",
                {
                    "accountId": "ue150411c",
                    "notFound": ["0f9f65ab-dc7b-4146-850f-6e4881093965"],
                },
                "0",
            ]
        ],
    )

    answer = response.expect_first()
    assert answer.parsed is None
    assert answer.not_found == [BLOB]


def test_the_answer_to_a_blob_not_parsable() -> None:
    # Section 3.3
    response = answered(
        MDN.parse([BLOB]),
        [
            [
                "MDN/parse",
                {
                    "accountId": "ue150411c",
                    "notParsable": ["0f9f65ab-dc7b-4146-850f-6e4881093965"],
                },
                "0",
            ]
        ],
    )

    answer = response.expect_first()
    assert answer.parsed is None
    assert answer.not_parsable == [BLOB]
