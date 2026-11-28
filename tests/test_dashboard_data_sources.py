"""Execute the shipped dashboard routing and client code against isolated backends."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_env_bootstrap import owner_python as owner_python  # noqa: PLC0414 — shared pytest fixture

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def compiled_dashboard(tmp_path_factory, owner_python):
    runtime = tmp_path_factory.mktemp("dashboard-runtime")
    target = runtime / "dashboard"
    target.mkdir()
    (runtime / ".venv").symlink_to(owner_python.parent.parent, target_is_directory=True)
    node = shutil.which("node")
    compiler = ROOT / "node_modules/typescript/bin/tsc"
    assert node and compiler.is_file(), (
        "npm ci is required for dashboard contract tests"
    )
    result = subprocess.run(
        [
            node,
            str(compiler),
            "plugin/dashboard/lib/data-source.ts",
            "plugin/dashboard/lib/reflexio-client.ts",
            "--outDir",
            str(target),
            "--module",
            "commonjs",
            "--target",
            "ES2022",
            "--esModuleInterop",
            "--skipLibCheck",
            "--strict",
            "--typeRoots",
            str(ROOT / "node_modules/@types"),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    shutil.copy2(ROOT / "plugin/scripts/connection-settings.js", target)
    # The test emits the dashboard libraries into one directory.
    config = target / "config-file.js"
    config.write_text(
        config.read_text().replace(
            "../../scripts/connection-settings.js", "./connection-settings.js"
        )
    )
    # Transpile the actual Next route; framework response behavior is the only stub.
    route = ROOT / "plugin/dashboard/app/api/reflexio/[...path]/route.ts"
    result = subprocess.run(
        [
            node,
            "-e",
            "const fs=require('fs'),ts=require('typescript'); console.log(ts.transpileModule(fs.readFileSync(process.argv[1],'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText)",
            str(route),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    (target / "proxy.js").write_text(
        result.stdout.replace('"@/lib/data-source"', '"./data-source"').replace(
            '"next/server"', '"./next-server-stub"'
        )
    )
    (target / "next-server-stub.js").write_text("exports.NextResponse = Response;")
    return target


def run_module(compiled, home, script):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("REFLEXIO_", "CLAUDE_SMART_"))
    }
    env["HOME"] = str(home)
    node = shutil.which("node")
    assert node is not None
    result = subprocess.run(
        [node, "-e", script],
        cwd=compiled,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_dashboard_backends_are_read_from_one_settings_snapshot(
    compiled_dashboard, tmp_path
):
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const fs = require('node:fs/promises');
      const snapshots = [
        'REFLEXIO_URL=http://localhost:18071/\\nREFLEXIO_API_KEY=local\\nCLAUDE_SMART_ALTERNATE_URL=https://before.example/\\nCLAUDE_SMART_ALTERNATE_API_KEY=before\\n',
        'REFLEXIO_URL=https://after.example/\\nREFLEXIO_API_KEY=after\\nCLAUDE_SMART_ALTERNATE_URL=http://localhost:18072/\\nCLAUDE_SMART_ALTERNATE_API_KEY=alternate\\n',
      ];
      let reads = 0;
      fs.readFile = async () => snapshots[reads++];
      const source = require('./data-source');
      source.dataSources().then(connections => console.log(JSON.stringify({ reads, connections })));
      """,
    )
    assert result == {
        "reads": 1,
        "connections": {
            "defaultSource": "local",
            "local": {"url": "http://localhost:18071/", "apiKey": "local"},
            "managed": {"url": "https://before.example/", "apiKey": "before"},
        },
    }


def test_legacy_backend_connections_are_only_used_during_confirmation(
    compiled_dashboard, tmp_path
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    config = state / ".env"
    config.write_text(
        'REFLEXIO_URL="http://localhost:18071/"\nREFLEXIO_API_KEY="local"\n'
        'CLAUDE_SMART_LOCAL_URL="http://localhost:18071/"\n'
        'CLAUDE_SMART_LOCAL_API_KEY="local"\n'
        'CLAUDE_SMART_MANAGED_URL="https://saved.example/"\n'
        'CLAUDE_SMART_MANAGED_API_KEY="saved"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const config = require('./config-file');
      const source = require('./data-source');
      (async () => {
        const before = await source.dataSources();
        await config.writeConfig({CLAUDE_SMART_READ_ONLY: true});
        const after = await source.dataSources();
        console.log(JSON.stringify({ before, after }));
      })();
      """,
    )
    assert result["before"]["managed"] == {"url": "", "apiKey": ""}
    assert result["after"]["managed"] == {
        "url": "https://saved.example/",
        "apiKey": "saved",
    }
    assert result["before"]["local"] == result["after"]["local"]
    assert "CLAUDE_SMART_MANAGED_URL" not in config.read_text()
    assert "CLAUDE_SMART_LOCAL_URL" not in config.read_text()


def test_backend_migration_refuses_an_additional_same_role_origin(
    compiled_dashboard, tmp_path
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    config = state / ".env"
    config.write_text(
        'REFLEXIO_URL="https://current.example/"\nREFLEXIO_API_KEY="current"\n'
        'CLAUDE_SMART_MANAGED_URL="https://another.example/"\n'
        'CLAUDE_SMART_MANAGED_API_KEY="private-fixture"\n'
        'CLAUDE_SMART_LOCAL_URL="http://localhost:18123/"\n'
    )
    original = config.read_bytes()
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const config = require('./config-file');
      config.writeConfig({CLAUDE_SMART_READ_ONLY: true}).then(
        () => console.log(JSON.stringify({ updated: true })),
        error => console.log(JSON.stringify({ updated: false, message: error.message })),
      );
      """,
    )
    assert not result["updated"]
    assert "same backend" in result["message"]
    assert "private-fixture" not in result["message"]
    assert config.read_bytes() == original


def test_dashboard_swaps_the_active_pair_without_rebinding_credentials(
    compiled_dashboard, tmp_path
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(
        '# claude-smart: native learning confirmed v1\nREFLEXIO_NATIVE_CLI_MODEL=""\n'
        'REFLEXIO_URL="http://localhost:18071/"\nREFLEXIO_API_KEY="local"\n'
        'CLAUDE_SMART_ALTERNATE_URL="https://saved.example/"\n'
        'CLAUDE_SMART_ALTERNATE_API_KEY="saved"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const config = require('./config-file');
      const source = require('./data-source');
      (async () => {
        await config.writeConfig({REFLEXIO_URL: 'https://saved.example/'});
        const remote = await source.dataSources();
        await config.writeConfig({REFLEXIO_URL: 'http://localhost:18071/'});
        const local = await source.dataSources();
        console.log(JSON.stringify({remote, local}));
      })();
      """,
    )
    assert result["remote"]["defaultSource"] == "managed"
    assert result["local"]["defaultSource"] == "local"
    for view in (result["remote"], result["local"]):
        assert view["managed"] == {"url": "https://saved.example/", "apiKey": "saved"}
        assert view["local"] == {"url": "http://localhost:18071/", "apiKey": "local"}


def test_migration_normalizes_the_remembered_loopback_endpoint(
    compiled_dashboard, tmp_path
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(
        'REFLEXIO_URL="https://active.example/"\nREFLEXIO_API_KEY="managed"\n'
        'CLAUDE_SMART_LOCAL_URL="http://127.1:80/api/"\n'
        'CLAUDE_SMART_LOCAL_API_KEY="local"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const config = require('./config-file');
      const source = require('./data-source');
      (async () => {
        await config.writeConfig({CLAUDE_SMART_READ_ONLY: true});
        console.log(JSON.stringify(await source.dataSources()));
      })();
      """,
    )
    assert result["managed"] == {"url": "https://active.example/", "apiKey": "managed"}
    assert result["local"] == {"url": "http://127.0.0.1:80/api/", "apiKey": "local"}


@pytest.mark.parametrize("active", ["local", "managed"])
@pytest.mark.parametrize("quoted", [True, False])
def test_selected_backend_routes_all_methods_without_crossing_credentials(
    compiled_dashboard, tmp_path, active, quoted
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    active_url, active_key = (
        ("http://localhost:18071/", "local-secret")
        if active == "local"
        else ("https://managed.example/", "cloud-secret")
    )
    alternate_url, alternate_key = (
        ("https://managed.example/", "cloud-secret")
        if active == "local"
        else ("http://localhost:18071/", "local-secret")
    )
    config = state / ".env"
    config.write_text(
        f'REFLEXIO_URL="{active_url}"\nREFLEXIO_API_KEY="{active_key}"\n'
        f'CLAUDE_SMART_ALTERNATE_URL="{alternate_url}"\n'
        f'CLAUDE_SMART_ALTERNATE_API_KEY="{alternate_key}"\n'
    )
    if not quoted:
        config.write_text(config.read_text().replace('"', ""))
    original = config.read_bytes()
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const m = require('./data-source');
      const proxy = require('./proxy');
      (async () => {
        const calls = [];
        global.fetch = async (url, options) => { calls.push({url, method:options.method, authorization:options.headers.get("authorization")}); return Response.json({success:true}); };
        for (const source of ['local','managed']) {
          const connection = (await m.dataSources())[source];
          for (const endpoint of ['get_dashboard_stats','update_user_playbook']) {
            const request = new Request('http://dashboard/api/reflexio/api/'+endpoint, {method:'POST',body:'{}',headers:{'x-claude-smart-source':source,'x-claude-smart-connection':m.connectionIdentity(connection),authorization:'Bearer browser-secret'}});
            const response = await proxy.POST(request,{params:Promise.resolve({path:['api',endpoint]})});
            if (!response.ok) throw new Error(await response.text());
          }
        }
        console.log(JSON.stringify({defaultSource:(await m.dataSources()).defaultSource,calls}));
      })();
    """,
    )
    assert result["defaultSource"] == active
    assert [item["authorization"] for item in result["calls"]] == [
        "Bearer local-secret"
    ] * 2 + ["Bearer cloud-secret"] * 2
    assert [item["url"].split("/api/")[0] for item in result["calls"]] == [
        "http://localhost:18071"
    ] * 2 + ["https://managed.example"] * 2
    assert config.read_bytes() == original, (
        "Viewing a backend must not rewrite runtime settings"
    )


def test_default_local_target_never_receives_managed_credentials(
    compiled_dashboard, tmp_path
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(
        'REFLEXIO_URL="https://managed.example/"\nREFLEXIO_API_KEY="cloud-secret"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const m = require('./data-source');
      (async () => console.log(JSON.stringify(await m.selectedConnection(new Request('http://dashboard',{headers:{'x-claude-smart-source':'local'}})))))();
    """,
    )
    assert result["source"] == "local"
    assert result["apiKey"] == ""
    assert result["url"].startswith("http://localhost:")


@pytest.mark.parametrize("selection", ["unknown", "https://attacker.example"])
def test_source_is_an_allowlisted_choice_not_a_destination_url(
    compiled_dashboard, tmp_path, selection
):
    result = run_module(
        compiled_dashboard,
        tmp_path,
        f"""
      const m = require('./data-source');
      (async () => {{ try {{ await m.selectedConnection(new Request('http://dashboard',{{headers:{{'x-claude-smart-source':{json.dumps(selection)}}}}})); console.log('false'); }} catch {{ console.log('true'); }} }})();
    """,
    )
    assert result is True


def test_backend_reported_failure_is_not_a_zero_count(compiled_dashboard, tmp_path):
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const m = require('./reflexio-client');
      global.fetch = async () => Response.json({success:false,msg:'storage unavailable'});
      (async () => { try { await m.reflexio.getDashboardStats(); console.log('false'); } catch(e) { console.log(JSON.stringify(e.message)); } })();
    """,
    )
    assert result == "storage unavailable"


def test_dashboard_summary_and_detail_reads_follow_selected_source(
    compiled_dashboard, tmp_path
):
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const m = require('./reflexio-client');
      const calls = [];
      global.fetch = async (url, opts) => {
        calls.push({url,source:opts.headers.get('x-claude-smart-source'),body:JSON.parse(opts.body)});
        if (url.endsWith('get_dashboard_stats')) return Response.json({success:true,stats:{current_period:{total_playbooks:868}}});
        return Response.json({items:[],next_cursor:'next-page'});
      };
      (async () => {
        m.selectDataSource('managed');
        const summary = await m.reflexio.getDashboardStats();
        await m.reflexio.getRequests('page-token');
        await m.reflexio.getTranscript('request-id','transcript-token');
        console.log(JSON.stringify({summary,calls}));
      })();
    """,
    )
    assert result["summary"]["stats"]["current_period"]["total_playbooks"] == 868
    assert all(call["source"] == "managed" for call in result["calls"])
    assert result["calls"][1]["body"]["cursor"] == "page-token"
    assert result["calls"][2]["body"]["request_id"] == "request-id"
    assert result["calls"][2]["body"]["cursor"] == "transcript-token"


def test_stale_connection_identity_cannot_retarget_cached_record_ids(
    compiled_dashboard, tmp_path
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(
        'REFLEXIO_URL="https://managed.example/"\nREFLEXIO_API_KEY="new-account-key"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const m = require('./data-source');
      const oldId = m.connectionIdentity({url:'https://managed.example/',apiKey:'old-account-key'});
      (async () => {
        try { await m.selectedConnection(new Request('http://dashboard',{headers:{'x-claude-smart-source':'managed','x-claude-smart-connection':oldId}})); console.log('false'); }
        catch(e) { console.log(JSON.stringify(e.message)); }
      })();
    """,
    )
    assert (
        result
        == "This backend connection changed. Reload the dashboard before continuing."
    )


@pytest.mark.parametrize("stale_key", ["", "stale-cloud-secret"])
def test_unconfigured_runtime_uses_local_default(
    compiled_dashboard, tmp_path, stale_key
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(f'REFLEXIO_URL=""\nREFLEXIO_API_KEY="{stale_key}"\n')
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const m = require('./data-source');
      (async () => console.log(JSON.stringify(await m.selectedConnection(new Request('http://dashboard')))))();
    """,
    )
    assert result["source"] == "local"
    assert result["url"].startswith("http://localhost:")
    assert result["apiKey"] == ""


def test_usage_counts_retain_kind_and_source_identity(compiled_dashboard, tmp_path):
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const m = require('./reflexio-client');
      global.fetch = async () => Response.json({success:true,stats:[
        {kind:'profile',real_id:'p1',applied_count:3},
        {kind:'user_playbook',real_id:'7',applied_count:4},
        {kind:'agent_playbook',real_id:'7',applied_count:5},
        {kind:'playbook',real_id:'7',applied_count:9}
      ]});
      (async () => console.log(JSON.stringify((await m.reflexio.getAppliedRules()).stats)))();
    """,
    )
    assert [(s["kind"], s.get("source_kind"), s["applied_count"]) for s in result] == [
        ("profile", "profile", 3),
        ("playbook", "user_playbook", 4),
        ("playbook", "agent_playbook", 5),
        ("playbook", None, 9),
    ]


def test_proxy_blocks_stale_or_unscoped_mutations_before_forwarding(
    compiled_dashboard, tmp_path
):
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const proxy = require('./proxy');
      let forwarded = 0;
      global.fetch = async () => { forwarded++; return Response.json({success:true}); };
      (async () => {
        const statuses = [];
        for (const headers of [{}, {'x-claude-smart-connection':'old-account-identity'}]) {
          const response = await proxy.PUT(new Request('http://dashboard/api/reflexio/api/update_user_playbook',{method:'PUT',body:'{}',headers}),{params:Promise.resolve({path:['api','update_user_playbook']})});
          statuses.push(response.status);
        }
        console.log(JSON.stringify({statuses,forwarded}));
      })();
    """,
    )
    assert result == {"statuses": [409, 409], "forwarded": 0}


@pytest.mark.parametrize(
    "remembered,expected",
    [
        ("http://localhost:8071", "http://localhost:9012"),
        ("http://localhost:8071/", "http://localhost:9012"),
        ("http://127.0.0.1:8071", "http://localhost:9012"),
        ("http://127.0.0.1:8071/", "http://localhost:9012"),
        ("http://localhost:9090/", "http://localhost:9090"),
    ],
)
def test_remembered_local_endpoint_follows_bundled_port_only_for_defaults(
    compiled_dashboard, tmp_path, remembered, expected
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(
        f'REFLEXIO_URL="https://managed.example/"\nREFLEXIO_API_KEY="cloud-secret"\nCLAUDE_SMART_ALTERNATE_URL="{remembered}"\nCLAUDE_SMART_ALTERNATE_API_KEY="local-secret"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      process.env.BACKEND_PORT='9012';
      const m = require('./data-source');
      (async () => console.log(JSON.stringify(await m.selectedConnection(new Request('http://dashboard',{headers:{'x-claude-smart-source':'local'}})))))();
    """,
    )
    assert result["url"] == expected
    assert result["apiKey"] == "local-secret"


def test_saving_settings_does_not_bind_an_orphaned_key_to_localhost(
    compiled_dashboard, tmp_path
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(
        'REFLEXIO_URL=""\nREFLEXIO_API_KEY="orphaned-cloud-key"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const config = require('./config-file');
      const source = require('./data-source');
      (async () => {
        await config.writeConfig({REFLEXIO_URL:'http://localhost:8071/',CLAUDE_SMART_LEARNING_MODEL:'local-model'});
        console.log(JSON.stringify(await source.selectedConnection(new Request('http://dashboard'))));
      })();
    """,
    )
    assert result["source"] == "local"
    assert result["apiKey"] == ""


def test_server_configuration_reads_and_saves_keep_connection_identity(
    compiled_dashboard, tmp_path
):
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const m = require('./reflexio-client');
      const calls=[];
      global.fetch=async (url,opts)=>{
        calls.push({url,method:opts.method,source:opts.headers.get('x-claude-smart-source'),identity:opts.headers.get('x-claude-smart-connection'),body:opts.body ? JSON.parse(opts.body) : null});
        return Response.json(url.endsWith('get_config') ? {window_size:30} : {success:true});
      };
      (async()=>{
        for (const source of ['local','managed']) {
          m.selectDataSource(source,source+'-identity');
          const config=await m.reflexio.getServerConfiguration();
          await m.reflexio.setServerConfiguration({...config,window_size:31});
        }
        console.log(JSON.stringify(calls));
      })();
    """,
    )
    assert [row["source"] for row in result] == ["local", "local", "managed", "managed"]
    assert [row["identity"] for row in result] == [
        "local-identity",
        "local-identity",
        "managed-identity",
        "managed-identity",
    ]
    for read, write in (result[:2], result[2:]):
        assert read["method"] == "GET"
        assert read["url"].endswith("get_config")
        assert write["method"] == "POST"
        assert write["url"].endswith("set_config")
        assert write["body"]["window_size"] == 31


def test_url_less_legacy_key_never_becomes_a_local_credential(
    compiled_dashboard, tmp_path
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    config = state / ".env"
    config.write_text(
        'REFLEXIO_URL="https://managed.example/"\nREFLEXIO_API_KEY="active-key"\n'
        'CLAUDE_SMART_LOCAL_API_KEY="orphan-key"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const config = require('./config-file');
      const sources = require('./data-source');
      (async () => {
        await config.writeConfig({CLAUDE_SMART_READ_ONLY:true});
        console.log(JSON.stringify(await sources.dataSources()));
      })();
    """,
    )
    assert result["local"]["url"].startswith("http://localhost:")
    assert result["local"]["apiKey"] == ""
    assert result["managed"]["apiKey"] == "active-key"
    assert "orphan-key" not in config.read_text()


@pytest.mark.parametrize("suffix", ["?option=1", "#saved-fragment"])
def test_unchanged_historical_managed_url_preserves_its_key(
    compiled_dashboard, tmp_path, suffix
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    url = f"https://managed.example/{suffix}"
    (state / ".env").write_text(
        f'REFLEXIO_URL="{url}"\nREFLEXIO_API_KEY="active-key"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        f"""
      const config = require('./config-file');
      (async () => {{
        await config.writeConfig({{REFLEXIO_URL:{json.dumps(url)},CLAUDE_SMART_READ_ONLY:true}});
        console.log(JSON.stringify(await config.readConfig()));
      }})();
    """,
    )
    assert result["REFLEXIO_URL"] == url
    assert result["REFLEXIO_API_KEY"] == "active-key"
    assert result["CLAUDE_SMART_READ_ONLY"] is True


@pytest.mark.parametrize(
    "local_url",
    ["http://localhost:18071/?legacy=yes#saved", "http://localhost:08071/"],
)
def test_managed_save_preserves_legacy_local_url_components(
    compiled_dashboard, tmp_path, local_url
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(
        'REFLEXIO_URL="https://managed.example/"\nREFLEXIO_API_KEY="managed-key"\n'
        f'CLAUDE_SMART_LOCAL_URL="{local_url}"\nCLAUDE_SMART_LOCAL_API_KEY="local-key"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      process.env.BACKEND_PORT = "18071";
      const config = require('./config-file');
      const sources = require('./data-source');
      (async () => {
        await config.writeConfig({CLAUDE_SMART_READ_ONLY:true});
        console.log(JSON.stringify(await sources.dataSources()));
      })();
    """,
    )
    assert result["local"] == {"url": local_url, "apiKey": "local-key"}
    assert result["managed"]["apiKey"] == "managed-key"


def test_cleaning_a_legacy_url_keeps_its_same_origin_key(compiled_dashboard, tmp_path):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(
        'REFLEXIO_URL="https://managed.example/?legacy=yes#saved"\n'
        'REFLEXIO_API_KEY="active-key"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const config = require('./config-file');
      (async () => {
        await config.writeConfig({REFLEXIO_URL:'https://managed.example/'});
        console.log(JSON.stringify(await config.readConfig()));
      })();
    """,
    )
    assert result["REFLEXIO_URL"] == "https://managed.example/"
    assert result["REFLEXIO_API_KEY"] == "active-key"


@pytest.mark.parametrize(
    ("url", "provided_key", "expected_key"),
    [
        ("https://another.example/v2", None, "legacy-key"),
        ("https://current.example/", "new-active-key", "new-active-key"),
    ],
)
def test_configure_can_choose_which_conflicting_endpoint_to_keep(
    compiled_dashboard, tmp_path, url, provided_key, expected_key
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(
        'REFLEXIO_URL="https://current.example/"\nREFLEXIO_API_KEY="current"\n'
        'CLAUDE_SMART_MANAGED_URL="https://another.example/"\n'
        'CLAUDE_SMART_MANAGED_API_KEY="legacy-key"\n'
        'CLAUDE_SMART_LOCAL_URL="http://localhost:18123/"\n'
    )
    update = {"REFLEXIO_URL": url}
    if provided_key is not None:
        update["REFLEXIO_API_KEY"] = provided_key
    result = run_module(
        compiled_dashboard,
        tmp_path,
        f"""
      const config = require('./config-file');
      const sources = require('./data-source');
      (async () => {{
        await config.writeConfig({json.dumps(update)});
        console.log(JSON.stringify(await sources.dataSources()));
      }})();
    """,
    )
    assert result["managed"] == {"url": url, "apiKey": expected_key}
    assert result["local"] == {"url": "http://localhost:18123/", "apiKey": ""}
    assert "CLAUDE_SMART_MANAGED_URL" not in (state / ".env").read_text()


@pytest.mark.parametrize(
    ("saved_port", "requested_port", "initial_port", "effective_port"),
    [
        ("08071", "8071", "18071", "18071"),
        ("08071", "8071", "8071", "18071"),
        ("8071", "08071", "8071", "8071"),
    ],
)
def test_configure_does_not_move_a_key_between_fixed_and_bundled_endpoints(
    compiled_dashboard,
    tmp_path,
    saved_port,
    requested_port,
    initial_port,
    effective_port,
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(
        f'REFLEXIO_URL="http://localhost:{saved_port}/"\nREFLEXIO_API_KEY="other-port-key"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        f"""
      process.env.BACKEND_PORT = {json.dumps(initial_port)};
      const config = require('./config-file');
      const sources = require('./data-source');
      (async () => {{
        await config.writeConfig({{REFLEXIO_URL:'http://localhost:{requested_port}/'}});
        process.env.BACKEND_PORT = "18071";
        console.log(JSON.stringify(await sources.selectedConnection(new Request('http://localhost/'))));
      }})();
    """,
    )
    assert result == {
        "source": "local",
        "url": f"http://localhost:{effective_port}",
        "apiKey": "",
    }


def test_migration_refuses_a_local_url_that_normalizes_into_the_bundled_alias(
    compiled_dashboard, tmp_path
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    settings = state / ".env"
    settings.write_text(
        'REFLEXIO_URL="https://managed.example/"\nREFLEXIO_API_KEY="managed-key"\n'
        'CLAUDE_SMART_LOCAL_URL="http://127.1:8071/"\nCLAUDE_SMART_LOCAL_API_KEY="local-key"\n'
    )
    original = settings.read_bytes()
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      process.env.BACKEND_PORT = "18071";
      const config = require('./config-file');
      config.writeConfig({CLAUDE_SMART_READ_ONLY:true}).then(
        () => console.log(JSON.stringify({saved:true})),
        error => console.log(JSON.stringify({saved:false,message:error.message})),
      );
    """,
    )
    assert not result["saved"]
    assert "change its destination" in result["message"]
    assert "local-key" not in result["message"]
    assert settings.read_bytes() == original


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize(
    ("saved_port", "suffix"),
    [("08071", ""), ("08071", "?legacy=1#saved"), ("8071", "?legacy=1#saved")],
)
def test_clearing_managed_key_promotes_the_saved_local_pair(
    compiled_dashboard, tmp_path, legacy, saved_port, suffix
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    settings = state / ".env"
    prefix = "CLAUDE_SMART_LOCAL" if legacy else "CLAUDE_SMART_ALTERNATE"
    settings.write_text(
        '# claude-smart: native learning confirmed v1\nREFLEXIO_NATIVE_CLI_MODEL=""\n'
        'REFLEXIO_URL="https://managed.example/"\nREFLEXIO_API_KEY="managed-key"\n'
        f'{prefix}_URL="http://localhost:{saved_port}/{suffix}"\n{prefix}_API_KEY="local-key"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      process.env.BACKEND_PORT = "8071";
      const config = require('./config-file');
      const sources = require('./data-source');
      (async () => {
        await config.writeConfig({REFLEXIO_API_KEY:''});
        process.env.BACKEND_PORT = "18071";
        const values = await sources.dataSources();
        const activeUrl = (await config.readConfig()).REFLEXIO_URL;
        const selected = await sources.selectedConnection(new Request('http://localhost/'));
        console.log(JSON.stringify({values,selected,activeUrl}));
      })();
    """,
    )
    assert result["values"]["managed"] == {
        "url": "https://managed.example/",
        "apiKey": "",
    }
    assert result["selected"] == {
        "source": "local",
        "url": "http://localhost:8071",
        "apiKey": "local-key",
    }
    assert "managed-key" not in settings.read_text()

    if saved_port == "8071":
        # Removing query/fragment preserves a fixed endpoint and the shell's
        # ability to start the bundled service when that literal port matches.
        assert result["activeUrl"] == "http://localhost:8071//"
        classification = subprocess.run(
            [
                "bash",
                "-c",
                'source "$1"; ! claude_smart_reflexio_url_is_custom_local',
                "test",
                str(ROOT / "plugin/scripts/_lib.sh"),
            ],
            env={
                **os.environ,
                "BACKEND_PORT": "8071",
                "REFLEXIO_URL": result["activeUrl"],
            },
            check=False,
        )
        assert classification.returncode == 0


def test_explicit_managed_key_clear_preserves_a_distinct_legacy_pair(
    compiled_dashboard, tmp_path
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    settings = state / ".env"
    settings.write_text(
        '# claude-smart: native learning confirmed v1\nREFLEXIO_NATIVE_CLI_MODEL=""\n'
        'REFLEXIO_URL="https://current.example/"\nREFLEXIO_API_KEY="active-key"\n'
        'CLAUDE_SMART_MANAGED_URL="https://another.example/"\n'
        'CLAUDE_SMART_MANAGED_API_KEY="legacy-key"\n'
    )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
      const config = require('./config-file');
      const sources = require('./data-source');
      (async () => {
        await config.writeConfig({REFLEXIO_API_KEY:''});
        console.log(JSON.stringify(await sources.dataSources()));
      })();
    """,
    )
    assert result["defaultSource"] == "local"
    assert result["managed"] == {
        "url": "https://another.example/",
        "apiKey": "legacy-key",
    }
    assert "active-key" not in settings.read_text()


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        ('REFLEXIO_API_KEY="file-only"\n', {"url": "", "apiKey": ""}),
        (
            'REFLEXIO_URL="https://file.example/"\n',
            {"url": "https://file.example/", "apiKey": ""},
        ),
    ],
)
def test_dashboard_does_not_mix_connection_fields_across_sources(
    compiled_dashboard, tmp_path, saved, expected
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    (state / ".env").write_text(saved)
    result = run_module(
        compiled_dashboard,
        tmp_path,
        """
        process.env.REFLEXIO_URL = 'https://ambient.example/';
        process.env.REFLEXIO_API_KEY = 'ambient-key';
        const settings = require('./config-file');
        (async () => console.log(JSON.stringify(await settings.managedReflexioSettings())))();
        """,
    )
    assert result == expected


@pytest.mark.parametrize("already_managed", [False, True])
def test_unsaved_local_fallback_keeps_following_the_bundled_port(
    compiled_dashboard, tmp_path, already_managed
):
    state = tmp_path / ".claude-smart"
    state.mkdir()
    settings = state / ".env"
    managed = {
        "REFLEXIO_URL": "https://managed.example/",
        "REFLEXIO_API_KEY": "cloud-key",
    }
    if already_managed:
        settings.write_text(
            'REFLEXIO_URL="https://managed.example/"\nREFLEXIO_API_KEY="cloud-key"\n'
        )
    result = run_module(
        compiled_dashboard,
        tmp_path,
        f"""
      const config = require('./config-file');
      const sources = require('./data-source');
      (async () => {{
        process.env.BACKEND_PORT = "18071";
        await config.writeConfig({json.dumps({} if already_managed else managed)});
        process.env.BACKEND_PORT = "18072";
        console.log(JSON.stringify((await sources.dataSources()).local));
      }})();
    """,
    )
    assert result == {"url": "http://localhost:18072/", "apiKey": ""}
    assert "CLAUDE_SMART_ALTERNATE_URL=" not in settings.read_text()


def test_setup_does_not_switch_to_a_different_local_destination(
    compiled_dashboard, tmp_path
):
    guide = json.dumps(str(ROOT / "bin/install-guide.js"))
    result = run_module(
        compiled_dashboard,
        tmp_path,
        f"""
      const guide = require({guide});
      guide.configure(
        {{hosts:['claude-code'],backend:'local'}},
        [{{host:'claude-code',available:true}}],
        {{
          backend:'managed', localUrl:'http://127.1:8071/', localApiKey:'local-key',
          defaultLocalUrl:'http://localhost:18071/', useLocalCli:'0',
        }},
        undefined, false,
      ).then(
        () => console.log(JSON.stringify({{accepted:true}})),
        error => console.log(JSON.stringify({{accepted:false,message:error.message}})),
      );
    """,
    )
    assert not result["accepted"]
    assert "change its destination" in result["message"]
    assert "local-key" not in result["message"]


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://current.example/", "current-key"),
        ("https://another.example/", "legacy-key"),
    ],
)
def test_unattended_setup_uses_the_key_for_the_explicit_saved_endpoint(
    compiled_dashboard, tmp_path, url, key
):
    guide = json.dumps(str(ROOT / "bin/install-guide.js"))
    result = run_module(
        compiled_dashboard,
        tmp_path,
        f"""
      const guide = require({guide});
      const settings = require('./connection-settings');
      const values = new Map([
        ['CLAUDE_SMART_MANAGED_URL', 'https://another.example/'],
        ['CLAUDE_SMART_MANAGED_API_KEY', 'legacy-key'],
      ]);
      const active = {{url:'https://current.example/', apiKey:'current-key'}};
      const defaultLocalUrl = 'http://localhost:18071/';
      const saved = {{
        ...active, backend:'managed', defaultLocalUrl,
        connectionConflict:settings.conflictingLegacyConnection(values, active, defaultLocalUrl),
      }};
      (async () => {{
        const config = await guide.configure(
          {{hosts:['claude-code'],backend:'managed',url:{json.dumps(url)}}},
          [{{host:'claude-code',available:true}}],
          saved, undefined, false,
        );
        const updated = settings.rotateConnections(values, active, config.url, defaultLocalUrl, config);
        console.log(JSON.stringify({{url: config.url, apiKey: config.apiKey, updated}}));
      }})();
    """,
    )
    assert result["url"] == url
    assert result["apiKey"] == key
    assert result["updated"]["CLAUDE_SMART_MANAGED_URL"] is None
