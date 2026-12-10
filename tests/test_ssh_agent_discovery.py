"""SSH-agent discovery must be explicit and preserve AsyncSSH precedence."""
import json
import os
import stat
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import asyncssh
import pytest

from portal_mcp_server import cli, server_info, ssh_agent
from portal_mcp_server.connection_manager import ConnectionManager, HostConfig


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    # Record the original state even when absent: discovery writes to the
    # environment directly, so teardown must undo it in headless CI too.
    monkeypatch.setenv("SSH_AUTH_SOCK", "")
    monkeypatch.delenv("SSH_AUTH_SOCK")
    monkeypatch.delenv("PORTAL_SSH_AGENT_DISCOVERY", raising=False)
    monkeypatch.setattr(ssh_agent, "_discovered_socket", None)
    monkeypatch.setattr(ssh_agent, "_discovery_status", "not_started")
    monkeypatch.setattr(ssh_agent, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(server_info, "_TRANSPORT", None)


@pytest.mark.parametrize(("mode", "transport", "platform", "expected"), [
    (None, "stdio", "darwin", "disabled"),
    ("off", "stdio", "darwin", "disabled"),
    ("unknown", "stdio", "darwin", "invalid_mode"),
    ("launchctl", "streamable_http", "darwin", "not_applicable"),
    ("launchctl", "stdio", "linux", "not_applicable"),
    ("launchctl", "stdio", "win32", "not_applicable"),
])
def test_discovery_not_attempted(monkeypatch, mode, transport, platform, expected):
    if mode is not None:
        monkeypatch.setenv("PORTAL_SSH_AGENT_DISCOVERY", mode)
    monkeypatch.setattr(ssh_agent.sys, "platform", platform)
    lookup = Mock()
    monkeypatch.setattr(ssh_agent, "_login_agent_socket", lookup)
    ssh_agent.configure_ssh_agent(transport)
    lookup.assert_not_called()
    assert "SSH_AUTH_SOCK" not in os.environ
    assert ssh_agent.ssh_agent_info()["discovery_status"] == expected


@pytest.mark.parametrize("existing", ["", "/a/stale/agent.sock", "/chosen/agent.sock"])
def test_explicit_environment_is_not_replaced(monkeypatch, existing):
    monkeypatch.setenv("PORTAL_SSH_AGENT_DISCOVERY", "launchctl")
    monkeypatch.setenv("SSH_AUTH_SOCK", existing)
    lookup = Mock()
    monkeypatch.setattr(ssh_agent, "_login_agent_socket", lookup)
    ssh_agent.configure_ssh_agent("stdio")
    lookup.assert_not_called()
    assert os.environ["SSH_AUTH_SOCK"] == existing
    assert ssh_agent.ssh_agent_info()["discovery_status"] == "skipped_existing_environment"


@pytest.mark.parametrize(("result", "mode", "uid", "expected"), [
    ("/test/agent.sock\n", stat.S_IFSOCK, 42, "/test/agent.sock"),
    ("/test/agent.sock\n", stat.S_IFREG, 42, None),
    ("/test/agent.sock\n", stat.S_IFSOCK, 99, None),
    ("relative.sock\n", stat.S_IFSOCK, 42, None),
    ("\n", stat.S_IFSOCK, 42, None),
])
def test_launchctl_returns_only_absolute_same_user_socket(
    monkeypatch, result, mode, uid, expected,
):
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=result))
    monkeypatch.setattr(ssh_agent, "subprocess", SimpleNamespace(
        run=run, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError,
    ))
    monkeypatch.setattr(ssh_agent, "os", SimpleNamespace(
        path=os.path, stat=Mock(return_value=SimpleNamespace(st_mode=mode, st_uid=uid)),
        geteuid=lambda: 42,
    ))
    assert ssh_agent._login_agent_socket() == expected
    run.assert_called_once_with(
        ["/bin/launchctl", "getenv", "SSH_AUTH_SOCK"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=2, check=False,
    )


@pytest.mark.parametrize("failure", [
    OSError("missing executable"), subprocess.TimeoutExpired("launchctl", 2),
    UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid"),
])
def test_launchctl_failure_does_not_prevent_startup(monkeypatch, failure):
    monkeypatch.setenv("PORTAL_SSH_AGENT_DISCOVERY", "launchctl")
    monkeypatch.setattr(ssh_agent.subprocess, "run", Mock(side_effect=failure))
    ssh_agent.configure_ssh_agent("stdio")
    assert "SSH_AUTH_SOCK" not in os.environ
    assert ssh_agent.ssh_agent_info()["discovery_status"] == "unavailable"


def test_launchctl_nonzero_and_missing_socket(monkeypatch):
    run = Mock(return_value=SimpleNamespace(returncode=1, stdout="/test/agent.sock"))
    monkeypatch.setattr(ssh_agent.subprocess, "run", run)
    assert ssh_agent._login_agent_socket() is None
    run.return_value.returncode = 0
    monkeypatch.setattr(ssh_agent, "os", SimpleNamespace(
        path=os.path, stat=Mock(side_effect=FileNotFoundError()),
    ))
    assert ssh_agent._login_agent_socket() is None


def test_startup_and_inspect_discovery_are_path_free(monkeypatch, tmp_path):
    monkeypatch.setenv("PORTAL_SSH_AGENT_DISCOVERY", "launchctl")
    chosen = str(tmp_path / "private-agent.sock")
    monkeypatch.setattr(ssh_agent, "_login_agent_socket", lambda: chosen)
    # Exercise the actual CLI's stdio startup path without running the loop.
    monkeypatch.setattr(cli.sys, "argv", ["portal-mcp-server"])
    monkeypatch.setattr(cli.mcp, "run", Mock())
    cli.main()
    cli.mcp.run.assert_called_once_with()
    assert os.environ["SSH_AUTH_SOCK"] == chosen
    data = json.loads(cli.inspect(view="server"))["ssh_agent"]
    # Path deliberately does not exist now: diagnostic detects a stale path,
    # without re-discovering, connecting to it or exposing it.
    assert data == {
        "source": "launchctl",
        "environment_status": "invalid",
        "discovery_mode": "launchctl",
        "discovery_status": "discovered",
    }
    assert chosen not in json.dumps(data)


def test_socket_status_and_no_keys_claim(monkeypatch):
    monkeypatch.setenv("SSH_AUTH_SOCK", "/test/agent.sock")
    monkeypatch.setattr(ssh_agent, "os", SimpleNamespace(
        environ=os.environ, stat=Mock(return_value=SimpleNamespace(st_mode=stat.S_IFSOCK)),
    ))
    assert ssh_agent.ssh_agent_info()["environment_status"] == "socket"
    assert ssh_agent.permission_denied_hint() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("identity_agent", "use_ssh_agent", "expected"), [
    (None, None, "/discovered/agent.sock"),
    ("none", None, ""),
    ("/explicit/agent.sock", None, "/explicit/agent.sock"),
    ("/explicit/agent.sock", False, ""),
])
async def test_asyncssh_precedence_after_discovery(
    monkeypatch, tmp_path, identity_agent, use_ssh_agent, expected,
):
    monkeypatch.setenv("PORTAL_SSH_AGENT_DISCOVERY", "launchctl")
    monkeypatch.setattr(ssh_agent, "_login_agent_socket", lambda: "/discovered/agent.sock")
    ssh_agent.configure_ssh_agent("stdio")
    config = tmp_path / "config"
    config.write_text("Host web01\n    HostName 192.0.2.1\n" + (
        f"    IdentityAgent {identity_agent}\n" if identity_agent else ""
    ))
    manager = ConnectionManager()
    monkeypatch.setattr(manager, "_ssh_config_files", lambda: [config])
    cfg = HostConfig(name="web01", host="web01", use_ssh_config=True,
                     use_ssh_agent=use_ssh_agent)
    kwargs = await manager._build_connect_kwargs(cfg)
    options = asyncssh.SSHClientConnectionOptions(**kwargs)
    assert options.agent_path == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("use_ssh_agent", [None, False])
async def test_permission_denied_hint_preserves_type_and_reason(
    monkeypatch, tmp_path, use_ssh_agent,
):
    yaml = tmp_path / "hosts.yaml"
    yaml.write_text("hosts:\n  web01:\n    host: 192.0.2.1\n" + (
        "    use_ssh_agent: false\n" if use_ssh_agent is False else ""
    ))
    manager = ConnectionManager(hosts_yaml=yaml)

    async def deny(**kwargs):
        raise asyncssh.PermissionDenied("original auth rejection")

    monkeypatch.setattr(asyncssh, "connect", deny)
    with pytest.raises(asyncssh.PermissionDenied, match="original auth rejection") as error:
        await manager.get_connection("web01")
    assert ("SSH_AUTH_SOCK is missing" in str(error.value)) == (use_ssh_agent is None)
