Using it with jmapy
===================

jmapy-mdn adds only the `.MDN` data type. The rest is jmapy's: logins,
sessions, method chains and result references. The emails an MDN is about are
jmapy-mail's, and the identity it is sent as is jmapy-submission's. If you are
new to jmapy, its `quickstart
<https://jmapy.github.io/jmapy/guide/quickstart.html>`_ explains those, and
`jmapy-mail's guide <https://jmapy.github.io/jmapy-mail/usage.html>`_ the
emails. This page covers what jmapy-mdn adds.

An MDN, a message disposition notification (RFC 8098), tells the sender of a
message what happened to it: that it was displayed, deleted, dispatched
elsewhere or processed without being read. A message asks for one with its
Disposition-Notification-To header, which names where to send it. Mail clients
call them read receipts.

Starting a session
------------------

Pass `.MDNCapability` to ``start_session``, along with jmapy-mail's
``MailCapability``: RFC 9007 requires a request that sends an MDN to name mail's
capability too, as sending one changes the email (section 2.1), and jmapy names
it by itself when the session has it. Sending one also takes an identity, which
jmapy-submission's ``Identity.get`` finds, so add its ``SubmissionCapability``.

.. code-block:: python

   import asyncio

   from jmapy.auth import BasicLogin
   from jmapy.capability.mail import MailCapability
   from jmapy.capability.submission import Identity, SubmissionCapability
   from jmapy.session import start_session

   from jmapy.capability.mdn import MDNCapability


   async def main() -> None:
       login = BasicLogin("me@example.com", "secret")
       async with start_session(
           login,
           MailCapability,
           SubmissionCapability,
           MDNCapability
       ) as session:
           if not session.supports(MDNCapability):
               print("The server can't send or parse MDNs")
               return
           response = await session.execute(
               Identity.get()
           )
           for identity in response.expect_first().list:
               print("Receipts can come from", identity.email)


   asyncio.run(main())

The capability has no settings: RFC 9007 makes its object in the session empty
(section 1.3). On a server without it, a request about an MDN raises jmapy's
``CapabilityNotSupportedError`` before it is sent, so check
``session.supports(MDNCapability)`` first.

The data types
--------------

RFC 9007 defines one data type, with two methods of its own and none of the
standard ones: MDNs aren't stored, so there is nothing to get or query.

.. list-table::
   :header-rows: 1

   * - Type
     - Methods
   * - `.MDN`
     - ``send``, ``parse``

A method returns a method chain, which ``.then`` adds calls to and
``session.execute`` sends, as for any jmapy type. The properties are class
attributes in snake_case, such as ``MDN.for_email_id`` and ``MDN.reporting_ua``.
An MDN's `.Disposition` says what happened, in three values, each an
enumeration:

.. list-table::
   :header-rows: 1

   * - Property
     - Values
   * - ``action_mode``
     - `.ActionMode`: ``MANUAL``, the user did it, or ``AUTOMATIC``, a rule or a
       server did.
   * - ``sending_mode``
     - `.SendingMode`: ``MANUALLY``, the user agreed to this receipt, or
       ``AUTOMATICALLY``, the client sends receipts without asking.
   * - ``type``
     - `.DispositionType`: ``DISPLAYED``, ``DELETED``, ``DISPATCHED`` or
       ``PROCESSED``.

RFC 8098 asks a client to send ``MANUAL`` and ``MANUALLY`` unless told
otherwise, as they protect the user's privacy (section 3.2.6.1).

Finding the emails that ask for a receipt
-----------------------------------------

An email asks for a receipt when its message has a Disposition-Notification-To
header, `.DISPOSITION_NOTIFICATION_TO`; one already answered has the keyword
`.MDN_SENT`, ``"$mdnsent"``. Fetch the header with jmapy-mail's
``Email.header``, and keep the emails that have it:

.. code-block:: python

   asks = Email.header(
       header=DISPOSITION_NOTIFICATION_TO,
       as_type=Addresses
   )
   response = await session.execute(
       Email.query(
           filter=Email.not_keyword(MDN_SENT)
       ).then(
           lambda found: Email.get(
               found.ids,
               properties=[Email.subject, asks]
           )
       )
   )
   _, emails = response.expect_all()
   asking = [
       email
       for email in emails.list
       if email.header(header=DISPOSITION_NOTIFICATION_TO, as_type=Addresses)
   ]

``Email.header_contains(DISPOSITION_NOTIFICATION_TO)`` would find them by a
filter instead (RFC 8621, section 4.4.1), but not every server searches that
header: see `On Stalwart`_.

Sending a read receipt
----------------------

``MDN.send(identity_id, send)`` sends an MDN for each email of ``send``, a
mapping of creation ids of your choosing to `.MDN` objects. Each needs the
email, `~.MDN.for_email_id`, and the disposition. The server sends the receipt
to the address the email's Disposition-Notification-To names, from the identity
``identity_id``:

.. code-block:: python

   response = await session.execute(
       MDN.send(
           identity.id,
           {
               "receipt": MDN(
                   for_email_id=email.id,
                   disposition=Disposition(
                       action_mode=ActionMode.MANUAL,
                       sending_mode=SendingMode.MANUALLY,
                       type=DispositionType.DISPLAYED
                   )
               )
           }
       )
   )
   answer = response.expect_first()
   print(answer.sent["receipt"].subject)

RFC 9007 requires each email answered to get the `.MDN_SENT` keyword in the
same call, and the server refuses a call that doesn't set it (section 2.1).
``MDN.send`` does that by itself, with ``on_success_update_email``: left out,
it sets the keyword on the email of each MDN. Give it to change more, keyed by
``"#"`` and each creation id, and set the keyword too:

.. code-block:: python

   chain = MDN.send(
       identity.id,
       {"receipt": receipt},
       on_success_update_email={
           "#receipt": {
               Email.keywords[MDN_SENT]: True,
               Email.keywords[Keywords.SEEN]: True
           }
       }
   )

The server answers for that change too, with an ``Email/set`` under the same
call, which ``response.implicit(SetResponse[Email])`` reads.

What isn't given, the server fills in: a subject and a text of its own, and the
final recipient, ``"rfc822; "`` and the identity's address. It adds the
original message's Message-ID, as `~.MDN.original_message_id`. Each MDN in the
answer's `~.MDNSendResponse.sent` holds only those, so read the subject it got
there. To word the receipt yourself, give `~.MDN.subject` and
`~.MDN.text_body`; `~.MDN.reporting_ua` names your client in the report, and
`~.MDN.include_original_message` sends the email back with it.

An MDN sent ``AUTOMATICALLY`` may go only to the message's Return-Path, the
address it came from, and only if the message names one address to send it to
(RFC 8098, section 2.1). Stalwart refuses any other with ``forbidden``.

Asking for a receipt when you send
----------------------------------

An email asks for a receipt by its Disposition-Notification-To header, which
you set when you create it (RFC 9007, section 3.2). RFC 8621 sets a header on a
new email as a property of its own, such as
``header:Disposition-Notification-To:asAddresses`` (section 4.6), and
jmapy-mail's ``Email`` has no argument for one, so set it through the property
``Email.header`` gives:

.. code-block:: python

   draft = Email(
       mailbox_ids={drafts_id: True},
       from_=[EmailAddress(name=identity.name, email=identity.email)],
       to=[EmailAddress(name="Bob", email="bob@example.com")],
       subject="Lunch on Friday?"
   )
   receipt_to = Email.header(
       header=DISPOSITION_NOTIFICATION_TO,
       as_type=Addresses
   )
   receipt_to.__set__(
       draft,
       [EmailAddress(name=None, email=identity.email)]
   )

Then create it and send it with jmapy-submission, as `its guide
<https://jmapy.github.io/jmapy-submission/usage.html>`_ shows.

Reading the receipts you get
----------------------------

A receipt arrives as an email, whose message is a multipart/report.
``MDN.parse(blob_ids)`` reads them: give the ``blob_id`` of each email that may
be one. Those that aren't come back in `~.MDNParseResponse.not_parsable`, and
blobs the account doesn't have in `~.MDNParseResponse.not_found`:

.. code-block:: python

   response = await session.execute(
       MDN.parse(blob_ids)
   )
   answer = response.expect_first()
   for blob_id, mdn in (answer.parsed or {}).items():
       print(mdn.original_message_id, mdn.disposition.type)

The parsed MDN says which message it answers by
`~.MDN.original_message_id`, the Message-ID of the one you sent, and
`~.MDN.for_email_id` is that email's id when the server can tell, or None. The
disposition is lowercase, whatever case the message had, and without its
modifiers (section 2). ``include_original_message`` is True when the receipt
carries your message back. A server may leave it out when false, and reading
one it left out raises ``TypeError``, so read it with
``mdn.value_of(MDN.include_original_message, default=False)``.

jmapy-submission's ``EmailSubmission.mdn_blob_ids`` lists the receipts that
came back for a message you sent, where the server tracks them (RFC 8621,
section 7). A server may refuse too many blob ids in one call, with
``requestTooLarge``: send them a few at a time.

When the server refuses
-----------------------

When the server refuses to send one MDN, `~.MDNSendResponse.not_sent` gives the
reason, by creation id, as a SetError. RFC 9007 adds ``mdnAlreadySent``, and
says what RFC 8620's and RFC 8621's mean here (section 2.1):

.. list-table::
   :header-rows: 1

   * - Type
     - When
   * - ``mdnAlreadySent``
     - The email has the ``$mdnsent`` keyword: it was answered. Don't try
       again.
   * - ``notFound``
     - The email isn't there, or doesn't ask for a receipt.
   * - ``forbiddenFrom``
     - The identity may not use the `~.MDN.final_recipient` given (section 5).
   * - ``forbidden``
     - Sending it would break a rule of the server's, such as RFC 8098's on
       receipts sent automatically.
   * - ``invalidProperties``
     - The MDN isn't valid, such as one without an email; its ``properties``
       say which.
   * - ``overQuota``, ``tooLarge``, ``rateLimit``
     - Too many receipts, too large a one, or too many too fast.

Some refuse the whole call, as a method error, which ``response.expect_first()``
raises as ``JMAPYMethodError``:

- ``invalidArguments`` from ``MDN.send``, when the identity isn't the account's,
  or ``on_success_update_email`` doesn't set ``$mdnsent`` on each email.
- ``requestTooLarge`` from ``MDN.parse``, for more blob ids than the server
  takes at once.
- for an account the server doesn't know, ``invalidArguments`` by RFC 9007, or
  ``accountNotFound``, as RFC 8620 has it for every method.

Keeping up with changes
-----------------------

MDNs aren't stored, so they have no state to follow. What changes is mail's: a
receipt sent sets ``$mdnsent`` on an email, and a receipt received is a new
email. ``session.state_changes(Email)`` tells you of both, as jmapy's guide to
`push <https://jmapy.github.io/jmapy/guide/push.html>`_ explains.

On Stalwart
-----------

Stalwart 1.3 has the capability, and these differences a user will see:

- ``MDN.parse`` takes ten blob ids at most, and refuses more with
  ``requestTooLarge``. The session doesn't say so.
- ``MDN.parse`` never gives `~.MDN.for_email_id`, even when the account has the
  message the receipt answers: match `~.MDN.original_message_id`, without its
  angle brackets, with the ``message_id`` of your sent emails instead.
- ``MDN.parse`` with its blob ids by a result reference, such as
  ``got.list.all.blob_id``, answers as if none were asked for. Fetch the blob
  ids first, then parse them in a second request.
- It leaves out of a parsed MDN each property it has no value for, and
  ``include_original_message`` when false.
- Its ``header`` filter of ``Email.query`` doesn't search
  Disposition-Notification-To or Content-Type, so it finds neither the emails
  that ask for a receipt nor the receipts: fetch the header, as above.
- ``EmailSubmission.mdn_blob_ids`` stays empty when a receipt comes back.
- An account it doesn't know is ``accountNotFound``, not ``invalidArguments``.
- An MDN with a property RFC 9007 doesn't define, such as the ``"extension"``
  of the example in its section 3.1, is sent without it, not refused.

Stalwart 0.16 doesn't have the capability.
