"""Model selection must reach real CLI subprocesses, not just installer output."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from dotenv import dotenv_values

from tests.test_install_guide import fake_guide

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.name == "nt", reason="Executable POSIX fake CLI fixture")
@pytest.mark.parametrize(
    "provider,model", [("opencode", "openai/gpt-6.1-sol"), ("opencode", "opaque-model")]
)
def test_extraction_bridge_passes_selected_model_to_agent(
    tmp_path: Path, provider: str, model: str
) -> None:
    executable = tmp_path / provider
    recorded = tmp_path / "args.json"
    node = shutil.which("node")
    assert node is not None, "Node is required for CLI integration tests"
    executable.write_text(f"""#!{node}
const fs = require('fs');
const args = process.argv.slice(2);
fs.writeFileSync({json.dumps(str(recorded))}, JSON.stringify(args));
const position = args.indexOf('--output-last-message');
if (position >= 0) fs.writeFileSync(args[position+1], 'reply');
else console.log(JSON.stringify({{type:'result',result:'reply'}}));
""")
    executable.chmod(0o755)
    env = dict(os.environ)
    env.pop("CLAUDE_SMART_LEARNING_MODEL", None)
    env["PATH"] = os.pathsep.join((str(tmp_path), env.get("PATH", "")))
    result = subprocess.run(
        [
            node,
            str(ROOT / f"plugin/scripts/{provider}-claude-compat.js"),
            "-p",
            "--output-format",
            "json",
            "--model",
            model,
        ],
        check=False,
        input="test prompt",
        env=env,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    args = json.loads(recorded.read_text())
    assert args[args.index("--model") + 1] == model
    assert "claude-provider-placeholder" not in args


def test_installer_preserves_model_on_update_and_adopts_new_provider_default(
    tmp_path: Path,
) -> None:
    installer, env = fake_guide(tmp_path)
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(
        'REFLEXIO_URL="http://localhost:8071/"\nCLAUDE_SMART_LEARNING_PROVIDER="codex"\nCLAUDE_SMART_LEARNING_MODEL="gpt-6.1-sol"\n'
    )
    node = shutil.which("node")
    assert node is not None, "Node is required for CLI integration tests"
    for args, expected in [
        (["--host", "claude-code"], "gpt-6.1-sol"),
        (["--host", "claude-code", "--provider", "claude-code"], "sonnet"),
        (
            [
                "--host",
                "claude-code",
                "--provider",
                "claude-code",
                "--model",
                "claude-sonnet-5",
            ],
            "claude-sonnet-5",
        ),
    ]:
        result = subprocess.run(
            [node, str(installer), "update", *args],
            check=False,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert (
            dotenv_values(state / ".env", interpolate=False)[
                "REFLEXIO_NATIVE_CLI_MODEL"
            ]
            == (
                "local-cli/codex/"
                if args == ["--host", "claude-code"]
                else "local-cli/claude-code/"
            )
            + expected
        )
        assert f"Learning model: {expected}" in result.stdout
