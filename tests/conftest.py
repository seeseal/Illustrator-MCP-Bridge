"""Shared fixtures: a fake Illustrator host, so the suite runs without Illustrator.

``fake_ai`` yields an embedded SDK client whose runtime talks to a
:class:`FakeHostGateway`. Tests set ``responder`` to decide what the "host"
returns for each script; ``default_responder`` answers the document-intent
probe that every document-bound tool sends first, so a test only has to answer
the script it cares about.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Callable

import pytest

from illustrator_mcp.host.fake import FakeHostGateway, HostCall
from illustrator_mcp.runtime import RuntimeContext
from illustrator_mcp.sdk import Illustrator

#: What an open document looks like to the document-intent probe.
OPEN_DOC = {"documentCount": 1, "active": {"name": "test.ai", "token": "doc-test-1", "path": "",
                                           "saved": True}}


def is_intent_probe(call: HostCall) -> bool:
    # The probe's own expression is the last line; injected libraries come before it and
    # contain many other strings, so markers must not be matched against the whole script.
    return call.script.rstrip().endswith("active:mcpDocBind()})")


def default_responder(call: HostCall) -> Any:
    if is_intent_probe(call):
        return OPEN_DOC
    return None


class FakeAI:
    """An embedded client plus the fake gateway behind it."""

    def __init__(self) -> None:
        self.responder: Callable[[HostCall], Any] = default_responder
        self.gateway = FakeHostGateway(lambda call: self.responder(call))
        self.client = Illustrator(runtime=RuntimeContext(gateway=self.gateway))

    def call(self, name: str, params: dict | None = None):
        async def run():
            await self.client.open()
            return await self.client.call(name, params or {})
        return asyncio.run(run())

    def scripts(self) -> list[str]:
        return [c.script for c in self.gateway.calls]

    def answering(self, marker: str, value: Any) -> None:
        """Answer scripts containing ``marker`` with ``value``; defaults for the rest."""
        def responder(call: HostCall) -> Any:
            if not is_intent_probe(call) and marker in call.script:
                return value(call) if callable(value) else value
            return default_responder(call)
        self.responder = responder


@pytest.fixture
def fake_ai() -> FakeAI:
    return FakeAI()


def data_of(outcome) -> Any:
    data = outcome.result.data
    if isinstance(data, str):
        try:
            return json.loads(data)
        except ValueError:
            return data
    return data
