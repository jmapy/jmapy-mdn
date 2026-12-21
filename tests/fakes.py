# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""
A fake JMAP server with MDNs, for the scenario tests.

`FakeMDNServer` keeps one account's mailboxes, emails and identity in memory,
each email with the message it is, as a blob. `serve` runs it on 127.0.0.1, so
jmapy's own session and request code sends it the requests this library builds,
as it would to a real server. It answers MDN/send and MDN/parse (RFC 9007,
sections 2.1 and 2.2), and of mail (RFC 8621) what the scenarios use:
Mailbox/query, Email/get, Email/query, Email/set's create and update, and
Identity/get. Like a real server it wants basic auth on every endpoint, refuses a
method whose capability the request doesn't name in `using`, and refuses
arguments, properties, filters and sorts it doesn't know, so a misspelt property
name fails a test. Nothing it sends leaves the process: `outbox` keeps each MDN
that went out, as a message.

MDN/send makes a real multipart/report (RFC 8098, section 3) and MDN/parse reads
one with Python's email package, so a test can send an MDN and parse what went
out. `deliver` stages a message arriving, and `message` and `report` make one.

It follows RFC 9007 in what it accepts, and so refuses an MDN/send:

- without the mail capability in `using`, with unknownMethod (section 2.1);
- whose onSuccessUpdateEmail doesn't set $mdnsent for each MDN, by a key of
  "#" and its creation id, with invalidArguments (section 2.1 says the server
  MUST reject it, and names no error; Stalwart 1.3 gives invalidArguments, and
  takes an email's id as the key too);
- an MDN with a property RFC 9007 doesn't define, with invalidProperties.
  Stalwart 1.3 ignores one: it sends an MDN with the "extension" of the RFC's
  example;
- an MDN sent automatically ("mdn-sent-automatically") for a message whose
  Return-Path isn't the one address its Disposition-Notification-To names, which
  RFC 8098 forbids (section 2.1), with forbidden, as Stalwart 1.3.

It answers as Stalwart 1.3 was seen to:

- MDN/send's `sent` holds what the server filled in of what the client left
  out: subject, textBody and finalRecipient, and always originalMessageId. The
  default subject and text are Stalwart's, by disposition type;
- the Email/set that onSuccessUpdateEmail makes answers `updated` with null for
  each email;
- an MDN/send or MDN/parse answer leaves out `sent`, `notSent`, `parsed`,
  `notParsable` and `notFound` when empty, which RFC 9007 makes null;
- MDN/parse leaves out each property the MDN has no value for, and
  includeOriginalMessage when false;
- more than ten blob ids in one MDN/parse is requestTooLarge;
- an accountId it doesn't know is accountNotFound, as RFC 8620 has it for any
  method (section 3.6.2). RFC 9007 says invalidArguments for MDN/send and
  MDN/parse (sections 2.1 and 2.2).

Its Email/query's header condition is RFC 8621's (section 4.4.1). Stalwart 1.3's
matches less: the condition of a name alone matches no email, and with a value
it looks only at the headers it indexes, such as Subject, From and To, not at
Disposition-Notification-To or Content-Type.

Two switches make it answer as Stalwart 1.3 where it does less than the
specifications: `finds_original` is whether MDN/parse gives the forEmailId of an
MDN whose original message the account holds (RFC 9007, section 2.2), and
`parses_references` whether MDN/parse takes its blobIds by a result reference
(RFC 8620, section 3.7). Stalwart 1.3 does neither: set them False to answer as
it does.
"""

import asyncio
import email
import email.policy
import email.utils
import itertools
import re
from collections.abc import AsyncGenerator, Callable, Collection, Coroutine, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from email.message import EmailMessage, Message
from typing import Any, cast

from aiohttp import encode_basic_auth, web
from aiohttp.test_utils import TestServer
from jmapy.auth import BasicLogin
from jmapy.capability.base import CapabilityType
from jmapy.capability.mail import MailCapability
from jmapy.capability.submission import SubmissionCapability
from jmapy.session import JMAPSession, start_session

from jmapy.capability.mdn import MDNCapability

type JSON = dict[str, Any]
type SortKey = str | int
type Conditions = Mapping[str, Callable[[JSON, Any], bool]]
"""
The filter conditions of a type's /query, by the name each has in a
FilterCondition: whether an object matches, given the object and the condition's
value. A filter with any other name is refused.
"""
type Sorts = Mapping[str, Callable[[JSON], SortKey]]
"""The properties a type's /query sorts by, each with the key it sorts an object by."""

ACCOUNT = "a1"
EMAIL = "alice@example.com"
PASSWORD = "hunter2"  # noqa: S105
CORE_URN = "urn:ietf:params:jmap:core"
MAIL_URN = MailCapability.URN
SUBMISSION_URN = SubmissionCapability.URN
URN = MDNCapability.URN

SENDER = "joe@example.com"
"""Who sends the account the messages that ask for an MDN."""

CORE_SETTINGS: JSON = {
    "maxSizeUpload": 50_000_000,
    "maxConcurrentUpload": 4,
    "maxSizeRequest": 10_000_000,
    "maxConcurrentRequests": 4,
    "maxCallsInRequest": 16,
    "maxObjectsInGet": 500,
    "maxObjectsInSet": 500,
    "collationAlgorithms": ["i;ascii-casemap"],
}

MAIL_ACCOUNT_SETTINGS: JSON = {
    "maxMailboxesPerEmail": None,
    "maxMailboxDepth": 10,
    "maxSizeMailboxName": 255,
    "maxSizeAttachmentsPerEmail": 50_000_000,
    "emailQuerySortOptions": ["receivedAt", "size", "subject"],
    "mayCreateTopLevelMailbox": True,
}

SUBMISSION_ACCOUNT_SETTINGS: JSON = {
    "maxDelayedSend": 0,
    "submissionExtensions": {"SIZE": ["50000000"]},
}

SESSION_SETTINGS: JSON = {}
"""The capability's object in the session's capabilities: empty (RFC 9007, 1.3)."""

ACCOUNT_SETTINGS: JSON = {}
"""The capability's object in the account's accountCapabilities: empty too."""

# MDN/send needs mail, and its identityId is an Identity of submission's.
CAPABILITIES: JSON = {
    CORE_URN: CORE_SETTINGS,
    MAIL_URN: {},
    SUBMISSION_URN: {},
    URN: SESSION_SETTINGS,
}
"""Every capability the server has, with its object in the session resource."""

ACCOUNT_CAPABILITIES: JSON = {
    CORE_URN: {},
    MAIL_URN: MAIL_ACCOUNT_SETTINGS,
    SUBMISSION_URN: SUBMISSION_ACCOUNT_SETTINGS,
    URN: ACCOUNT_SETTINGS,
}
"""The same for the account, with each one's object in its accountCapabilities."""

TYPES: tuple[str, ...] = ("Mailbox", "Email", "Identity")
"""The data types the server keeps objects of, by name."""

# The arguments of the standard methods (RFC 8620, section 5). A method is given
# no others, unless the specification adds some: see `_only`.
GET_ARGS = frozenset({"ids", "properties"})
QUERY_ARGS = frozenset(
    {
        "filter",
        "sort",
        "position",
        "anchor",
        "anchorOffset",
        "limit",
        "calculateTotal",
    },
)
SET_ARGS = frozenset({"ifInState", "create", "update", "destroy"})
COMPARATOR = frozenset({"property", "isAscending", "collation"})
"""The properties of a Comparator (RFC 8620, section 5.5)."""

# What the fake serves of mail and submission (RFC 8621)

EMAIL_PROPERTIES = frozenset(
    {
        "id",
        "blobId",
        "threadId",
        "mailboxIds",
        "keywords",
        "size",
        "messageId",
        "from",
        "to",
        "subject",
    },
)
"""The Email properties an Email/get may name, besides header ones (4.1)."""

EMAIL_CREATABLE = frozenset(
    {"mailboxIds", "keywords", "from", "to", "subject", "bodyValues", "textBody"},
)
"""The Email properties the fake's Email/set creates with (4.6)."""

EMAIL_PATCHABLE = frozenset({"mailboxIds", "keywords"})
"""What an update may change: an Email is immutable but for these (4.6)."""

HEADER_PROPERTY = re.compile(r"header:([!-9;-~]+):as(Text|Addresses)")
"""
A header property in the forms the fake serves, asText and asAddresses (4.1.2):
of any header name, which has no ":" and no spaces (RFC 5322, section 2.2).
"""

IDENTITY_PROPERTIES = frozenset(
    {
        "id",
        "name",
        "email",
        "replyTo",
        "bcc",
        "textSignature",
        "htmlSignature",
        "mayDelete",
    },
)
"""The properties of an Identity (RFC 8621, section 6)."""

# MDN (RFC 9007, section 2)

MDN_SETTABLE = frozenset(
    {
        "forEmailId",
        "subject",
        "textBody",
        "includeOriginalMessage",
        "reportingUA",
        "disposition",
        "finalRecipient",
        "extensionFields",
    },
)
"""The properties of an MDN that MDN/send takes."""

MDN_SERVER_SET = frozenset(
    {"mdnGateway", "originalRecipient", "originalMessageId", "error"},
)
"""The properties of an MDN that only the server sets."""

ACTION_MODES = frozenset({"manual-action", "automatic-action"})
SENDING_MODES = frozenset({"mdn-sent-manually", "mdn-sent-automatically"})
DISPOSITION_TYPES = frozenset({"deleted", "dispatched", "displayed", "processed"})
"""The values of a Disposition, lowercase and case sensitive (section 2)."""

MDN_SENT = "$mdnsent"
"""The keyword MDN/send must set, in lowercase (section 1.2)."""

DEFAULT_SUBJECTS = {
    "displayed": "Read: {}",
    "deleted": "Not read: {}",
    "dispatched": "Dispatched: {}",
    "processed": "Processed: {}",
}
"""
Stalwart's subject for an MDN/send that leaves it out, by disposition type, of the
original's subject.
"""

DEFAULT_TEXTS = {
    "displayed": (
        'Your message "{}" was displayed to the recipient. This is no guarantee '
        "that the message has been read or understood.\r\n"
    ),
    "deleted": (
        'Your message "{}" was deleted. The recipient may or may not have seen it.\r\n'
    ),
    "dispatched": (
        'Your message "{}" was dispatched by the recipient without necessarily '
        "being displayed.\r\n"
    ),
    "processed": (
        'Your message "{}" was processed without being displayed to the recipient.\r\n'
    ),
}
"""Stalwart's textBody for an MDN/send that leaves it out, the same way."""

MAX_PARSE = 10
"""
How many blobs one MDN/parse takes: Stalwart 1.3's limit, which the session
doesn't say. More is requestTooLarge (section 2.2).
"""

MDN_PART = "message/disposition-notification"
"""The type of an MDN's second part, its report (RFC 8098, section 3.1)."""

FIELDS = {
    "Reporting-UA": "reportingUA",
    "MDN-Gateway": "mdnGateway",
    "Original-Recipient": "originalRecipient",
    "Final-Recipient": "finalRecipient",
    "Original-Message-ID": "originalMessageId",
}
"""
The fields of an MDN's report part (RFC 8098, section 3.2) with one value, by the
MDN property they are. Disposition and Error are read apart, and any other field
is an extension field (section 3.3).
"""


class MethodError(Exception):
    """A method call's error response (RFC 8620, section 3.6.2)."""

    def __init__(self, kind: str, description: str | None = None) -> None:
        super().__init__(kind)
        self.kind: str = kind
        self.description: str | None = description

    def response(self) -> JSON:
        answer: JSON = {"type": self.kind}
        if self.description is not None:
            answer["description"] = self.description
        return answer


@dataclass
class Call:
    """One method call, as the function that answers it is given it."""

    args: JSON
    """Its arguments, each result reference replaced by the value it names."""
    using: set[str]
    """The capabilities the request names, which an answer may depend on."""
    created_ids: dict[str, str]
    """The server ids of the objects the request has created, by creation id."""
    references: set[str] = field(default_factory=set[str])
    """The arguments given by a result reference, by their names without "#"."""
    added: list[tuple[str, JSON]] = field(default_factory=list[tuple[str, JSON]])
    """
    The responses the method adds after its own, under its call id, as an
    MDN/send adds the Email/set that its onSuccessUpdateEmail makes.
    """


type Method = Callable[[Call], JSON]
"""A method: the call in, its response out. MethodError to refuse it."""


@dataclass
class Sent:
    """An MDN that went out: where to, and the message."""

    to: str
    raw: bytes

    @property
    def message(self) -> "Parsed":
        return _read_message(self.raw)


class FakeMDNServer:
    """An in-memory JMAP server with MDNs, for one account: EMAIL's."""

    def __init__(self) -> None:
        self.finds_original: bool = True
        """
        Whether MDN/parse gives the forEmailId of an MDN whose original the
        account has (RFC 9007, 2.2). Stalwart 1.3 doesn't: set it False.
        """
        self.parses_references: bool = True
        """
        Whether MDN/parse takes its blobIds by a result reference (RFC 8620,
        3.7). Stalwart 1.3 answers as if none were asked for: set it False.
        """
        self.objects: dict[str, dict[str, JSON]] = {name: {} for name in TYPES}
        self.states: dict[str, int] = dict.fromkeys(TYPES, 0)
        self.blobs: dict[str, bytes] = {}
        """The messages of the account's emails, by blob id."""
        self.outbox: list[Sent] = []
        """Each MDN that MDN/send sent."""
        self.api_requests: list[JSON] = []
        """Every API request body, as the server got it."""
        self._ids: itertools.count[int] = itertools.count(1)
        for name in ("Inbox", "Drafts", "Sent"):
            _ = self._add("Mailbox", "M", {"name": name, "role": name.lower()})
        self.identity_id: str = self._add(
            "Identity",
            "I",
            {
                "name": "Alice",
                "email": EMAIL,
                "replyTo": None,
                "bcc": None,
                "textSignature": "",
                "htmlSignature": "",
                "mayDelete": False,
            },
        )

    @property
    def emails(self) -> dict[str, JSON]:
        return self.objects["Email"]

    def blob_of(self, email_id: str) -> str:
        """Give the blob id of an email: its message."""
        return cast("str", self.emails[email_id]["blobId"])

    def using(self) -> set[str]:
        """Give the capabilities the last request named in `using`."""
        return set(cast("list[str]", self.api_requests[-1]["using"]))

    def mailbox_id(self, role: str) -> str:
        mailboxes = self.objects["Mailbox"].items()
        return next(i for i, box in mailboxes if box["role"] == role)

    def deliver(
        self,
        raw: bytes,
        *,
        role: str = "inbox",
        keywords: Collection[str] = (),
    ) -> str:
        """Put the message `raw` in the mailbox of `role`; return its email's id."""
        blob_id = self._new_id("B")
        self.blobs[blob_id] = raw
        parsed = _read_message(raw)
        message_id = parsed["Message-ID"]
        return self._add(
            "Email",
            "E",
            {
                "blobId": blob_id,
                "threadId": self._new_id("T"),
                "mailboxIds": {self.mailbox_id(role): True},
                "keywords": dict.fromkeys(keywords, True),
                "size": len(raw),
                # Without its angle brackets (RFC 8621, section 4.1.2.3)
                "messageId": None if message_id is None else [message_id.strip("<>")],
                "from": _addresses(parsed["From"]),
                "to": _addresses(parsed["To"]),
                "subject": parsed["Subject"],
            },
        )

    def calls(self, method: str) -> list[JSON]:
        """Return the arguments of every call of `method` the server got."""
        return [
            args
            for request in self.api_requests
            for name, args, _ in cast(
                "list[tuple[str, JSON, str]]",
                request["methodCalls"],
            )
            if name == method
        ]

    def _new_id(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids)}"

    def _add(self, data_type: str, prefix: str, obj: JSON) -> str:
        object_id = self._new_id(prefix)
        self.objects[data_type][object_id] = {"id": object_id, **obj}
        self._changed(data_type)
        return object_id

    def _changed(self, data_type: str) -> None:
        """Note a change to an object of `data_type`: its state moves on by one."""
        self.states[data_type] += 1

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._auth])
        _ = app.router.add_get("/.well-known/jmap", self._session)
        _ = app.router.add_post("/api", self._api)
        return app

    @web.middleware
    async def _auth(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Any],
    ) -> web.StreamResponse:
        if request.headers.get("Authorization") != encode_basic_auth(EMAIL, PASSWORD):
            return web.Response(status=401)
        return cast("web.StreamResponse", await handler(request))

    async def _session(self, request: web.Request) -> web.Response:
        base = str(request.url.origin())
        return web.json_response(
            {
                "capabilities": CAPABILITIES,
                "accounts": {
                    ACCOUNT: {
                        "name": EMAIL,
                        "isPersonal": True,
                        "isReadOnly": False,
                        "accountCapabilities": ACCOUNT_CAPABILITIES,
                    },
                },
                "primaryAccounts": dict.fromkeys(CAPABILITIES, ACCOUNT),
                "username": EMAIL,
                "apiUrl": f"{base}/api",
                "downloadUrl": (
                    f"{base}/download/{{accountId}}/{{blobId}}/{{name}}?accept={{type}}"
                ),
                "uploadUrl": f"{base}/upload/{{accountId}}/",
                "eventSourceUrl": (
                    f"{base}/events?types={{types}}&closeafter={{closeafter}}"
                    "&ping={ping}"
                ),
                "state": "s1",
            },
        )

    async def _api(self, request: web.Request) -> web.Response:
        body = cast("JSON", await request.json())
        self.api_requests.append(body)
        using = set(cast("list[str]", body["using"]))
        if unknown := using - set(CAPABILITIES):
            # The whole request is refused (RFC 8620, section 3.6.1)
            return web.json_response(
                {
                    "type": "urn:ietf:params:jmap:error:unknownCapability",
                    "status": 400,
                    "detail": f"Unknown capabilities: {', '.join(sorted(unknown))}",
                },
                status=400,
                content_type="application/problem+json",
            )
        # The server ids of the objects the request's calls create, by creation id
        created_ids = dict(cast("dict[str, str]", body.get("createdIds") or {}))
        responses: list[list[object]] = []
        for name, args, call_id in cast(
            "list[tuple[str, JSON, str]]",
            body["methodCalls"],
        ):
            try:
                answers = self._call(name, args, responses, using, created_ids)
            except MethodError as error:
                answers = [("error", error.response())]
            responses.extend([answer, data, call_id] for answer, data in answers)
        return web.json_response({"methodResponses": responses, "sessionState": "s1"})

    def _call(
        self,
        name: str,
        args: JSON,
        responses: list[list[object]],
        using: set[str],
        created_ids: dict[str, str],
    ) -> list[tuple[str, JSON]]:
        methods: dict[str, tuple[str, Method]] = {
            "MDN/send": (URN, self._send_mdns),
            "MDN/parse": (URN, self._parse_mdns),
            "Mailbox/query": (
                MAIL_URN,
                self._query("Mailbox", {"role": _has_role}, {}),
            ),
            "Email/get": (MAIL_URN, self._get_emails),
            "Email/query": (MAIL_URN, self._query_emails),
            "Email/set": (MAIL_URN, self._set_emails),
            "Identity/get": (
                SUBMISSION_URN,
                self._get("Identity", IDENTITY_PROPERTIES),
            ),
        }
        capability, method = methods.get(name, (None, None))
        # Without the method's capability in `using`, the server acts as if it had
        # no such method (RFC 8620, section 1.8)
        if method is None or capability not in using:
            raise MethodError(kind="unknownMethod")
        call = Call(
            _resolve(args, responses),
            using,
            created_ids,
            {key[1:] for key in args if key.startswith("#")},
        )
        # Stalwart's error, and RFC 8620's: RFC 9007 says invalidArguments
        if call.args.get("accountId") != ACCOUNT:
            raise MethodError(kind="accountNotFound")
        answer = method(call)
        return [(name, {"accountId": ACCOUNT, **answer}), *call.added]

    # The standard methods, for a type that has them just as RFC 8620 does.

    def _get(self, data_type: str, properties: Collection[str]) -> Method:
        """Answer the /get of `data_type`, which has `properties` (RFC 8620, 5.1)."""

        def get(call: Call) -> JSON:
            return _get_result(
                self.objects[data_type],
                call.args,
                state=self.states[data_type],
                known=properties,
            )

        return get

    def _query(self, data_type: str, conditions: Conditions, sorts: Sorts) -> Method:
        """Answer the /query of `data_type` (RFC 8620, section 5.5)."""

        def query(call: Call) -> JSON:
            ids = _results(self.objects[data_type], call.args, conditions, sorts)
            return _query_result(ids, call.args, state=self.states[data_type])

        return query

    # Email (RFC 8621, section 4): what the scenarios use

    def _get_emails(self, call: Call) -> JSON:
        """Answer Email/get, with each header property it asks for (4.1.2)."""
        asked = cast("list[str] | None", call.args.get("properties"))
        headers = [p for p in asked or [] if HEADER_PROPERTY.fullmatch(p)]
        emails = {
            email_id: {**email, **self._headers(email, headers)}
            for email_id, email in self.emails.items()
        }
        return _get_result(
            emails,
            call.args,
            state=self.states["Email"],
            known=[*EMAIL_PROPERTIES, *headers],
            # bodyProperties, fetchTextBodyValues and the rest are Email/get's
            # own (RFC 8621, section 4.2); the fake has no body to give
            extra={
                "bodyProperties",
                "fetchTextBodyValues",
                "fetchHTMLBodyValues",
                "fetchAllBodyValues",
                "maxBodyValueBytes",
            },
        )

    def _headers(self, email: JSON, properties: Collection[str]) -> JSON:
        """Read each header property of `properties` from the email's message."""
        message = _read_message(self.blobs[cast("str", email["blobId"])])
        values: JSON = {}
        for prop in properties:
            name, form = cast(
                "tuple[str, str]",
                cast("re.Match[str]", HEADER_PROPERTY.fullmatch(prop)).groups(),
            )
            # The last instance, or null if the message has none (4.1.3)
            value = message[name]
            if value is None:
                values[prop] = None
            elif form == "Text":
                values[prop] = str(value).strip()
            else:
                values[prop] = _addresses(str(value))
        return values

    def _query_emails(self, call: Call) -> JSON:
        """Answer Email/query, by the conditions the scenarios use (4.4.1)."""

        def header(email: JSON, value: object) -> bool:
            match value:
                case [str(name)]:
                    return self._header(email, name) is not None
                case [str(name), str(text)]:
                    found = self._header(email, name)
                    return found is not None and text.lower() in found.lower()
                case _:
                    raise MethodError(kind="invalidArguments", description="header")

        conditions: Conditions = {
            "header": header,
            "hasKeyword": _has_keyword,
            "notKeyword": _lacks_keyword,
        }
        ids = _results(self.emails, call.args, conditions, {})
        return _query_result(
            ids,
            call.args,
            state=self.states["Email"],
            extra={"collapseThreads"},
        )

    def _header(self, email: JSON, name: str) -> str | None:
        value = _read_message(self.blobs[cast("str", email["blobId"])])[name]
        return None if value is None else str(value)

    def _set_emails(self, call: Call) -> JSON:
        """Answer Email/set: create drafts and update keywords (RFC 8621, 4.6)."""
        _begin_set(call.args, self.states["Email"])
        if call.args.get("destroy") is not None:
            raise MethodError(kind="invalidArguments", description="Not in the fake")
        old_state = self.states["Email"]
        outcome = SetOutcome()
        creations = cast("dict[str, JSON]", call.args.get("create") or {})
        for creation_id, props in creations.items():
            try:
                email_id = self.deliver(
                    self._draft(props),
                    role="drafts",
                    keywords=cast("dict[str, bool]", props.get("keywords") or {}),
                )
            except Refused as refused:
                outcome.not_created[creation_id] = refused.response()
                continue
            # Its mailboxes are those it was created in
            self.emails[email_id]["mailboxIds"] = props["mailboxIds"]
            call.created_ids[creation_id] = email_id
            email = self.emails[email_id]
            outcome.created[creation_id] = {
                key: email[key] for key in ("id", "blobId", "threadId", "size")
            }
        updates = cast("dict[str, JSON]", call.args.get("update") or {})
        for email_id, patch in updates.items():
            if email_id not in self.emails:
                outcome.not_updated[email_id] = {"type": "notFound"}
                continue
            try:
                self._update_email(email_id, patch)
            except Refused as refused:
                outcome.not_updated[email_id] = refused.response()
                continue
            outcome.updated[email_id] = None
        return _set_result(old_state, self.states["Email"], outcome)

    def _draft(self, props: JSON) -> bytes:
        """Write the message of an email Email/set creates with `props`."""
        header_props = {p for p in props if p.startswith("header:")}
        if "headers" in props:
            # Each header is set as a property of its own (RFC 8621, section 4.6)
            raise Refused(kind="invalidProperties", properties=["headers"])
        if unknown := sorted(
            {p for p in props if not HEADER_PROPERTY.fullmatch(p)} - EMAIL_CREATABLE
        ):
            raise Refused(kind="invalidProperties", properties=unknown)
        boxes = cast("dict[str, bool]", props.get("mailboxIds") or {})
        if not boxes or not set(boxes) <= set(self.objects["Mailbox"]):
            raise Refused(kind="invalidProperties", properties=["mailboxIds"])
        headers = [
            ("From", _write_addresses(props.get("from"))),
            ("To", _write_addresses(props.get("to"))),
            ("Subject", cast("str", props.get("subject") or "")),
            ("Message-ID", f"<{self._new_id('m')}@example.com>"),
        ]
        for prop in sorted(header_props):
            name, form = cast(
                "tuple[str, str]",
                cast("re.Match[str]", HEADER_PROPERTY.fullmatch(prop)).groups(),
            )
            value = cast("object", props[prop])
            headers.append(
                (
                    name,
                    cast("str", value) if form == "Text" else _write_addresses(value),
                )
            )
        values = cast("dict[str, JSON]", props.get("bodyValues") or {})
        parts = cast("list[JSON]", props.get("textBody") or [])
        body = "".join(
            cast("str", values[cast("str", part["partId"])]["value"]) for part in parts
        )
        return _write(headers, body)

    def _update_email(self, email_id: str, patch: JSON) -> None:
        """Apply `patch` to an email, which may change only these (4.6)."""
        self.emails[email_id] = _patch(self.emails[email_id], patch, EMAIL_PATCHABLE)
        self._changed("Email")

    # MDN (RFC 9007, section 2)

    def _send_mdns(self, call: Call) -> JSON:
        """Answer MDN/send (RFC 9007, section 2.1)."""
        if MAIL_URN not in call.using:
            # "using" MUST name mail too (section 2.1): Stalwart's answer
            raise MethodError(
                kind="unknownMethod",
                description=f"MDN/send requires the {MAIL_URN} capability",
            )
        _only(call.args, {"identityId", "send", "onSuccessUpdateEmail"})
        identity = self.objects["Identity"].get(
            cast("str", call.args.get("identityId"))
        )
        if identity is None:
            raise MethodError(
                kind="invalidArguments", description="Identity not found."
            )
        send = cast("object", call.args.get("send"))
        if not isinstance(send, dict):
            raise MethodError(kind="invalidArguments", description="send")
        send = cast("dict[str, JSON]", send)
        updates = _email_updates(call.args.get("onSuccessUpdateEmail"), send)
        old_state = self.states["Email"]
        sent: JSON = {}
        not_sent: JSON = {}
        updated: JSON = {}
        for creation_id, mdn in send.items():
            try:
                email_id, filled = self._send_mdn(mdn, identity)
            except Refused as refused:
                not_sent[creation_id] = refused.response()
                continue
            sent[creation_id] = filled
            self._update_email(email_id, updates[f"#{creation_id}"])
            updated[email_id] = None
        if updated:
            # The Email/set it makes, answered after it (section 3.1)
            email_set = {
                "accountId": ACCOUNT,
                "oldState": str(old_state),
                "newState": str(self.states["Email"]),
                "updated": updated,
            }
            call.added.append(("Email/set", email_set))
        return _present({"sent": sent, "notSent": not_sent})

    def _send_mdn(self, mdn: object, identity: JSON) -> tuple[str, JSON]:
        """
        Send `mdn` as `identity`; return its email's id and what was filled in.

        Refused for what makes the server refuse the MDN (section 2.1).
        """
        props = _valid_mdn(mdn)
        email = self.emails.get(cast("str", props["forEmailId"]))
        if email is None:
            raise Refused(kind="notFound", description="Email not found.")
        raw = self.blobs[cast("str", email["blobId"])]
        original = _read_message(raw)
        asked = _addresses(original["Disposition-Notification-To"])
        if not asked:
            raise Refused(
                kind="notFound",
                description="Email has no Disposition-Notification-To header.",
            )
        if MDN_SENT in email["keywords"]:
            raise Refused(
                kind="mdnAlreadySent",
                description="The $mdnsent keyword is already set.",
            )
        address = cast("str", identity["email"])
        final_recipient = cast("str | None", props.get("finalRecipient"))
        # The identity's address, unless one it may use is given (section 5)
        if final_recipient is not None and not _is_address(final_recipient, address):
            raise Refused(
                kind="forbiddenFrom",
                description="The finalRecipient address is not allowed.",
            )
        disposition = cast("dict[str, str]", props["disposition"])
        if disposition["sendingMode"] == "mdn-sent-automatically" and not _may_answer(
            original, asked
        ):
            raise Refused(
                kind="forbidden",
                description=(
                    "Automatic MDNs require a single Disposition-Notification-To "
                    "address matching the Return-Path."
                ),
            )
        subject = cast("str", original["Subject"] or "")
        defaults = {
            "subject": DEFAULT_SUBJECTS[disposition["type"]].format(subject),
            "textBody": DEFAULT_TEXTS[disposition["type"]].format(subject),
            "finalRecipient": f"rfc822; {address}",
        }
        # What the client left out, filled in, and what only the server sets
        filled = {
            key: value for key, value in defaults.items() if props.get(key) is None
        }
        if original["Message-ID"] is not None:
            filled["originalMessageId"] = str(original["Message-ID"])
        whole = {**props, **filled}
        fields = [
            ("Reporting-UA", whole.get("reportingUA")),
            ("Original-Recipient", original["Original-Recipient"]),
            ("Final-Recipient", whole["finalRecipient"]),
            ("Original-Message-ID", whole.get("originalMessageId")),
            ("Disposition", _write_disposition(disposition)),
            *cast("dict[str, str]", whole.get("extensionFields") or {}).items(),
        ]
        to = cast("str", asked[0]["email"])
        self.outbox.append(
            Sent(
                to,
                report(
                    sender=address,
                    to=to,
                    subject=cast("str", whole["subject"]),
                    text=cast("str", whole["textBody"]),
                    fields=[(name, str(v)) for name, v in fields if v is not None],
                    original=raw if whole.get("includeOriginalMessage") else None,
                    automatic=disposition["sendingMode"] == "mdn-sent-automatically",
                ),
            )
        )
        return cast("str", email["id"]), filled

    def _parse_mdns(self, call: Call) -> JSON:
        """Answer MDN/parse (RFC 9007, section 2.2)."""
        _only(call.args, {"blobIds"})
        blob_ids = cast("object", call.args.get("blobIds"))
        if not isinstance(blob_ids, list) or not all(
            isinstance(blob_id, str) for blob_id in cast("list[object]", blob_ids)
        ):
            raise MethodError(kind="invalidArguments", description="blobIds")
        if "blobIds" in call.references and not self.parses_references:
            # Stalwart 1.3 answers as if no blob were asked for
            return {}
        if len(cast("list[str]", blob_ids)) > MAX_PARSE:
            # Stalwart's limit, with the RFC's words for the error (section 2.2)
            raise MethodError(
                kind="requestTooLarge",
                description=(
                    "The number of ids requested by the client exceeds the maximum "
                    "number the server is willing to process in a single method call."
                ),
            )
        parsed: JSON = {}
        not_parsable: list[str] = []
        not_found: list[str] = []
        for blob_id in cast("list[str]", blob_ids):
            raw = self.blobs.get(blob_id)
            if raw is None:
                not_found.append(blob_id)
            elif (mdn := _read_report(raw)) is None:
                not_parsable.append(blob_id)
            else:
                parsed[blob_id] = self._with_original(mdn)
        return _present(
            {"parsed": parsed, "notParsable": not_parsable, "notFound": not_found},
        )

    def _with_original(self, mdn: JSON) -> JSON:
        """`mdn` with the forEmailId of its original, if the account has it, once."""
        message_id = cast("str | None", mdn.get("originalMessageId"))
        if not self.finds_original or message_id is None:
            return mdn
        found = [
            email_id
            for email_id, email in self.emails.items()
            if email["messageId"] == [message_id.strip("<>")]
        ]
        # null if several emails have that Message-ID (section 2.2)
        return {"forEmailId": found[0], **mdn} if len(found) == 1 else mdn


@asynccontextmanager
async def serve(server: FakeMDNServer) -> AsyncGenerator[str]:
    """Run `server` on 127.0.0.1 and give the URL of its session resource."""
    async with TestServer(server.app(), host="127.0.0.1") as http:
        yield str(http.make_url("/.well-known/jmap"))


@asynccontextmanager
async def connected(
    server: FakeMDNServer,
    *capabilities: type[CapabilityType[JMAPSession, Any, Any]],
) -> AsyncGenerator[JMAPSession]:
    """
    Start a session on `server`, as an application would.

    With MDN, mail and submission, unless `capabilities` are given.
    """
    async with (
        serve(server) as endpoint,
        start_session(
            BasicLogin(EMAIL, PASSWORD),
            *(capabilities or (MDNCapability, MailCapability, SubmissionCapability)),
            jmap_session_endpoint=endpoint,
        ) as session,
    ):
        yield session


def run(
    server: FakeMDNServer,
    scenario: Callable[[JMAPSession], Coroutine[Any, Any, None]],
    *capabilities: type[CapabilityType[JMAPSession, Any, Any]],
) -> None:
    """Run `scenario` in a session on `server`, served for the while."""

    async def main() -> None:
        async with connected(server, *capabilities) as session:
            await scenario(session)

    asyncio.run(main())


# Messages (RFC 5322) and MDNs (RFC 8098)


def message(
    subject: str = "World domination",
    *,
    sender: str = SENDER,
    to: str = EMAIL,
    message_id: str = "<199509192301.23456@example.org>",
    receipt_to: str | None = SENDER,
    headers: Collection[tuple[str, str]] = (),
) -> bytes:
    """
    Write a message from `sender` to `to`, asking for an MDN to `receipt_to`.

    With a Disposition-Notification-To header unless `receipt_to` is None (RFC
    8098, section 2.1), and `headers` added.
    """
    fields = [
        ("From", sender),
        ("To", to),
        ("Subject", subject),
        ("Message-ID", message_id),
        *headers,
    ]
    if receipt_to is not None:
        fields.append(("Disposition-Notification-To", receipt_to))
    return _write(fields, "Shall we?\r\n")


def report(
    *,
    sender: str = SENDER,
    to: str = EMAIL,
    subject: str = "Read receipt for: World domination",
    text: str = "Displayed.",
    fields: Collection[tuple[str, str]],
    original: bytes | None = None,
    automatic: bool = False,
) -> bytes:
    """
    Write an MDN: a multipart/report of three parts (RFC 8098, section 3).

    The text for a person, the report of `fields`, and the `original` message if
    given. One sent automatically is Auto-Submitted, as an automatic reply
    (RFC 3834, section 5).
    """
    headers = [
        ("From", sender),
        ("To", to),
        ("Subject", subject),
        ("MIME-Version", "1.0"),
        (
            "Content-Type",
            'multipart/report; report-type=disposition-notification; boundary="mdn"',
        ),
    ]
    if automatic:
        headers.append(("Auto-Submitted", "auto-replied"))
    parts = [
        f"Content-Type: text/plain; charset=utf-8\r\n\r\n{text}",
        "Content-Type: message/disposition-notification\r\n\r\n"
        + "".join(f"{name}: {value}\r\n" for name, value in fields),
    ]
    if original is not None:
        parts.append("Content-Type: message/rfc822\r\n\r\n" + original.decode())
    body = "".join(f"--mdn\r\n{part}\r\n" for part in parts) + "--mdn--\r\n"
    return _write(headers, body)


def _write(headers: Collection[tuple[str, str]], body: str) -> bytes:
    """Write a message of `headers` and `body`, lines ended by CRLF."""
    head = "".join(f"{name}: {value}\r\n" for name, value in headers)
    return f"{head}\r\n{body}".encode()


type Parsed = EmailMessage[str, str]
"""A message as Python's email package reads it, each header a str."""


def _read_message(raw: bytes) -> Parsed:
    parsed = email.message_from_bytes(raw, policy=email.policy.default)
    return cast("Parsed", parsed)


def _addresses(value: object) -> list[JSON]:
    """Read a header's addresses as EmailAddress objects (RFC 8621, 4.1.2.3)."""
    if value is None:
        return []
    return [
        {"name": name or None, "email": address}
        for name, address in email.utils.getaddresses([str(value)])
    ]


def _write_addresses(value: object) -> str:
    """Write EmailAddress objects as a header's value."""
    addresses = cast("list[JSON]", value or [])
    return ", ".join(
        email.utils.formataddr(
            (cast("str | None", a.get("name")) or "", cast("str", a["email"]))
        )
        for a in addresses
    )


def _has_role(mailbox: JSON, role: object) -> bool:
    return cast("object", mailbox["role"]) == role


def _has_keyword(email: JSON, keyword: object) -> bool:
    return keyword in cast("dict[str, bool]", email["keywords"])


def _lacks_keyword(email: JSON, keyword: object) -> bool:
    return not _has_keyword(email, keyword)


def _may_answer(original: Parsed, asked: list[JSON]) -> bool:
    """
    Tell whether an MDN may be sent automatically (RFC 8098, section 2.1).

    It may if the message asks for it at one address, which is its Return-Path's,
    compared without case.
    """
    returns = _addresses(original["Return-Path"])
    to = {cast("str", address["email"]).lower() for address in asked}
    return (
        len(to) == 1
        and len(returns) == 1
        and to == {cast("str", returns[0]["email"]).lower()}
    )


def _is_address(recipient: str, address: str) -> bool:
    """Whether a Final-Recipient value, "rfc822; joe@example.com", is `address`."""
    kind, _, value = recipient.partition(";")
    return kind.strip().lower() == "rfc822" and value.strip().lower() == address.lower()


def _email_updates(value: object, send: Mapping[str, object]) -> dict[str, JSON]:
    """
    Read MDN/send's onSuccessUpdateEmail, which must set $mdnsent for each MDN.

    Its keys are "always a backward reference to the creation id", and the server
    "MUST reject an MDN/send that does not result in setting the keyword
    $mdnsent" (RFC 9007, section 2.1). invalidArguments otherwise, as Stalwart.
    """
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise MethodError(kind="invalidArguments", description="onSuccessUpdateEmail")
    updates = cast("dict[str, object]", value)
    for key, patch in updates.items():
        if (
            not key.startswith("#")
            or key[1:] not in send
            or not isinstance(patch, dict)
        ):
            raise MethodError(
                kind="invalidArguments",
                description=f"onSuccessUpdateEmail has {key}: not an MDN's creation id",
            )
        if (
            unknown := {path.split("/")[0] for path in cast("dict[str, object]", patch)}
            - EMAIL_PATCHABLE
        ):
            raise MethodError(kind="invalidArguments", description=str(sorted(unknown)))
    for creation_id in send:
        patch = cast("dict[str, object]", updates.get(f"#{creation_id}") or {})
        keywords = patch.get("keywords")
        sets = patch.get(f"keywords/{MDN_SENT}") is True or (
            isinstance(keywords, dict)
            and cast("dict[str, object]", keywords).get(MDN_SENT) is True
        )
        if not sets:
            raise MethodError(
                kind="invalidArguments",
                description=(
                    f"onSuccessUpdateEmail must set the {MDN_SENT} keyword for "
                    f"{creation_id}."
                ),
            )
    return cast("dict[str, JSON]", updates)


def _valid_mdn(mdn: object) -> JSON:
    """
    Check an MDN that MDN/send is given; invalidProperties for what is wrong.

    Each property has its type (section 2), the server-set ones can't be given,
    and forEmailId MUST NOT be null.
    """
    if not isinstance(mdn, dict):
        raise Refused(kind="invalidProperties")
    props = cast("JSON", mdn)
    if unknown := sorted(set(props) - MDN_SETTABLE - MDN_SERVER_SET):
        raise Refused(kind="invalidProperties", properties=unknown)
    if server_set := sorted(set(props) & MDN_SERVER_SET):
        raise Refused(
            kind="invalidProperties",
            properties=server_set,
            description="Property is server-set.",
        )
    if not isinstance(props.get("forEmailId"), str):
        raise Refused(
            kind="invalidProperties",
            properties=["forEmailId"],
            description="A valid forEmailId is required.",
        )
    if not _is_disposition(props.get("disposition")):
        raise Refused(
            kind="invalidProperties",
            properties=["disposition"],
            description="A valid disposition is required.",
        )
    for name in ("subject", "textBody", "reportingUA", "finalRecipient"):
        if not isinstance(props.get(name), str | None):
            raise Refused(kind="invalidProperties", properties=[name])
    if not isinstance(props.get("includeOriginalMessage", False), bool):
        raise Refused(kind="invalidProperties", properties=["includeOriginalMessage"])
    extension = cast("object", props.get("extensionFields"))
    if extension is not None and not (
        isinstance(extension, dict)
        and all(
            isinstance(v, str) for v in cast("dict[str, object]", extension).values()
        )
    ):
        raise Refused(kind="invalidProperties", properties=["extensionFields"])
    return props


def _is_disposition(value: object) -> bool:
    """Whether `value` is a Disposition, each value lowercase (section 2)."""
    match value:
        case {
            "actionMode": str(action),
            "sendingMode": str(sending),
            "type": str(kind),
        } if len(cast("dict[str, str]", value)) == 3:
            return (
                action in ACTION_MODES
                and sending in SENDING_MODES
                and kind in DISPOSITION_TYPES
            )
        case _:
            return False


def _write_disposition(disposition: Mapping[str, str]) -> str:
    """Write a Disposition field as RFC 8098 does, its sending mode capitalised."""
    sending = disposition["sendingMode"].replace("mdn-", "MDN-")
    return f"{disposition['actionMode']}/{sending}; {disposition['type']}"


def _read_report(raw: bytes) -> JSON | None:
    """
    Read the MDN of the message `raw`; None if it isn't one.

    An MDN is a multipart/report of a text, a message/disposition-notification
    and maybe the original (RFC 8098, section 3). The disposition is lowercased
    and its modifiers dropped (RFC 9007, section 2). Leaving out what isn't
    there, as Stalwart does.
    """
    parsed = _read_message(raw)
    if (
        parsed.get_content_type() != "multipart/report"
        or str(parsed.get_param("report-type")).lower() != "disposition-notification"
    ):
        return None
    parts = list(parsed.iter_parts())
    reports = [p for p in parts if p.get_content_type() == MDN_PART]
    if len(parts) < 2 or not reports:
        return None
    report_part = cast("Message", reports[0].get_payload(0))
    disposition = _read_disposition(str(report_part["Disposition"] or ""))
    if disposition is None:
        return None
    mdn: JSON = {
        "subject": parsed["Subject"],
        "textBody": cast("Parsed", parts[0]).get_content(),
        "includeOriginalMessage": len(parts) > 2 or None,
        "disposition": disposition,
        **{prop: report_part[name] for name, prop in FIELDS.items()},
        "error": [str(error) for error in report_part.get_all("Error") or []] or None,
        "extensionFields": {
            name: str(value)
            for name, value in report_part.items()
            if name not in {*FIELDS, "Disposition", "Error"}
        }
        or None,
    }
    return {
        key: value if isinstance(value, dict | list | bool) else str(value)
        for key, value in cast("dict[str, object]", mdn).items()
        if value is not None
    }


def _read_disposition(value: str) -> JSON | None:
    """
    Read a Disposition field, "manual-action/MDN-sent-manually; displayed".

    Lowercase, without the modifiers after the type (RFC 8098, section 3.2.6).
    """
    match = re.fullmatch(r"\s*([^/;\s]+)\s*/\s*([^;\s]+)\s*;\s*([^/\s]+)(/.*)?", value)
    if match is None:
        return None
    action, sending, kind = (part.lower() for part in match.groups()[:3])
    if (
        action not in ACTION_MODES
        or sending not in SENDING_MODES
        or kind not in DISPOSITION_TYPES
    ):
        return None
    return {"actionMode": action, "sendingMode": sending, "type": kind}


def _present(answer: JSON) -> JSON:
    """`answer` without its empty maps and lists, which Stalwart leaves out."""
    return {
        key: value for key, value in cast("dict[str, object]", answer).items() if value
    }


# What any JMAP server does (RFC 8620), for the methods above to answer with.


def _only(args: JSON, known: Collection[str]) -> None:
    """Refuse an argument the method doesn't have (RFC 8620, section 3.6.2)."""
    if unknown := set(args) - set(known) - {"accountId"}:
        raise MethodError(
            kind="invalidArguments",
            description=f"Unknown arguments: {sorted(unknown)}",
        )


def _copy(value: object) -> object:
    """Copy the dicts and lists of a JSON value, so a later change leaves it be."""
    if isinstance(value, dict):
        items = cast("dict[str, object]", value).items()
        return {key: _copy(inner) for key, inner in items}
    if isinstance(value, list):
        return [_copy(inner) for inner in cast("list[object]", value)]
    return value


def _resolve(args: JSON, responses: list[list[object]]) -> JSON:
    """Replace result references ("#ids": {"resultOf": ...}) with their values."""
    resolved: JSON = {}
    for key, value in args.items():  # pyright: ignore[reportAny]
        if not key.startswith("#"):
            resolved[key] = value
            continue
        reference = cast("dict[str, str]", value)
        result = next(
            (
                response
                for name, response, call_id in responses
                if call_id == reference["resultOf"] and name == reference["name"]
            ),
            None,
        )
        if result is None:
            raise MethodError(kind="invalidResultReference")
        resolved[key[1:]] = _pointer(result, reference["path"].split("/")[1:])
    return resolved


def _pointer(value: object, parts: list[str]) -> object:
    """Evaluate a JSON pointer, where * maps over a list (RFC 8620, 3.7)."""
    if not parts:
        return value
    head, *rest = parts
    head = head.replace("~1", "/").replace("~0", "~")
    if head == "*":
        items = [_pointer(item, rest) for item in cast("list[object]", value)]
        # A list from each item is flattened into one
        return [
            leaf
            for item in items
            for leaf in (
                cast("list[object]", item) if isinstance(item, list) else [item]
            )
        ]
    if isinstance(value, list):
        return _pointer(cast("list[object]", value)[int(head)], rest)
    return _pointer(cast("dict[str, object]", value)[head], rest)


# /get


def _get_result(
    found: dict[str, JSON],
    args: JSON,
    *,
    state: int,
    known: Collection[str],
    extra: Collection[str] = (),
) -> JSON:
    """
    Answer a /get of `found`, by `ids` (all without) and `properties`.

    `known` are the type's properties: asking for another is invalidArguments.
    `extra` are the arguments the specification adds to the method.
    """
    _only(args, GET_ARGS | set(extra))
    ids = cast("list[str] | None", args.get("ids"))
    properties = cast("list[str] | None", args.get("properties"))
    if properties is not None and (unknown := set(properties) - set(known)):
        raise MethodError(
            kind="invalidArguments",
            description=f"Unknown properties: {sorted(unknown)}",
        )
    picked = [found[i] for i in (found if ids is None else ids) if i in found]
    return {
        "state": str(state),
        "list": [
            obj
            if properties is None
            else {k: v for k, v in obj.items() if k in {*properties, "id"}}  # pyright: ignore[reportAny]
            for obj in picked
        ],
        "notFound": [i for i in ids or [] if i not in found],
    }


# /query


def _check_filter(query: JSON, conditions: Conditions) -> None:
    """Refuse a filter with a condition the type doesn't have (RFC 8620, 5.5)."""
    if "operator" in query:
        if query["operator"] not in {"AND", "OR", "NOT"}:
            raise MethodError(kind="invalidArguments", description="operator")
        for condition in cast("list[JSON]", query["conditions"]):
            _check_filter(condition, conditions)
    elif unknown := set(query) - set(conditions):
        raise MethodError(kind="unsupportedFilter", description=str(sorted(unknown)))


def _matches(obj: JSON, query: JSON, conditions: Conditions) -> bool:
    """Whether a filter, a FilterCondition or a FilterOperator, matches `obj`."""
    if "operator" not in query:
        # Every condition given must match
        return all(conditions[name](obj, value) for name, value in query.items())  # pyright: ignore[reportAny]
    results = [
        _matches(obj, condition, conditions)
        for condition in cast("list[JSON]", query["conditions"])
    ]
    match cast("str", query["operator"]):
        case "AND":
            return all(results)
        case "OR":
            return any(results)
        case _:
            return not any(results)


def _results(
    found: dict[str, JSON],
    args: JSON,
    conditions: Conditions,
    sorts: Sorts,
) -> list[str]:
    """
    Return the ids of `found` that a query's `filter` matches, in its `sort` order.

    unsupportedFilter for a condition not in `conditions` and unsupportedSort for
    a property not in `sorts`, before any object is looked at, so that a wrong
    name is refused on an empty server too. A condition's function refuses a
    value the specification doesn't allow, by raising MethodError.
    """
    query = cast("JSON | None", args.get("filter"))
    comparators = cast("list[JSON]", args.get("sort") or [])
    if query is not None:
        _check_filter(query, conditions)
    for comparator in comparators:
        if unknown := set(comparator) - COMPARATOR:
            raise MethodError(
                kind="invalidArguments",
                description=f"Unknown in a Comparator: {sorted(unknown)}",
            )
        if comparator["property"] not in sorts:
            raise MethodError(
                kind="unsupportedSort",
                description=cast("str", comparator["property"]),
            )
    # By id where the comparators don't decide, so that the order is the same
    # each time (RFC 8620, section 5.5)
    items = sorted(
        (
            obj
            for obj in found.values()
            if query is None or _matches(obj, query, conditions)
        ),
        key=lambda obj: cast("str", obj["id"]),
    )
    # By each comparator in turn, the first deciding
    for comparator in reversed(comparators):
        items.sort(
            key=sorts[cast("str", comparator["property"])],
            reverse=not comparator.get("isAscending", True),
        )
    return [cast("str", obj["id"]) for obj in items]


def _query_result(
    ids: list[str],
    args: JSON,
    *,
    state: int,
    can_calculate_changes: bool = True,
    extra: Collection[str] = (),
) -> JSON:
    """
    Answer a /query with the window of `ids` it asks for (RFC 8620, section 5.5).

    `ids` are all the results, in order: see `_results`. `extra` are the arguments
    the specification adds to the method.
    """
    _only(args, QUERY_ARGS | set(extra))
    position = cast("int", args.get("position", 0))
    limit = cast("int | None", args.get("limit"))
    if limit is not None and limit < 0:
        raise MethodError(kind="invalidArguments", description="limit")
    if (anchor := cast("str | None", args.get("anchor"))) is not None:
        if anchor not in ids:
            raise MethodError(kind="anchorNotFound")
        position = ids.index(anchor) + cast("int", args.get("anchorOffset", 0))
    elif position < 0:
        # From the end of the results
        position += len(ids)
    position = max(position, 0)
    answer: JSON = {
        "queryState": str(state),
        "canCalculateChanges": can_calculate_changes,
        "position": position,
        "ids": ids[position:] if limit is None else ids[position:][:limit],
    }
    if args.get("calculateTotal"):
        answer["total"] = len(ids)
    return answer


# /set


class Refused(Exception):  # noqa: N818
    """Why a /set refused to create, update or destroy one object (RFC 8620, 5.3)."""

    def __init__(
        self,
        kind: str,
        properties: list[str] | None = None,
        description: str | None = None,
    ) -> None:
        super().__init__(kind)
        self.kind: str = kind
        self.properties: list[str] | None = properties
        self.description: str | None = description

    def response(self) -> JSON:
        answer: JSON = {"type": self.kind}
        if self.properties is not None:
            answer["properties"] = self.properties
        if self.description is not None:
            answer["description"] = self.description
        return answer


@dataclass
class SetOutcome:
    """What a /set did, by object, to answer with."""

    created: JSON = field(default_factory=dict[str, Any])
    not_created: JSON = field(default_factory=dict[str, Any])
    updated: JSON = field(default_factory=dict[str, Any])
    not_updated: JSON = field(default_factory=dict[str, Any])


def _begin_set(args: JSON, state: int, extra: Collection[str] = ()) -> None:
    """
    Refuse a /set with an unknown argument, or not in the state it expects.

    `extra` are the arguments the specification adds to the method. With
    `ifInState`, nothing is done unless the type is in that state (RFC 8620, 5.3).
    """
    _only(args, SET_ARGS | set(extra))
    expected = cast("object", args.get("ifInState"))
    if expected is not None and expected != str(state):
        raise MethodError(kind="stateMismatch")


def _patch(obj: JSON, patch: JSON, settable: Collection[str]) -> JSON:
    """
    Return `obj` with `patch`, a PatchObject (RFC 8620, section 5.3), applied.

    Each key is a path, from a property `settable` names; null removes what a
    path inside a property names.
    """
    patched = cast("JSON", _copy(obj))
    for path, value in patch.items():  # pyright: ignore[reportAny]
        parts = [p.replace("~1", "/").replace("~0", "~") for p in path.split("/")]
        if parts[0] not in settable:
            raise Refused(kind="invalidProperties", properties=[parts[0]])
        target = patched
        for part in parts[:-1]:
            inner = target.get(part)
            if not isinstance(inner, dict):
                raise Refused(kind="invalidPatch", description=path)
            target = cast("JSON", inner)
        if value is None and len(parts) > 1:
            if parts[-1] in target:
                del target[parts[-1]]
        else:
            target[parts[-1]] = value
    return patched


def _set_result(old_state: int, new_state: int, outcome: SetOutcome) -> JSON:
    """Answer a /set; each map or list null when empty (RFC 8620, section 5.3)."""
    return {
        "oldState": str(old_state),
        "newState": str(new_state),
        "created": outcome.created or None,
        "updated": outcome.updated or None,
        "destroyed": None,
        "notCreated": outcome.not_created or None,
        "notUpdated": outcome.not_updated or None,
        "notDestroyed": None,
    }
