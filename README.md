The JMAP MDN capability (RFC 9007) for
[jmapy](https://github.com/jmapy/jmapy), the asyncio JMAP client, and its mail
capability, [jmapy-mail](https://github.com/jmapy/jmapy-mail). Pass
`MDNCapability` to `start_session`, with `MailCapability`, and a session's
requests can send and read message disposition notifications, the read receipts
of RFC 8098, with the `MDN` data type:

 - Both methods of RFC 9007: `MDN/send`, which sends receipts for the emails
   that ask for one, and `MDN/parse`, which reads the receipts the account got.
 - The `$mdnsent` keyword set on each email answered, in the same call, as the
   RFC requires, with nothing to write for it.
 - The disposition as enumerations, `ActionMode`, `SendingMode` and
   `DispositionType`, and every property of an MDN, typed.

It installs under the `jmapy.capability` namespace, as
`jmapy.capability.mdn`.

## Quick Example

```py
import asyncio

from jmapy.auth import BasicLogin
from jmapy.capability.mail import Email, MailCapability
from jmapy.capability.mail.email import Addresses
from jmapy.capability.submission import Identity, SubmissionCapability
from jmapy.session import start_session

from jmapy.capability.mdn import (
    DISPOSITION_NOTIFICATION_TO,
    MDN,
    MDN_SENT,
    ActionMode,
    Disposition,
    DispositionType,
    MDNCapability,
    SendingMode
)

ASKS = Email.header(
    header=DISPOSITION_NOTIFICATION_TO,
    as_type=Addresses
)
DISPLAYED = Disposition(
    action_mode=ActionMode.MANUAL,
    sending_mode=SendingMode.MANUALLY,
    type=DispositionType.DISPLAYED
)


async def main() -> None:
    login = BasicLogin("me@example.com", "secret")
    async with start_session(
        login,
        MailCapability,
        SubmissionCapability,
        MDNCapability
    ) as session:
        response = await session.execute(
            Email.query(
                filter=Email.not_keyword(MDN_SENT),
                limit=50
            ).then(
                lambda found: Email.get(
                    found.ids,
                    properties=[Email.subject, ASKS]
                )
            ).then(
                Identity.get()
            )
        )
        _, emails, identities = response.expect_all()
        asking = [
            email
            for email in emails.list
            if email.header(
                header=DISPOSITION_NOTIFICATION_TO,
                as_type=Addresses
            )
        ]

        response = await session.execute(
            MDN.send(
                identities.list[0].id,
                {
                    email.id: MDN(
                        for_email_id=email.id,
                        disposition=DISPLAYED
                    )
                    for email in asking
                }
            )
        )
        answer = response.expect_first()
        for email in asking:
            if email.id in (answer.sent or {}):
                print("Receipt sent for", email.subject)


asyncio.run(main())
```

The first request finds the emails without the `$mdnsent` keyword, fetches the
Disposition-Notification-To header of each, which a message that asks for a
receipt has, and the identity to send receipts as. The second sends a receipt
for each email that asks, saying it was displayed, and the server sets
`$mdnsent` on each email whose receipt went, so it is never answered twice. A
receipt "sent manually" is one the user agreed to: a mail client asks before
sending one (RFC 8098, section 2.1). jmapy's
[documentation](https://jmapy.github.io/jmapy/) explains sessions, logins and
requests, and jmapy-mail's [documentation](https://jmapy.github.io/jmapy-mail/)
the emails.

## Installation

```sh
pip install jmapy-mdn
```

This installs jmapy and jmapy-mail too. To send receipts you need an identity,
which jmapy-submission's `Identity` gives: `pip install jmapy-submission`.
jmapy-mdn needs Python 3.12 or later. It is pure
Python, so the same wheel installs on every platform.

## Documentation

The documentation is at <https://jmapy.github.io/jmapy-mdn/>: how to use it with
jmapy, examples of common operations, and the API reference.

## License

jmapy-mdn is released under the
[MIT License](https://github.com/jmapy/jmapy-mdn/blob/main/LICENSE).
Copyright (c) 2026 Nathan Zilora.

## Contributing

Bug reports and pull requests are welcome: open an
[issue](https://github.com/jmapy/jmapy-mdn/issues) or a
[pull request](https://github.com/jmapy/jmapy-mdn/pulls) on GitHub. A pull
request needs CI to pass, which includes every test at 100% line and branch
coverage, so a change comes with tests for what it adds.

### Setting up

The easiest way is the Nix flake, which takes Python from nixpkgs at the
version in `.python-version` and builds every dependency from `uv.lock`. With
direnv, run `direnv allow` once; without it, use `nix develop`. The dev shell
provides Python, uv and nixfmt, runs `uv sync` if there is no `.venv` yet, and
points git at `.githooks`. Its pre-commit hook runs `nix fmt`, the ruff,
basedpyright and docs checks and the tests, and stages the fixes.

```sh
nix flake check   # sandboxed: every test with 100% coverage, ruff, basedpyright, the docs
nix fmt           # ruff's safe fixes and formatting, nixfmt
nix build         # Python with the library installed, in ./result
nix build .#dist  # the wheel and sdist, in ./result
nix flake update  # upgrade the flake inputs; `uv sync --upgrade` for Python packages
```

Nix only sees files tracked by git, so `git add` new files before running these.

Without Nix, uv is enough: `uv sync` installs the dependencies from `uv.lock`.

```sh
uv run pytest --cov     # the tests, in parallel, with the coverage report
uv run ruff check .     # lint, and `uv run ruff format .` to format
uv run basedpyright     # type-check
uv run --group docs sphinx-build -W docs docs/_build   # the docs
```

The tests never reach a real server. `tests/fakes.py` has an in-memory JMAP
server that keeps an account's emails as the messages they are, sends real
multipart/report MDNs and parses them back. It answers `MDN/send` and
`MDN/parse` by RFC 9007's rules, with what the scenarios need of mail and
submission, and where the RFC leaves a choice it answers as Stalwart 1.3 does.
The scenario tests in `tests/test_scenarios.py` run it on 127.0.0.1 and drive
it through a real jmapy session, so the requests go over HTTP and their answers
come back through this library's models. The other test files check the
arguments each method sends and the models that read the answers.
`uv run pytest -n0` runs them in one process, for a debugger.

### CI and releases

GitHub Actions runs `.github/workflows/ci.yml` for every pull request and every
push. It runs Build (`build.yml`), which makes the sdist and the wheel, then
Test (`test.yml`), which runs ruff, basedpyright and every test at 100%
coverage, builds the docs, and installs the wheel on its own under each
supported Python to run the suite against it. jmapy-mdn is pure Python, so the
one wheel is for every platform. A push to `main` also deploys the docs to
GitHub Pages.

To release, bump `version` in `pyproject.toml`, merge it to `main`, and push a
tag of the same version, such as `1.0.1`, on that commit. CI then builds and
tests it again, checks that the tag is the version and is on `main`, and
publishes the sdist and the wheel to PyPI through trusted publishing.
