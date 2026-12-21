# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any, Final, Self

from jmapy.capability.mail.email import Email
from jmapy.models import ID
from jmapy.orm import (
    DataType,
    NullDictReference,
    NullListReference,
    NullReference,
    Reference,
    ResponseType,
    SetError,
)
from jmapy.orm.base import (
    DEFAULT,
    DEFAULT_ACCOUNT,
    MethodCall,
    MethodChain,
    MethodResponse,
    ReferenceBase,
    bind_arg,
)
from jmapy.orm.set import Patch, resolve_update

MDN_SENT: Final = "$mdnsent"
"""
The keyword of an email whose MDN has been sent, always in lowercase (RFC 9007,
section 1.2). `MDN.send` sets it on each email it answers, and the server
refuses to answer an email that has it (``mdnAlreadySent``).
"""

DISPOSITION_NOTIFICATION_TO: Final = "Disposition-Notification-To"
"""
The header by which a message asks for an MDN, naming where to send it (RFC
8098, section 2.1). The server refuses to answer an email without it.
"""


class ActionMode(StrEnum):
    """What led to the disposition (RFC 8098, section 3.2.6.1)."""

    MANUAL = "manual-action"
    """The user did it: what a client should send unless told otherwise."""
    AUTOMATIC = "automatic-action"
    """It was done without the user, by a rule or a server."""


class SendingMode(StrEnum):
    """Who decided that this MDN is sent (RFC 8098, section 3.2.6.1)."""

    MANUALLY = "mdn-sent-manually"
    """The user agreed to this MDN: what a client should send unless told otherwise."""
    AUTOMATICALLY = "mdn-sent-automatically"
    """The client was set up to send MDNs without asking."""


class DispositionType(StrEnum):
    """What happened to the message (RFC 8098, section 3.2.6.2)."""

    DELETED = "deleted"
    """It was deleted, read or not."""
    DISPATCHED = "dispatched"
    """It was printed, faxed or forwarded, perhaps without being displayed."""
    DISPLAYED = "displayed"
    """It was displayed to the reader, which doesn't mean it was read."""
    PROCESSED = "processed"
    """A rule or a server handled it without displaying it."""


class Disposition(DataType):
    """
    What happened to the message an MDN answers, and how (RFC 9007, section 2).

    The values are lowercase here, though RFC 8098 writes the sending modes
    with capitals: ``MDN/parse`` lowercases what it reads.
    """

    action_mode: Reference[Self, ActionMode] = Reference(ActionMode)
    sending_mode: Reference[Self, SendingMode] = Reference(SendingMode)
    type: Reference[Self, DispositionType] = Reference(DispositionType)


class MDN(DataType):
    """
    A message disposition notification, or read receipt (RFC 9007, section 2).

    The objects are not stored: there is no ``MDN/get``. `send` makes a message
    from each and sends it to the address an email's Disposition-Notification-To
    header names, and `parse` reads the MDNs the account received.

    For `send`, `for_email_id` and `disposition` are needed. The server fills
    in what else is left out: a `subject` and `text_body` of its own, and
    `final_recipient` from the identity the MDNs are sent as. It sets
    `original_recipient` and `original_message_id` from the email, and the
    server-set properties can't be sent. ``MDN/parse`` gives what the MDN holds,
    and the server may leave out what it has no value for.
    """

    # Not null for MDN/send; null from MDN/parse when the server can't tell
    # which email the MDN is about (RFC 9007, section 2.2).
    for_email_id: NullReference[Self, ID] = NullReference(ID)
    """The email the MDN answers, of the account the MDN is sent from."""
    disposition: Reference[Self, Disposition] = Reference(Disposition)
    subject: NullReference[Self, str] = NullReference(str, default=None)
    """The MDN message's Subject header."""
    text_body: NullReference[Self, str] = NullReference(str, default=None)
    """The part of the MDN for a person to read, as plain text."""
    include_original_message: Reference[Self, bool] = Reference(bool, default=False)
    """Whether the MDN carries the original message, as its third part."""
    # camelCase that to_camel would write "reportingUa" (RFC 9007, section 2)
    reporting_ua: NullReference[Self, str] = NullReference(
        str, default=None, attr_name="reportingUA"
    )
    """
    The name of the client making the MDN, for its Reporting-UA field (RFC
    8098, section 3.2.1). None leaves the field out, which tells the sender less.
    """
    final_recipient: NullReference[Self, str] = NullReference(str, default=None)
    """
    The recipient the MDN is for, as ``"rfc822; joe@example.com"``. Left out,
    the server takes it from the identity. A value the identity may not use is
    refused with ``forbiddenFrom`` (section 5).
    """
    extension_fields: NullDictReference[Self, str, str] = NullDictReference(
        str, str, default=None
    )
    """Extension fields of the MDN by name (RFC 8098, section 3.3)."""
    mdn_gateway: NullReference[Self, str] = NullReference(str, init=False)
    """The gateway that translated a non-Internet notification into this MDN."""
    original_recipient: NullReference[Self, str] = NullReference(str, init=False)
    """The recipient's address as the sender of the email gave it."""
    original_message_id: NullReference[Self, str] = NullReference(str, init=False)
    """The Message-ID header of the email the MDN answers, not its JMAP id."""
    error: NullListReference[Self, str] = NullListReference(str, init=False)
    """What went wrong, when the disposition has the ``error`` modifier."""

    @classmethod
    def send(
        cls,
        identity_id: ID,
        send: Mapping[ID, Self],
        on_success_update_email: Mapping[ID, Patch[Email]] | None = None,
        account_id: ID | Reference[Any, ID] | DEFAULT_ACCOUNT = DEFAULT,
    ) -> MethodChain["MDNSendResponse"]:
        """
        Send MDNs for received emails (``MDN/send``, RFC 9007, section 2.1).

        `send` holds the MDNs by creation ids of your choosing. `identity_id` is
        the `Identity` they are sent as, from jmapy-submission.

        Each email answered must have its `MDN_SENT` keyword set by the same call,
        or the server refuses it. Left out, ``on_success_update_email`` does that:
        it is ``{"#<creation id>": {Email.keywords[MDN_SENT]: True}}`` for each
        MDN. Pass it to change more of each email, keyed the same way, and set
        the keyword too. The server answers for that ``Email/set`` as well, which
        ``response.implicit(SetResponse[Email])`` reads.

        The request names jmapy-mail's capability in ``using``, as RFC 9007
        requires, so start the session with `MailCapability` too.
        """
        if on_success_update_email is None:
            # "The server MUST reject an MDN/send that does not result in setting
            # the keyword $mdnsent", and the key is "always a backward reference
            # to the creation id" (RFC 9007, section 2.1).
            on_success_update_email = {
                f"#{creation_id}": {Email.keywords[MDN_SENT]: True}
                for creation_id in send
            }
        return MethodChain(
            [
                MethodCall(
                    "MDN/send",
                    {
                        **bind_arg("accountId", account_id),
                        **bind_arg("identityId", identity_id),
                        **bind_arg("send", send),
                        **bind_arg(
                            "onSuccessUpdateEmail",
                            resolve_update(on_success_update_email),
                        ),
                    },
                    MethodResponse.__new_call_id__(),
                    MDNSendResponse,
                    None,
                    # "using" must hold the mail capability as well (section 2.1)
                    refers_to=("Email",),
                )
            ]
        )

    @classmethod
    def parse(
        cls,
        blob_ids: Iterable[ID] | ReferenceBase[Any, list[ID]],
        account_id: ID | Reference[Any, ID] | DEFAULT_ACCOUNT = DEFAULT,
    ) -> MethodChain["MDNParseResponse"]:
        """
        Read MDNs from blobs (``MDN/parse``, RFC 9007, section 2.2).

        `blob_ids` are messages that may be MDNs: the `blob_id` of received
        emails, or the ``mdn_blob_ids`` of an `EmailSubmission`. Each comes back
        parsed, not parsable or not found. A server may refuse too many ids at
        once with ``requestTooLarge``.
        """
        return MethodChain(
            [
                MethodCall(
                    "MDN/parse",
                    {
                        **bind_arg("accountId", account_id),
                        **bind_arg("blobIds", blob_ids),
                    },
                    MethodResponse.__new_call_id__(),
                    MDNParseResponse,
                    None,
                )
            ]
        )


class MDNSendResponse(ResponseType):
    """
    The result of ``MDN/send`` (RFC 9007, section 2.1), by creation id.

    Each MDN in `sent` holds only what the server filled in, such as
    `~MDN.final_recipient` and `~MDN.original_message_id`. `not_sent` has a
    `SetError` for each MDN refused: ``mdnAlreadySent`` if the email has
    `MDN_SENT` already, ``notFound`` if the email isn't there or doesn't ask for
    an MDN, ``forbiddenFrom`` for a final recipient the identity may not use.
    Each is None when it would be empty.
    """

    account_id: Reference[Self, ID] = Reference(ID)
    sent: NullDictReference[Self, ID, MDN] = NullDictReference(ID, MDN, default=None)
    not_sent: NullDictReference[Self, ID, SetError] = NullDictReference(
        ID, SetError, default=None
    )


class MDNParseResponse(ResponseType):
    """
    The result of ``MDN/parse`` (RFC 9007, section 2.2).

    `parsed` has an `MDN` for each blob id that is one; `not_parsable` the ids
    of blobs that aren't MDNs, and `not_found` those the account doesn't have.
    Each is None when it would be empty.
    """

    account_id: Reference[Self, ID] = Reference(ID)
    parsed: NullDictReference[Self, ID, MDN] = NullDictReference(ID, MDN, default=None)
    not_parsable: NullListReference[Self, ID] = NullListReference(ID, default=None)
    not_found: NullListReference[Self, ID] = NullListReference(ID, default=None)
