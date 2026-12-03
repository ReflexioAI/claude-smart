"""``/tuner`` wire handling: paging, settling, refusals and the transport.

The routes' own behavior is held against the bundled app in
``test_cli_tuner_integration.py``; here the answers are built from the bundled
SDK's response models, so the shapes these tests feed the command stay the
server's.
"""

from __future__ import annotations

import argparse
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from claude_smart import cli, tuner

# Captured before the autouse fixture swaps in an unreachable transport.
_REAL_REQUEST = tuner._request

schema = pytest.importorskip("reflexio.models.api_schema.offline_tuner_schema")


def _correction(proposal_id: str, user_id: str = "project-a") -> dict[str, Any]:
    return schema.PendingProfileCorrection(
        proposal_id=proposal_id,
        user_id=user_id,
        profile_id=f"profile-{proposal_id}",
        current_content="Prefers tabs.",
        proposed_content="Prefers spaces\nin Python.",
        evidence=[
            schema.ProfileCorrectionCitation(
                interaction_id=7, request_id="r-1", quote="use spaces, please"
            )
        ],
        reserved_at=0,
    ).model_dump()


class FakeBackend:
    """Answers tuner routes from canned pages and records every request."""

    def __init__(self, pages: list[list[dict[str, Any]]] | None = None) -> None:
        self.pages = pages or [[]]
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(
        self, method: str, path: str, body: Any = None, **_kwargs: Any
    ) -> tuner._Answer:
        self.calls.append((method, path, body))
        if path.startswith("api/offline_tuner/profiles?"):
            cursor = int(path.split("after=")[1].split("&")[0])
            following = cursor + 1 if cursor + 1 < len(self.pages) else None
            page = schema.PendingProfileCorrectionPage(
                items=self.pages[cursor], next_cursor=following
            )
            return tuner._Answer(200, page.model_dump())
        if path.endswith(("/confirm", "/reject")):
            status = "confirmed" if path.endswith("/confirm") else "rejected"
            answer = schema.ProfileCorrectionReviewResponse(
                status=status, proposal_id=path.split("/")[-2]
            )
            return tuner._Answer(200, answer.model_dump())
        raise AssertionError(f"unexpected request {method} {path}")


def _tuner(capsys: pytest.CaptureFixture[str], *words: str) -> tuple[int, str]:
    code = tuner.cmd_tuner(argparse.Namespace(words=list(words)))
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def test_slash_arguments_arrive_as_one_string_and_are_split(
    monkeypatch, capsys
) -> None:
    backend = FakeBackend([[_correction("p-1")]])
    monkeypatch.setattr(tuner, "_request", backend)

    code, out = _tuner(capsys, "confirm p-1")

    assert code == 0, out
    assert backend.calls[-1] == (
        "POST",
        "api/offline_tuner/profiles/p-1/confirm",
        {"user_id": "project-a"},
    )


@pytest.mark.parametrize("action", ["confirm", "reject"])
def test_settling_finds_the_owner_on_a_later_page(monkeypatch, capsys, action) -> None:
    backend = FakeBackend([[_correction("p-1")], [], [_correction("p-9", "project-b")]])
    monkeypatch.setattr(tuner, "_request", backend)

    code, out = _tuner(capsys, action, "p-9")

    assert code == 0, out
    assert backend.calls[-1] == (
        "POST",
        f"api/offline_tuner/profiles/p-9/{action}",
        {"user_id": "project-b"},
    )
    assert f"{action.capitalize()}ed p-9" in out


def test_settling_an_unknown_id_sends_nothing(monkeypatch, capsys) -> None:
    backend = FakeBackend([[_correction("p-1")]])
    monkeypatch.setattr(tuner, "_request", backend)

    code, out = _tuner(capsys, "reject", "p-2")

    assert code == 1
    assert "No pending correction has id p-2" in out
    assert all(method == "GET" for method, _path, _body in backend.calls)


def test_review_shows_each_correction_on_one_line_per_field(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(tuner, "_request", FakeBackend([[_correction("p-1")]]))

    code, out = _tuner(capsys, "review")

    assert code == 0, out
    assert "p-1 (project `project-a`)" in out
    assert "  current:  Prefers tabs." in out
    assert "  proposed: Prefers spaces in Python." in out
    assert '  evidence: "use spaces, please"' in out
    assert "marked provisional" in out


def test_review_pages_on_from_the_cursor_it_prints(monkeypatch, capsys) -> None:
    pages = [[_correction("p-1")], [], [_correction("p-2")]]
    monkeypatch.setattr(tuner, "_request", FakeBackend(pages))

    code, out = _tuner(capsys, "review")
    assert code == 0, out
    assert "p-1" in out and "p-2" not in out
    assert "`/claude-smart:tuner review 1` shows the next ones" in out

    # An empty page does not end the scan: the next correction is found.
    code, out = _tuner(capsys, "review", "1")
    assert code == 0, out
    assert "p-2" in out and "p-1" not in out
    assert "shows the next ones" not in out


def test_run_defaults_to_the_skills_tuner(monkeypatch, capsys) -> None:
    sent: list[Any] = []

    def backend(method: str, path: str, body: Any = None, **_kw: Any) -> tuner._Answer:
        sent.append((method, path, body))
        answer = schema.OfflineTunerRunResponse(status="accepted", tuner=body["tuner"])
        return tuner._Answer(202, answer.model_dump())

    monkeypatch.setattr(tuner, "_request", backend)

    assert _tuner(capsys, "run")[0] == 0
    code, out = _tuner(capsys, "run", "preferences")
    assert code == 0
    assert "appears in `/claude-smart:tuner review`" in out
    assert [body for _m, _p, body in sent] == [
        {"tuner": "playbook"},
        {"tuner": "profile"},
    ]


@pytest.mark.parametrize(
    "words",
    [
        ["bogus"],
        ["run", "everything"],
        ["confirm"],
        ["on", "now"],
        ["review", "-1"],
        ["review", "\u00b2"],
    ],
)
def test_bad_usage_sends_nothing(monkeypatch, capsys, words) -> None:
    backend = FakeBackend()
    monkeypatch.setattr(tuner, "_request", backend)

    code, out = _tuner(capsys, *words)

    assert code == 1
    assert "usage: /claude-smart:tuner" in out
    assert backend.calls == []


def test_a_server_refusal_is_shown_in_its_own_words(monkeypatch, capsys) -> None:
    refusal = schema.OfflineTunerRefusal(
        detail=schema.OfflineTunerRefusalDetail(
            code="codex_allowance_low", message="Less than 25% of Codex is left."
        )
    )
    monkeypatch.setattr(
        tuner, "_request", lambda *_a, **_k: tuner._Answer(409, refusal.model_dump())
    )

    code, out = _tuner(capsys, "run")

    assert code == 1
    assert "Refused (codex_allowance_low): Less than 25% of Codex is left." in out
    assert "tuner on" not in out


@pytest.mark.parametrize("body", [None, {}, {"enabled": "false"}, {"enabled": True}])
def test_switching_off_needs_the_backend_to_confirm_it(
    monkeypatch, capsys, body
) -> None:
    monkeypatch.setattr(tuner, "_request", lambda *_a, **_k: tuner._Answer(200, body))

    code, out = _tuner(capsys, "off")

    assert code == 1
    assert "Reflexio did not confirm the change" in out


def test_a_backend_without_the_routes_is_named(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        tuner, "_request", lambda *_a, **_k: tuner._Answer(404, {"detail": "Not Found"})
    )

    code, out = _tuner(capsys, "status")

    assert code == 1
    assert "not available on this Reflexio backend" in out


def test_an_unreachable_backend_is_reported(capsys) -> None:
    code, out = _tuner(capsys, "on")

    assert code == 1
    assert "Failed to reach reflexio" in out


def test_show_mentions_corrections_awaiting_review(monkeypatch, capsys) -> None:
    class EmptyAdapter:
        url = "http://localhost:8071/"
        read_errors = ()

        def fetch_all(self, **_kwargs):
            return [], [], []

    monkeypatch.setattr(cli.ids, "resolve_user_id", lambda: "project-a")
    monkeypatch.setattr(cli, "Adapter", EmptyAdapter)
    monkeypatch.setattr(tuner, "_request", FakeBackend([[_correction("p-1")]]))

    assert cli.cmd_show(argparse.Namespace(project=None)) == 0

    out = capsys.readouterr().out
    assert "1 preference correction(s) from the offline tuner" in out
    assert "/claude-smart:tuner review" in out


def test_show_is_unchanged_when_the_tuner_lookup_fails(monkeypatch, capsys) -> None:
    class EmptyAdapter:
        url = "http://localhost:8071/"
        read_errors = ()

        def fetch_all(self, **_kwargs):
            return [], [], []

    monkeypatch.setattr(cli.ids, "resolve_user_id", lambda: "project-a")
    monkeypatch.setattr(cli, "Adapter", EmptyAdapter)

    assert cli.cmd_show(argparse.Namespace(project=None)) == 0
    assert "correction" not in capsys.readouterr().out


def test_show_bounds_the_tuner_lookup(monkeypatch) -> None:
    waits: list[float] = []

    def slow(method: str, path: str, body: Any = None, *, timeout: float) -> Any:
        waits.append(timeout)
        raise tuner._Unreachable("timed out")

    monkeypatch.setattr(tuner, "_request", slow)

    assert tuner.pending_review_note() == ""
    assert len(waits) == 1
    assert 0 < waits[0] <= tuner._SHOW_TIMEOUT_SECONDS


# --- the transport -----------------------------------------------------------


@pytest.fixture
def server() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """A loopback HTTP server answering like the tuner routes."""
    seen: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            seen.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": json.loads(raw) if raw else None,
                }
            )
            if self.path.endswith("/moved"):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:9/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 409 if self.path.endswith("/run") else 200
            payload = json.dumps({"detail": {"code": "x", "message": "y"}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_PUT = do_POST = _answer

        def log_message(self, *_args: Any) -> None:
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}/", seen
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_transport_sends_json_and_the_api_key(monkeypatch, server) -> None:
    url, seen = server
    monkeypatch.setenv("REFLEXIO_URL", url)
    monkeypatch.setenv("REFLEXIO_API_KEY", "secret-key")

    ok = _REAL_REQUEST("PUT", "api/offline_tuner/config", {"enabled": True})
    refused = _REAL_REQUEST("POST", "api/offline_tuner/run", {"tuner": "playbook"})

    assert ok.status == 200
    assert refused == tuner._Answer(409, {"detail": {"code": "x", "message": "y"}})
    assert seen[0] == {
        "method": "PUT",
        "path": "/api/offline_tuner/config",
        "auth": "Bearer secret-key",
        "body": {"enabled": True},
    }


def test_transport_resolves_routes_from_the_origin(monkeypatch, server) -> None:
    url, seen = server
    monkeypatch.setenv("REFLEXIO_URL", url + "dashboard/")

    _REAL_REQUEST("GET", "api/offline_tuner/status")

    assert [request["path"] for request in seen] == ["/api/offline_tuner/status"]


def test_transport_does_not_follow_a_redirect(monkeypatch, server) -> None:
    url, seen = server
    monkeypatch.setenv("REFLEXIO_URL", url)
    monkeypatch.setenv("REFLEXIO_API_KEY", "secret-key")

    answer = _REAL_REQUEST("GET", "api/offline_tuner/moved")

    assert answer.status == 302
    assert [request["path"] for request in seen] == ["/api/offline_tuner/moved"]


@pytest.mark.parametrize(
    "url", ["https://www.reflexio.ai/", "http://10.0.0.5:8071/", "http://example.test/"]
)
def test_a_remote_backend_is_never_sent_a_tuner_request(
    monkeypatch, capsys, url
) -> None:
    monkeypatch.setenv("REFLEXIO_URL", url)
    monkeypatch.setattr(tuner, "_request", _REAL_REQUEST)

    def no_network(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a remote backend must not be contacted")

    monkeypatch.setattr(tuner, "_opener", no_network)

    code, out = _tuner(capsys, "on")

    assert code == 1
    assert "run only on claude-smart's local backend" in out
    assert tuner.pending_review_note() == ""


def test_transport_ignores_proxy_settings(monkeypatch, server) -> None:
    url, seen = server
    monkeypatch.setenv("REFLEXIO_URL", url)
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)

    assert _REAL_REQUEST("GET", "api/offline_tuner/status").status == 200
    assert [request["path"] for request in seen] == ["/api/offline_tuner/status"]


def test_a_body_cut_short_is_a_transport_failure(monkeypatch) -> None:
    monkeypatch.setenv("REFLEXIO_URL", "http://127.0.0.1:8071/")

    class CutShort:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def read(self) -> bytes:
            raise tuner.http.client.IncompleteRead(b"{")

    opener = tuner._opener()
    monkeypatch.setattr(opener, "open", lambda *_a, **_k: CutShort())
    monkeypatch.setattr(tuner, "_opener", lambda: opener)
    monkeypatch.setattr(tuner, "_request", _REAL_REQUEST)

    assert tuner.pending_review_note() == ""


def test_transport_raises_when_nothing_answers(monkeypatch) -> None:
    monkeypatch.setenv("REFLEXIO_URL", "http://127.0.0.1:9/")

    with pytest.raises(tuner._Unreachable):
        _REAL_REQUEST("GET", "api/offline_tuner/status")
