Examples
========

Each example runs in a session started as in :doc:`usage`, with these imports:

.. code-block:: python

   from jmapy.capability.mail import Email, Mailbox
   from jmapy.capability.mail.email import (
       Addresses,
       EmailAddress,
       Keywords
   )
   from jmapy.capability.submission import Identity
   from jmapy.orm import SetResponse

   from jmapy.capability.mdn import (
       DISPOSITION_NOTIFICATION_TO,
       MDN,
       MDN_SENT,
       ActionMode,
       Disposition,
       DispositionType,
       SendingMode
   )

Find the identity and the drafts
--------------------------------

.. code-block:: python

   response = await session.execute(
       Identity.get().then(
           Mailbox.query(
               filter=Mailbox.with_role("drafts")
           )
       )
   )
   identities, drafts = response.expect_all()
   identity = identities.list[0]
   drafts_id = drafts.ids[0]

Receipts go from an identity, which says whose they are: the other examples send
them as ``identity``.

Find the emails that ask for a receipt
--------------------------------------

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

An email asks for a receipt by its Disposition-Notification-To header, and one
answered has the ``$mdnsent`` keyword, so these are the emails still waiting
for theirs. The header's value says where the receipt will go.

Send a read receipt
-------------------

.. code-block:: python

   email = asking[0]
   displayed = Disposition(
       action_mode=ActionMode.MANUAL,
       sending_mode=SendingMode.MANUALLY,
       type=DispositionType.DISPLAYED
   )
   response = await session.execute(
       MDN.send(
           identity.id,
           {
               "receipt": MDN(
                   for_email_id=email.id,
                   disposition=displayed
               )
           }
       )
   )
   receipt = response.expect_first().sent["receipt"]
   print(receipt.subject)
   answered = response.implicit(SetResponse[Email])

That tells the sender the email was displayed, after the user read it and
agreed to send a receipt. The server wrote the subject and the text, and its
answer has them; ``answered`` is its ``Email/set``, which set ``$mdnsent`` on
the email.

See why a receipt wasn't sent
-----------------------------

.. code-block:: python

   response = await session.execute(
       MDN.send(
           identity.id,
           {
               "again": MDN(
                   for_email_id=email.id,
                   disposition=displayed
               )
           }
       )
   )
   refused = response.expect_first().not_sent["again"]
   print(refused.type, refused.description)

An email gets one receipt: this one has ``$mdnsent`` now, so the server refuses
another with ``mdnAlreadySent``. The other refusals come back the same way, in
``not_sent``, by creation id.

Word a receipt yourself
-----------------------

.. code-block:: python

   unread = asking[1]
   response = await session.execute(
       MDN.send(
           identity.id,
           {
               "deleted": MDN(
                   for_email_id=unread.id,
                   disposition=Disposition(
                       action_mode=ActionMode.MANUAL,
                       sending_mode=SendingMode.MANUALLY,
                       type=DispositionType.DELETED
                   ),
                   subject=f"Deleted unread: {unread.subject}",
                   text_body="I deleted your message without reading it.",
                   reporting_ua="Example Mail 2.0"
               )
           },
           on_success_update_email={
               "#deleted": {
                   Email.keywords[MDN_SENT]: True,
                   Email.keywords[Keywords.SEEN]: True
               }
           }
       )
   )

A receipt can say the email was deleted, dispatched elsewhere or processed by a
rule, in words of your own. The same call marks the email seen. ``MDN.send``
sends an update it is given as it is, so that update sets ``$mdnsent`` too.

Ask for a receipt when you send
-------------------------------

.. code-block:: python

   draft = Email(
       mailbox_ids={drafts_id: True},
       keywords={Keywords.DRAFT: True, Keywords.SEEN: True},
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
   response = await session.execute(
       Email.set(
           create={"draft": draft}
       )
   )
   draft_id = response.expect_first().created["draft"].id

The draft asks Bob's mail client for a receipt, to come back to you. A header is
a property of its own when an email is created, which jmapy-mail's ``Email``
takes through ``Email.header``. Send it with jmapy-submission's
``EmailSubmission``.

Read the receipts you got
-------------------------

.. code-block:: python

   response = await session.execute(
       Email.query(
           filter=Email.not_keyword(Keywords.SEEN),
           limit=10
       ).then(
           lambda found: Email.get(
               found.ids,
               properties=[Email.blob_id]
           )
       )
   )
   _, new = response.expect_all()
   response = await session.execute(
       MDN.parse(
           [email.blob_id for email in new.list]
       )
   )
   for mdn in (response.expect_first().parsed or {}).values():
       print(mdn.original_message_id, mdn.disposition.type)

A receipt arrives as an email. Parsing the unread ones finds those that are
receipts, and says for each what happened to the message whose Message-ID it
gives; the others come back in ``not_parsable``. Two requests, not one with a
result reference, and ten emails at a time, because Stalwart takes no more:
see "On Stalwart" in :doc:`usage`.
