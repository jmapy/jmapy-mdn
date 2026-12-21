jmapy-mdn
=========

The JMAP MDN capability (RFC 9007) for `jmapy
<https://jmapy.github.io/jmapy/>`_, the asyncio JMAP client, and its mail
capability, `jmapy-mail <https://jmapy.github.io/jmapy-mail/>`_. It adds the
`.MDN` data type, a message disposition notification or read receipt, with its
two methods, ``MDN/send`` and ``MDN/parse``, typed like the rest of jmapy.

.. code-block:: python

   async with start_session(
       login,
       MailCapability,
       SubmissionCapability,
       MDNCapability
   ) as session:
       response = await session.execute(
           MDN.send(
               identity_id,
               {
                   "receipt": MDN(
                       for_email_id=email_id,
                       disposition=Disposition(
                           action_mode=ActionMode.MANUAL,
                           sending_mode=SendingMode.MANUALLY,
                           type=DispositionType.DISPLAYED
                       )
                   )
               }
           )
       )

That tells the sender of an email that it was displayed, and sets the email's
``$mdnsent`` keyword, so it is answered once.

Install
-------

.. code-block:: console

   $ pip install jmapy-mdn

This installs jmapy and jmapy-mail too, and ``uv add jmapy-mdn`` works the
same. Sending a receipt takes an identity, from jmapy-submission: ``pip install
jmapy-submission``. It needs Python 3.12 or later, and installs as
``jmapy.capability.mdn``.

.. toctree::
   :maxdepth: 2

   usage
   examples
   api

.. toctree::
   :caption: Other jmapy packages

   jmapy <https://jmapy.github.io/jmapy/>
   jmapy-mail <https://jmapy.github.io/jmapy-mail/>
   jmapy-submission <https://jmapy.github.io/jmapy-submission/>
   jmapy-vacationresponse <https://jmapy.github.io/jmapy-vacationresponse/>
   jmapy-quota <https://jmapy.github.io/jmapy-quota/>
   jmapy-contacts <https://jmapy.github.io/jmapy-contacts/>
   jmapy-sieve <https://jmapy.github.io/jmapy-sieve/>
   jmapy-stalwart <https://jmapy.github.io/jmapy-stalwart/>
