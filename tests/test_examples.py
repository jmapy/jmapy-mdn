# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""
The code of the docs, run as it is written.

docs/examples.rst is a sequence: each example uses what those before it made.
Its code blocks are run in that order, in one namespace, in a session on the
fake server, so an example the library no longer fits fails here. Each whole
program of the docs and the README, one that calls asyncio.run, is run too,
logged in to the fake server instead of the one it names. The other blocks are
fragments, and are only compiled.
"""

import ast
import asyncio
import inspect
import re
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent
from types import CodeType
from typing import TYPE_CHECKING, cast

import jmapy.session
import pytest
from jmapy.auth import BasicLogin
from jmapy.session import JMAPSession, start_session

from tests.fakes import (
    EMAIL,
    MDN_SENT,
    PASSWORD,
    SENDER,
    FakeMDNServer,
    message,
    report,
    run,
    serve,
)

if TYPE_CHECKING:
    from jmapy.capability.mail import Email

ROOT = Path(__file__).parent.parent
HEADING = re.compile(r"^(.+)\n[=-]{3,}\n", re.MULTILINE)
RST_BLOCK = re.compile(
    r"^\.\. code-block:: python\n\n((?:(?: {3}.*)?\n)+)", re.MULTILINE
)
MARKDOWN_BLOCK = re.compile(r"^```py\n(.*?)^```", re.MULTILINE | re.DOTALL)


def _blocks(text: str, block: re.Pattern[str] = RST_BLOCK) -> list[str]:
    return [dedent(found) for found in cast("list[str]", block.findall(text))]


def _sections(page: Path) -> dict[str, list[str]]:
    """Return the code blocks of `page`, by the heading each is under."""
    parts = HEADING.split(page.read_text())
    return {
        title: _blocks(body)
        for title, body in zip(parts[1::2], parts[2::2], strict=True)
    }


def _compiled(source: str, name: str) -> CodeType:
    code = cast(
        "object", compile(source, name, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    )
    assert isinstance(code, CodeType)
    return code


PAGES = sorted((ROOT / "docs").glob("*.rst"))
EXAMPLES = _sections(ROOT / "docs" / "examples.rst")
FRAGMENTS = {
    f"{page.name}:{number}": source
    for page, pattern in [
        *((page, RST_BLOCK) for page in PAGES),
        (ROOT / "README.md", MARKDOWN_BLOCK),
    ]
    for number, source in enumerate(_blocks(page.read_text(), pattern), 1)
}
PROGRAMS = {
    name: source for name, source in FRAGMENTS.items() if "asyncio.run(" in source
}


class Examples:
    """Runs the examples, one after the other, as one script in a session."""

    def __init__(self, session: JMAPSession) -> None:
        self.names: dict[str, object] = {"session": session}
        self.ran: set[str] = set()

    async def run(self, title: str, *between: Callable[[], object]) -> None:
        """
        Run the blocks of the section `title`, in order.

        After each block but the last, the next of `between` is called: what
        happens on the server before the reader goes on, for the test to stage.
        """
        meanwhile = iter(between)
        for place, source in enumerate(EXAMPLES[title]):
            if place:
                _ = next(meanwhile, lambda: None)()
            code = _compiled(source, f"<{title}>")
            # The value of a block that awaits is a coroutine
            result = cast("object", eval(code, self.names))  # noqa: S307
            if inspect.isawaitable(result):
                await result
        self.ran.add(title)


def test_examples(
    server: FakeMDNServer,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = server.deliver(message())
    second = server.deliver(message("Quarterly figures"))
    _ = server.deliver(message("No receipt asked", receipt_to=None))

    async def scenario(session: JMAPSession) -> None:
        examples = Examples(session)

        # The imports
        await examples.run("Examples")

        await examples.run("Find the identity and the drafts")
        assert examples.names["drafts_id"] == server.mailbox_id("drafts")

        await examples.run("Find the emails that ask for a receipt")
        asking = cast("list[Email]", examples.names["asking"])
        assert {email.id for email in asking} == {first, second}
        # In the order the server gives them
        read, unread = (email.id for email in asking)

        await examples.run("Send a read receipt")
        subject = cast("str", server.emails[read]["subject"])
        assert capsys.readouterr().out == f"Read: {subject}\n"
        assert server.emails[read]["keywords"] == {MDN_SENT: True}
        assert server.outbox[0].to == SENDER

        await examples.run("See why a receipt wasn't sent")
        out = capsys.readouterr().out
        assert out.startswith("mdnAlreadySent ")

        await examples.run("Word a receipt yourself")
        assert server.emails[unread]["keywords"] == {MDN_SENT: True, "$seen": True}
        subject = cast("str", server.emails[unread]["subject"])
        assert server.outbox[1].message["Subject"] == f"Deleted unread: {subject}"

        await examples.run("Ask for a receipt when you send")
        draft = cast("str", examples.names["draft_id"])
        assert server.emails[draft]["subject"] == "Lunch on Friday?"
        asked = server.blob_of(draft)
        assert f"Disposition-Notification-To: {EMAIL}" in server.blobs[asked].decode()

        # Bob's receipt for the draft, once sent, comes back
        _ = server.deliver(
            report(
                sender="bob@example.com",
                subject="Read: Lunch on Friday?",
                fields=[
                    ("Final-Recipient", "rfc822; bob@example.com"),
                    ("Original-Message-ID", "<lunch@example.com>"),
                    ("Disposition", "manual-action/MDN-sent-manually; displayed"),
                ],
            )
        )
        await examples.run("Read the receipts you got")
        assert capsys.readouterr().out == "<lunch@example.com> displayed\n"

        # None is left out
        assert examples.ran == set(EXAMPLES)

    run(server, scenario)


def test_programs(
    server: FakeMDNServer,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asking = server.deliver(message())

    async def main() -> None:
        async with serve(server) as endpoint:

            def on_the_fake(_login: object, *capabilities: object, **options: object):  # noqa: ANN202  # pyright: ignore[reportUnknownParameterType]
                """Start the session a program asks for, on the fake server."""
                options["jmap_session_endpoint"] = endpoint
                return start_session(  # pyright: ignore[reportUnknownVariableType]
                    BasicLogin(EMAIL, PASSWORD),
                    *capabilities,  # pyright: ignore[reportArgumentType]
                    **options,  # pyright: ignore[reportArgumentType]
                )

            # A program imports start_session when it runs, and so gets this one
            monkeypatch.setattr(jmapy.session, "start_session", on_the_fake)
            for name, source in PROGRAMS.items():
                code = _compiled(source, name)
                # It calls asyncio.run itself, so it has a thread of its own
                await asyncio.to_thread(exec, code, {"__name__": "__main__"})

    asyncio.run(main())

    # The README's sends a receipt, and usage.rst's prints the identities
    assert server.emails[asking]["keywords"] == {MDN_SENT: True}
    out = capsys.readouterr().out
    assert "Receipt sent for World domination\n" in out
    assert f"Receipts can come from {EMAIL}\n" in out


def test_every_block_compiles() -> None:
    for name, source in FRAGMENTS.items():
        assert _compiled(source, name)


def test_the_blocks_are_found() -> None:
    # Markup this file can't read fails here, instead of leaving code untested
    assert set(PROGRAMS) == {"README.md:1", "usage.rst:1"}
    assert len([name for name in FRAGMENTS if name.startswith("usage.rst")]) == 6
    assert len(EXAMPLES) == 8
