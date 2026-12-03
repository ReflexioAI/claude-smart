"""``/tuner``: switch, run and review Reflexio's local offline tuners.

The local backend owns everything the tuners do: the one on/off switch, the
daily schedule, the spending gates and the model route (the learning provider
the user configured, on their own login or API key). This module only drives
its routes and renders the answers:

- ``PUT /api/offline_tuner/config``: the switch (default off).
- ``POST /api/offline_tuner/run``: start one tuner turn now (202, or 409 with
  the server's own refusal code and message).
- ``GET /api/offline_tuner/status``: the switch and the playbook tuner's state.
- ``GET /api/offline_tuner/profiles``: pending profile corrections, paged by
  cursor; ``POST .../{proposal_id}/confirm`` and ``/reject`` settle one.

The routes exist only on a local Reflexio app, so a managed or remote backend
answers 404 and the command says the tuners are not available there.
"""

from __future__ import annotations

import argparse
import http.client
import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urljoin, urlparse

from claude_smart.context_format import is_local_reflexio_host
from claude_smart.reflexio_adapter import Adapter, sanitize_server_message

_API = "api/offline_tuner"
# The server answers within its own request backstop (60 s by default; run
# admission gets half of it), so a client wait just past that is enough.
_TIMEOUT_SECONDS = 65
# ``show`` only adds a footer line, so it never waits long for one.
_SHOW_TIMEOUT_SECONDS = 3
_PAGE_LIMIT = 20
_RECENT_TICKS = 5
# Public tuner names -> the server's wire names. The first is run's default.
_TUNERS = {"skills": "playbook", "preferences": "profile"}
_COMMAND = "/claude-smart:tuner"
_USAGE = (
    f"usage: {_COMMAND} [status | on | off | run [skills|preferences] | "
    "review [cursor] | confirm <id> | reject <id>]\n"
)


@dataclass(frozen=True)
class _Answer:
    """One HTTP answer: its status code and decoded JSON body (or None)."""

    status: int
    body: Any


class _Unreachable(RuntimeError):
    """The backend could not be reached at all."""


class _NotLocal(RuntimeError):
    """The configured backend is not on this machine; nothing was sent."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Answer a redirect as itself, so the API key never follows one."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def _opener() -> urllib.request.OpenerDirector:
    """An opener for this machine's backend: no proxy and no redirects.

    An empty proxy table keeps proxy variables from routing the request (and
    its API key) through a proxy.
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _request(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float = _TIMEOUT_SECONDS,
) -> _Answer:
    """Send one request to the configured Reflexio backend on this machine.

    Args:
        method (str): HTTP method.
        path (str): Path relative to the backend root, without a leading slash.
        body (dict[str, Any] | None): JSON body, if any.
        timeout (float): Seconds to wait for the answer.

    Returns:
        _Answer: The status code and decoded body; HTTP errors (and redirects,
        which are never followed) are answers too.

    Raises:
        _NotLocal: The configured backend is remote, so nothing was sent.
        _Unreachable: The backend did not answer.
    """
    adapter = Adapter()
    if not is_local_reflexio_host(urlparse(adapter.url).hostname):
        raise _NotLocal(adapter.url)
    # Origin-relative, like the Reflexio client: a path in the URL is ignored.
    url = urljoin(adapter.url, "/" + path)
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if adapter.api_key:
        headers["Authorization"] = f"Bearer {adapter.api_key}"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310 -- configured backend URL.
    try:
        try:
            with _opener().open(request, timeout=timeout) as response:
                return _Answer(response.status, _decode(response.read()))
        except urllib.error.HTTPError as exc:
            return _Answer(exc.code, _decode(exc.read()))
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # Also a body cut short mid-read (``IncompleteRead``), on either path.
        raise _Unreachable(f"{adapter.url}: {exc}") from exc


def _decode(raw: bytes) -> Any:
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _refusal(answer: _Answer) -> tuple[str, str] | None:
    """The server's ``(code, message)`` for a refused request, if it gave one."""
    detail = answer.body.get("detail") if isinstance(answer.body, dict) else None
    if not isinstance(detail, dict) or not isinstance(detail.get("code"), str):
        return None
    message = sanitize_server_message(detail.get("message")) or detail["code"]
    return detail["code"], message


class _Failed(RuntimeError):
    """A request failed; the message is ready for the user."""


def _call(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float = _TIMEOUT_SECONDS,
) -> _Answer:
    """Send one request and turn every failure into a user-facing ``_Failed``."""
    try:
        answer = _request(method, path, body, timeout=timeout)
    except _NotLocal as exc:
        raise _Failed(
            f"The offline tuners run only on claude-smart's local backend, and "
            f"Reflexio is configured at {exc}. Nothing was sent."
        ) from exc
    except _Unreachable as exc:
        raise _Failed(
            f"Failed to reach reflexio ({exc}). Check ~/.claude-smart/backend.log "
            "or restart Claude Code."
        ) from exc
    if 200 <= answer.status < 300:
        return answer
    refusal = _refusal(answer)
    if refusal is not None:
        code, message = refusal
        hint = (
            f" Turn them on with `{_COMMAND} on`."
            if code == "offline_tuner_disabled"
            else ""
        )
        raise _Failed(f"Refused ({code}): {message}{hint}")
    if answer.status in {404, 405}:
        raise _Failed(
            "The offline tuners are not available on this Reflexio backend. "
            "They run only on claude-smart's local backend."
        )
    raise _Failed(f"Reflexio answered HTTP {answer.status}.")


def _cost_note() -> str:
    # The caps live in the bundled backend; quote them rather than restate them.
    from reflexio.server.services.local_offline_tuner import gates

    return (
        "The tuners make model calls with your configured learning provider, on "
        "your own login or API key (embedding requests, if your embeddings are "
        "a remote provider, are not counted in these caps): one call at a time, "
        "at most "
        f"{gates.SUBSCRIPTION_DAILY_CALLS} calls per tuner per day on a "
        f"subscription login (Claude Code, Codex, OpenCode) or "
        f"{gates.API_KEY_DAILY_CALLS} on an API key, and scheduled runs start "
        f"only after {gates.IDLE_SECONDS // 60} minutes without activity. A rate "
        f"limit pauses them for {gates.RATE_LIMIT_PAUSE_SECONDS // 3600} hours; "
        f"on Codex they also wait while less than "
        f"{gates.CODEX_MIN_REMAINING_PERCENT:g}% of your allowance is left.\n"
    )


def _switch(enabled: bool) -> str:
    answer = _call("PUT", f"{_API}/config", {"enabled": enabled})
    saved = answer.body.get("enabled") if isinstance(answer.body, dict) else None
    if saved is not enabled:
        raise _Failed(
            "Reflexio did not confirm the change; the tuners may still be "
            f"{'off' if enabled else 'on'}. Check with `{_COMMAND} status`."
        )
    if not enabled:
        return f"Offline tuners are off. Turn them back on with `{_COMMAND} on`.\n"
    return (
        "Offline tuners are on. They run once a day, one tuner at a time; "
        f"`{_COMMAND} run` starts one now.\n"
        + _cost_note()
        + f"Turn them off with `{_COMMAND} off`.\n"
    )


@dataclass(frozen=True)
class _Pending:
    """Pending corrections read so far, and the cursor to read on from."""

    items: list[dict[str, Any]]
    next_cursor: int | None


def _pending(
    after: int = 0, *, timeout: float = _TIMEOUT_SECONDS, budget: float | None = None
) -> _Pending:
    """Read pending corrections from ``after`` until a page holds some.

    A page scans a bounded number of proposals, so it can be empty while
    later pages are not; this keeps reading until it has corrections to show
    or the scan ends.

    Args:
        after (int): The cursor to start from; 0 starts the scan.
        timeout (float): Seconds to wait for each page (never past ``budget``).
        budget (float | None): Seconds for the whole read; past it, what was
            read so far is returned with the cursor to continue from.

    Returns:
        _Pending: The corrections found and the cursor after them (None when
        the scan is complete).
    """
    deadline = None if budget is None else time.monotonic() + budget
    cursor = after
    while True:
        wait = (
            timeout if deadline is None else min(timeout, deadline - time.monotonic())
        )
        answer = _call(
            "GET",
            f"{_API}/profiles?after={cursor}&limit={_PAGE_LIMIT}",
            timeout=max(wait, 0.1),
        )
        body = answer.body if isinstance(answer.body, dict) else {}
        items = [item for item in body.get("items") or [] if isinstance(item, dict)]
        following = body.get("next_cursor")
        if not (isinstance(following, int) and following > cursor):
            return _Pending(items, None)
        if items or (deadline is not None and time.monotonic() >= deadline):
            return _Pending(items, following)
        cursor = following


def _count(found: _Pending) -> str:
    return f"{len(found.items)}{'+' if found.next_cursor is not None else ''}"


def _status() -> str:
    body = _call("GET", f"{_API}/status").body
    body = body if isinstance(body, dict) else {}
    lines = [f"Offline tuners: {'on' if body.get('enabled') else 'off'}"]
    playbook = found if isinstance(found := body.get("playbook"), dict) else {}
    running = playbook.get("running")
    if isinstance(running, dict):
        lines.append(
            f"Skills tuner: running (job {running.get('job_id')}, "
            f"skill #{running.get('user_playbook_id')})"
        )
    else:
        lines.append("Skills tuner: idle")
    remaining = playbook.get("remaining_today")
    if remaining is not None:
        lines.append(f"Skills left in today's queue: {remaining}")
    for tick in (playbook.get("recent") or [])[:_RECENT_TICKS]:
        if isinstance(tick, dict):
            lines.append(
                f"- {tick.get('progress_day')} skill #{tick.get('user_playbook_id')}: "
                f"{tick.get('outcome')}"
            )
    pending = _pending()
    lines.append(f"Preference corrections awaiting review: {_count(pending)}")
    if pending.items:
        lines.append(f"Review them with `{_COMMAND} review`.")
    if not body.get("enabled"):
        lines.append(f"Turn the tuners on with `{_COMMAND} on`.")
    return "\n".join(lines) + "\n"


def _run(name: str) -> str:
    answer = _call("POST", f"{_API}/run", {"tuner": _TUNERS[name]})
    body = answer.body if isinstance(answer.body, dict) else {}
    if body.get("status") == "queue_empty":
        return f"The {name} tuner has nothing left to tune today.\n"
    if name == "preferences":
        return (
            "Started the preferences tuner. It runs in the background; any "
            f"correction it proposes appears in `{_COMMAND} review`.\n"
        )
    return (
        f"Started the {name} tuner. It runs in the background; check "
        f"`{_COMMAND} status` for the outcome.\n"
    )


def _one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


def _review(after: int) -> str:
    pending = _pending(after)
    if not pending.items:
        return "No preference corrections are awaiting review.\n"
    lines = [
        (
            "Preference corrections awaiting review. While the tuners are on, "
            "each one is served in place of the preference it corrects, marked "
            "provisional, until you decide."
        )
    ]
    for item in pending.items:
        lines.append(f"\n{item.get('proposal_id')} (project `{item.get('user_id')}`)")
        lines.append(f"  current:  {_one_line(item.get('current_content'))}")
        lines.append(f"  proposed: {_one_line(item.get('proposed_content'))}")
        for cited in item.get("evidence") or []:
            if isinstance(cited, dict):
                lines.append(f'  evidence: "{_one_line(cited.get("quote"))}"')
    if pending.next_cursor is not None:
        lines.append(
            "\nMore may be waiting: "
            f"`{_COMMAND} review {pending.next_cursor}` shows the next ones."
        )
    lines.append(
        f"\nConfirm one with `{_COMMAND} confirm <id>` or reject it with "
        f"`{_COMMAND} reject <id>`."
    )
    return "\n".join(lines) + "\n"


def _owner(proposal_id: str) -> Any:
    """The owner the listing names for a pending correction, or None."""
    cursor: int | None = 0
    while cursor is not None:
        pending = _pending(cursor)
        for item in pending.items:
            if item.get("proposal_id") == proposal_id:
                return item.get("user_id")
        cursor = pending.next_cursor
    return None


def _settle(action: str, proposal_id: str) -> str:
    owner = _owner(proposal_id)
    if not isinstance(owner, str) or not owner:
        raise _Failed(
            f"No pending correction has id {proposal_id}. "
            f"List them with `{_COMMAND} review`."
        )
    path = f"{_API}/profiles/{quote(proposal_id, safe='')}/{action}"
    _call("POST", path, {"user_id": owner})
    if action == "confirm":
        return f"Confirmed {proposal_id}: it now replaces the preference.\n"
    return (
        f"Rejected {proposal_id}: it is no longer served and won't be proposed again.\n"
    )


def pending_review_note() -> str:
    """A ``show`` footer line when tuner corrections await review.

    ``show`` reads stored preferences, which never include an unconfirmed
    correction, so this line is where it surfaces them. Any failure (a backend
    without the tuners, an unreachable one) yields no line.

    Returns:
        str: The line, or ``""``.
    """
    try:
        pending = _pending(timeout=_SHOW_TIMEOUT_SECONDS, budget=_SHOW_TIMEOUT_SECONDS)
    except _Failed:
        return ""
    if not pending.items:
        return ""
    return (
        f"\n{_count(pending)} preference correction(s) from the offline tuner "
        "await your review. While the tuners are on, searches serve them "
        f"marked provisional. Review them with `{_COMMAND} review`.\n"
    )


def cmd_tuner(args: argparse.Namespace) -> int:
    """Run one ``/tuner`` action against the local Reflexio backend.

    The slash command passes its arguments as one string, so the words are
    re-split here.

    Args:
        args (argparse.Namespace): ``args.words`` holds the action and its
            argument; no words means ``status``.

    Returns:
        int: 0 on success, 1 on a refusal, an unreachable backend or bad usage.
    """
    words = " ".join(args.words or []).split()
    action, *rest = words or ["status"]
    try:
        match action, rest:
            case "status", []:
                output = _status()
            case (("on" | "off"), []):
                output = _switch(action == "on")
            case "run", [] | ["skills" | "preferences"]:
                output = _run(rest[0] if rest else next(iter(_TUNERS)))
            case "review", []:
                output = _review(0)
            case "review", [cursor] if cursor.isascii() and cursor.isdigit():
                output = _review(int(cursor))
            case (("confirm" | "reject"), [proposal_id]):
                output = _settle(action, proposal_id)
            case _:
                sys.stderr.write(_USAGE)
                return 1
    except _Failed as exc:
        sys.stdout.write(f"{exc}\n")
        return 1
    sys.stdout.write(output)
    return 0
