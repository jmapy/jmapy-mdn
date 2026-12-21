# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

import pytest

from tests.fakes import FakeMDNServer


@pytest.fixture
def server() -> FakeMDNServer:
    """Give each test a fresh fake server, with nothing in it yet."""
    return FakeMDNServer()
