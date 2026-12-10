"""Mutation attribution interface (P6).

The host-call layer has to tell *someone* which document a dispatched mutation
went to and which document its reply reported, so evidence cadence can be kept
per document. That someone is policy and lives in ``tools.cadence``; the
host-call layer must not import it. The policy registers itself here at
composition and the host-call layer talks to this interface only.

With nothing registered every call is a no-op, which is what a runtime without
evidence cadence (a probe, a test of the transport) wants.
"""
from __future__ import annotations

from typing import Any, Optional, Protocol


class MutationAttribution(Protocol):
    def bind_dispatch(self, ticket: Any, target_token: Optional[str]) -> None: ...

    def attribute_reply(self, ticket: Any, request_token: Any, token: str, *,
                        correlated: bool, name: Optional[str] = None) -> None: ...

    def set_active_document(self, token: Any, name: Optional[str] = None) -> None: ...


_provider: Optional[MutationAttribution] = None


def install(provider: Optional[MutationAttribution]) -> None:
    """Register the attribution policy. Called once by the composing layer."""
    global _provider
    _provider = provider


def installed() -> Optional[MutationAttribution]:
    return _provider


def bind_dispatch(ticket: Any, target_token: Optional[str]) -> None:
    if _provider is not None:
        _provider.bind_dispatch(ticket, target_token)


def attribute_reply(ticket: Any, request_token: Any, token: str, *, correlated: bool,
                    name: Optional[str] = None) -> None:
    if _provider is not None:
        _provider.attribute_reply(ticket, request_token, token, correlated=correlated, name=name)


def note_active_document(token: Any, name: Optional[str] = None) -> None:
    """Observe focus without attributing another request's unresolved mutation."""
    if _provider is not None:
        _provider.set_active_document(token, name)
