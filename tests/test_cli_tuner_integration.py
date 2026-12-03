"""``/tuner`` against the bundled Reflexio's real local tuner routes.

The app, its routes, the configurator's switch file and the spending gates are
the bundled SDK's own; only the transport is swapped for an in-process client.
No model is called: every case stops at a gate or an empty queue.

The routes are the ones a claude-smart install can run: each host CLI on its
subscription login (no API key anywhere) and an API-key provider. The daily cap
is where they differ: a subscription route allows fewer calls per tuner a day.
"""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("reflexio.server.services.local_offline_tuner.gates")

from fastapi.testclient import TestClient  # noqa: E402
from reflexio.models.config_schema import (  # noqa: E402
    APIKeyConfig,
    LLMConfig,
    OpenAIConfig,
)
from reflexio.server.api import create_app  # noqa: E402
from reflexio.server.api_endpoints.request_context import RequestContext  # noqa: E402
from reflexio.server.llm._native_model_ref import ENV_NATIVE_MODEL  # noqa: E402
from reflexio.server.routes.offline_tuner import get_local_tuner_context  # noqa: E402
from reflexio.server.services.configurator.configurator import (  # noqa: E402
    DefaultConfigurator,
)
from reflexio.server.services.local_offline_tuner import gates  # noqa: E402

from claude_smart import tuner  # noqa: E402

HOSTS = ("claude-code", "codex", "opencode")
#: Any non-``local-cli`` route is an API-key route; the name is only test data.
API_MODEL = "gpt-4o-2024-08-06"
PROVIDER_KEYS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY")


def _subscription_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str
) -> str:
    """Select a host CLI with no provider key: a subscription login."""
    for name in PROVIDER_KEYS:
        monkeypatch.delenv(name, raising=False)
    model = f"local-cli/{host}"
    monkeypatch.setenv(ENV_NATIVE_MODEL, model)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for binary in ("claude", "codex", "opencode"):
        stub = bin_dir / binary
        stub.write_text("#!/bin/sh\nexit 0\n")
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    return model


@pytest.fixture(params=[*HOSTS, "api-key"])
def route(request, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[str, Any]:
    """``(generation model, api key config)`` for one install route."""
    if request.param == "api-key":
        for name in PROVIDER_KEYS:
            monkeypatch.delenv(name, raising=False)
        return API_MODEL, APIKeyConfig(openai=OpenAIConfig(api_key="test-key"))
    return _subscription_login(monkeypatch, tmp_path, request.param), None


@pytest.fixture
def backend(
    route: tuple[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    """A local org on ``route`` behind the real app, reached by ``/tuner``."""
    model, api_keys = route
    org_id = f"cs-tuner-{uuid4().hex}"
    base_dir = str(tmp_path / "reflexio")
    configurator = DefaultConfigurator(org_id, base_dir=base_dir)
    config = configurator.get_config()
    config.llm_config = LLMConfig(generation_model_name=model)
    config.api_key_config = api_keys
    configurator.set_config(config)
    context = RequestContext(org_id=org_id, storage_base_dir=base_dir)
    app = create_app()
    app.dependency_overrides[get_local_tuner_context] = lambda: context
    client = TestClient(app)

    def through_app(
        method: str, path: str, body: dict[str, Any] | None = None, **_kwargs: Any
    ):
        response = client.request(method, "/" + path, json=body)
        return tuner._Answer(response.status_code, response.json())

    monkeypatch.setattr(tuner, "_request", through_app)
    yield context
    context.storage.conn.close()


def _tuner(capsys: pytest.CaptureFixture[str], *words: str) -> tuple[int, str]:
    code = tuner.cmd_tuner(argparse.Namespace(words=list(words)))
    return code, capsys.readouterr().out


def _switch_file(context: Any) -> Path:
    (found,) = Path(context.configurator.base_dir).rglob(
        f"offline_tuner_{context.org_id}.json"
    )
    return found


def test_switch_round_trip_on_every_route(backend, capsys) -> None:
    code, out = _tuner(capsys, "status")
    assert code == 0, out
    assert "Offline tuners: off" in out
    assert "Turn the tuners on with `/claude-smart:tuner on`." in out

    code, out = _tuner(capsys, "on")
    assert code == 0, out
    assert "Offline tuners are on." in out
    assert f"at most {gates.SUBSCRIPTION_DAILY_CALLS} calls per tuner" in out
    assert json.loads(_switch_file(backend).read_text()) == {"enabled": True}
    assert "Offline tuners: on" in _tuner(capsys, "status")[1]

    code, out = _tuner(capsys, "off")
    assert code == 0, out
    assert "Offline tuners are off." in out
    assert json.loads(_switch_file(backend).read_text()) == {"enabled": False}


def test_run_while_off_is_refused_with_the_way_to_switch_on(backend, capsys) -> None:
    code, out = _tuner(capsys, "run")
    assert code == 1
    assert "Refused (offline_tuner_disabled)" in out
    assert "/claude-smart:tuner on" in out


def test_review_with_nothing_pending(backend, capsys) -> None:
    code, out = _tuner(capsys, "review")
    assert code == 0, out
    assert "No preference corrections are awaiting review." in out
    code, out = _tuner(capsys, "confirm", str(uuid4()))
    assert code == 1
    assert "No pending correction has id" in out


def _spend_today(context: Any, tuner_name: str, calls: int) -> None:
    """Record ``calls`` charged to ``tuner_name`` today in the gates' ledger."""
    db_path = Path(context.storage.db_path).resolve()
    day = time.strftime("%Y-%m-%d", time.gmtime())
    ledger = {"day": day, "calls": {tuner_name: calls}, "paused_until": 0}
    Path(f"{db_path}.offline_tuner.calls.json").write_text(json.dumps(ledger))


def test_the_daily_cap_depends_on_the_login(backend, route, capsys) -> None:
    """A subscription login stops at its cap; an API key keeps going."""
    model, _keys = route
    assert _tuner(capsys, "on")[0] == 0
    _spend_today(backend, "playbook", gates.SUBSCRIPTION_DAILY_CALLS)

    code, out = _tuner(capsys, "run", "skills")

    if model.startswith("local-cli/"):
        assert code == 1, out
        assert "Refused (daily_cap_reached)" in out
    else:
        assert code == 0, out
        assert "The skills tuner has nothing left to tune today." in out
