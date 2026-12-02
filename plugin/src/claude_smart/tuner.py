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
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urljoin

from claude_smart.reflexio_adapter import Adapter, sanitize_server_message

_API = "api/offline_tuner"
# The server answers within its own request backstop (60 s by default; run
# admission gets half of it), so a client wait just past that is enough.
_TIMEOUT_SECONDS = 65
_PAGE_LIMIT = 20
_RECENT_TICKS = 5
# Public tuner names -> the server's wire names. The first is run's default.
_TUNERS = {"skills": "playbook", "preferences": "profile"}
_USAGE = (
    "usage: /tuner [status | on | off | run [skills|preferences] | review | "
    "confirm <id> | reject <id>]\n"
)


@dataclass(frozen=True)
class _Answer:
    """One HTTP answer: its status code and decoded JSON body (or None)."""

    status: int
    body: Any


class _Unreachable(RuntimeError):
    """The backend could not be reached at all."""


def _request(method: str, path: str, body: dict[str, Any] | None = None) -> _Answer:
    """Send one request to the configured Reflexio backend.

    Args:
        method (str): HTTP method.
        path (str): Path relative to the backend root, without a leading slash.
        body (dict[str, Any] | None): JSON body, if any.

    Returns:
        _Answer: The status code and decoded body; HTTP errors are answers too.

    Raises:
        _Unreachable: The backend did not answer.
    """
    adapter = Adapter()
    url = urljoin(adapter.url.rstrip("/") + "/", path)
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if adapter.api_key:
        headers["Authorization"] = f"Bearer {adapter.api_key}"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310 -- configured backend URL.
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310 -- configured backend URL.
            return _Answer(response.status, _decode(response.read()))
    except urllib.error.HTTPError as exc:
        return _Answer(exc.code, _decode(exc.read()))
    except (OSError, ValueError) as exc:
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


def _call(method: str, path: str, body: dict[str, Any] | None = None) -> _Answer:
    """Send one request and turn every failure into a user-facing ``_Failed``."""
    try:
        answer = _request(method, path, body)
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
            " Turn them on with `/tuner on`."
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
        "your own login or API key: one call at a time, at most "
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
    saved = isinstance(answer.body, dict) and answer.body.get("enabled") is True
    if not saved:
        return "Offline tuners are off. Turn them back on with `/tuner on`.\n"
    return (
        "Offline tuners are on. They run once a day, one tuner at a time; "
        "`/tuner run` starts one now.\n"
        + _cost_note()
        + "Turn them off with `/tuner off`.\n"
    )


def _pending(limit: int) -> tuple[list[dict[str, Any]], bool]:
    """Up to ``limit`` pending corrections, and whether more are waiting."""
    found: list[dict[str, Any]] = []
    for items, more in _pages():
        found.extend(items)
        if len(found) >= limit:
            return found[:limit], more or len(found) > limit
    return found, False


def _pages() -> Iterator[tuple[list[dict[str, Any]], bool]]:
    """Every page of pending corrections, with whether another page follows."""
    cursor = 0
    while True:
        answer = _call("GET", f"{_API}/profiles?after={cursor}&limit={_PAGE_LIMIT}")
        body = answer.body if isinstance(answer.body, dict) else {}
        items = [item for item in body.get("items") or [] if isinstance(item, dict)]
        following = body.get("next_cursor")
        if not (isinstance(following, int) and following > cursor):
            yield items, False
            return
        yield items, True
        cursor = following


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
    pending, more = _pending(_PAGE_LIMIT)
    count = f"{len(pending)}{'+' if more else ''}"
    lines.append(f"Preference corrections awaiting review: {count}")
    if pending:
        lines.append("Review them with `/tuner review`.")
    if not body.get("enabled"):
        lines.append("Turn the tuners on with `/tuner on`.")
    return "\n".join(lines) + "\n"


def _run(name: str) -> str:
    answer = _call("POST", f"{_API}/run", {"tuner": _TUNERS[name]})
    body = answer.body if isinstance(answer.body, dict) else {}
    if body.get("status") == "queue_empty":
        return f"The {name} tuner has nothing left to tune today.\n"
    return (
        f"Started the {name} tuner. It runs in the background; check "
        "`/tuner status` for the outcome.\n"
    )


def _one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


def _review() -> str:
    pending, more = _pending(_PAGE_LIMIT)
    if not pending:
        return "No preference corrections are awaiting review.\n"
    lines = [
        (
            "Preference corrections awaiting review. Until you decide, each one "
            "is served in place of the preference it corrects, marked provisional."
        )
    ]
    for item in pending:
        lines.append(f"\n{item.get('proposal_id')} (project `{item.get('user_id')}`)")
        lines.append(f"  current:  {_one_line(item.get('current_content'))}")
        lines.append(f"  proposed: {_one_line(item.get('proposed_content'))}")
        for cited in item.get("evidence") or []:
            if isinstance(cited, dict):
                lines.append(f'  evidence: "{_one_line(cited.get("quote"))}"')
    if more:
        lines.append("\nMore corrections are waiting; settle these to see the rest.")
    lines.append(
        "\nConfirm one with `/tuner confirm <id>` or reject it with "
        "`/tuner reject <id>`."
    )
    return "\n".join(lines) + "\n"


def _settle(action: str, proposal_id: str) -> str:
    owner = next(
        (
            item.get("user_id")
            for items, _more in _pages()
            for item in items
            if item.get("proposal_id") == proposal_id
        ),
        None,
    )
    if not isinstance(owner, str) or not owner:
        raise _Failed(
            f"No pending correction has id {proposal_id}. "
            "List them with `/tuner review`."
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
        pending, more = _pending(_PAGE_LIMIT)
    except _Failed:
        return ""
    if not pending:
        return ""
    return (
        f"\n{len(pending)}{'+' if more else ''} preference correction(s) from the "
        "offline tuner await your review. Until you decide, searches serve them "
        "marked provisional. Review them with `/tuner review`.\n"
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
                output = _review()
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
