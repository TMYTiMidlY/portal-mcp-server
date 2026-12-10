"""Optional discovery of the local macOS login-session SSH agent.

The MCP host may intentionally filter SSH_AUTH_SOCK. Only an operator's
explicit opt-in on the local stdio transport permits discovery. AsyncSSH
still owns endpoint selection (including per-host IdentityAgent and agent
disable settings); this module supplies only a missing environment default.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys

_MODE_VAR = "PORTAL_SSH_AGENT_DISCOVERY"
_SOCKET_VAR = "SSH_AUTH_SOCK"
_discovery_status = "not_started"
_discovered_socket: str | None = None


def _mode() -> str:
    value = os.environ.get(_MODE_VAR, "off")
    return value if value in ("off", "launchctl") else "invalid"


def _login_agent_socket() -> str | None:
    """Query only the current launchd context, never scan or start agents."""
    try:
        result = subprocess.run(
            ["/bin/launchctl", "getenv", _SOCKET_VAR],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if result.returncode:
            return None
        path = result.stdout.rstrip("\r\n")
        if not os.path.isabs(path):
            return None
        st = os.stat(path)
        if stat.S_ISSOCK(st.st_mode) and st.st_uid == os.geteuid():
            return path
    except (OSError, ValueError, subprocess.SubprocessError):
        # Neither the subprocess output nor exception messages (which may
        # contain the socket path) are ever included in diagnostics.
        pass
    return None


def configure_ssh_agent(transport: str) -> None:
    """Run once at CLI startup, before accepting any MCP requests."""
    global _discovery_status, _discovered_socket
    mode = _mode()
    if mode != "launchctl":
        _discovery_status = "disabled" if mode == "off" else "invalid_mode"
    elif transport != "stdio" or sys.platform != "darwin":
        _discovery_status = "not_applicable"
    elif _SOCKET_VAR in os.environ:
        # Even an explicit empty or stale value is an operator choice.
        _discovery_status = "skipped_existing_environment"
    else:
        path = _login_agent_socket()
        if path is None:
            _discovery_status = "unavailable"
        else:
            os.environ[_SOCKET_VAR] = path
            _discovered_socket = path
            _discovery_status = "discovered"


def ssh_agent_info() -> dict[str, str]:
    """Path-free process environment diagnostics, not per-host auth status."""
    path = os.environ.get(_SOCKET_VAR)
    source = "none" if path is None else "environment"
    if path and path == _discovered_socket:
        source = "launchctl"
    if path is None:
        status = "missing"
    elif not path:
        status = "empty"
    elif sys.platform == "win32":
        # Windows can use the OpenSSH named pipe; a Unix stat check is wrong.
        status = "configured"
    else:
        try:
            status = "socket" if stat.S_ISSOCK(os.stat(path).st_mode) else "invalid"
        except (OSError, ValueError):
            status = "invalid"
    return {
        "source": source,
        "environment_status": status,
        "discovery_mode": _mode(),
        "discovery_status": _discovery_status,
    }


def permission_denied_hint() -> str | None:
    """Explain a possible environment issue without claiming the auth cause."""
    if sys.platform == "win32":
        return None
    status = ssh_agent_info()["environment_status"]
    if status not in ("missing", "empty", "invalid"):
        return None
    return (
        f"Portal's SSH_AUTH_SOCK is {status}; if this host relies on "
        "ssh-agent, check the effective SSH IdentityAgent and MCP launch "
        "environment (inspect(view='server').ssh_agent), then restart the "
        "MCP server after correcting the configuration."
    )
