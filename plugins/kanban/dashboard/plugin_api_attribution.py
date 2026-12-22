"""Author attribution for writes made through the Kanban dashboard API."""

from __future__ import annotations

import getpass
from typing import Optional

from fastapi import Request


#: Login providers whose Session is a shared credential rather than a person
#: (``plugins/dashboard_auth/session_token``: ``HERMES_DASHBOARD_SESSION_TOKEN``).
_NON_PERSON_LOGIN_PROVIDERS = frozenset({"session-token"})


def _dashboard_author(request: Request, client_author: Optional[str] = None) -> str:
    """Author for a write made through the dashboard API.

    A verified login wins over any client-supplied name: the dashboard auth
    middleware puts the provider-verified ``Session`` on ``request.state.session``
    for every authenticated request, and its display name / user id come
    from the identity provider, not from the browser — so a shared self-hosted
    dashboard can attribute comments, uploads and new tasks to whoever actually
    signed in, and a client cannot spoof another user by sending a different
    ``author``. Loopback mode (``auth_required`` False) has no interactive
    identity: there the client-supplied name is kept as today, and a write that
    names nobody is the person signed in to the machine hosting the board, so a
    human's note never reads as an app label such as ``dashboard``. The deployment
    session token's ``Session`` names a shared credential, not a person, so a caller
    on it is treated like loopback.
    """
    session = getattr(request.state, "session", None)
    if session is not None and getattr(session, "provider", "") not in _NON_PERSON_LOGIN_PROVIDERS:
        # Comments are worker task context sent to model providers: never an email address.
        # Self-hosted OIDC falls back to the email for display_name, so strip any to its local part.
        for attr in ("display_name", "user_id"):
            value = str(getattr(session, attr, "") or "").strip().partition("@")[0].strip()
            if value:
                return value
    return (client_author or "").strip() or _host_user() or "dashboard"


def _host_user() -> str:
    """The OS account running this gateway, or ``""`` when it has no name (a bare container uid)."""
    try:
        return getpass.getuser().strip()
    except (KeyError, OSError):
        return ""
