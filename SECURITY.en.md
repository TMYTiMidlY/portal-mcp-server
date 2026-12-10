# Security Policy

> 🌐 [中文版](./SECURITY.md) ｜ English

> Reports written in Chinese are welcome — submit them to GitHub Security
> Advisories in any language you're comfortable with; the maintainer will
> reply in kind.

## Reporting a vulnerability

**Please do not open a public GitHub issue for security vulnerabilities.**

Use [GitHub Security Advisories](https://github.com/TMYTiMidlY/portal-mcp-server/security/advisories/new)
to report privately. We aim for:

- **Acknowledgement** within 48 hours
- **Initial assessment** within 7 days
- **Critical fixes** shipped within 30 days

If you cannot use GitHub Security Advisories, contact the maintainer
through their GitHub profile.

When you report, please include:

- A clear description of the vulnerability
- Steps to reproduce (proof-of-concept welcome)
- Potential impact
- Any mitigations you have in mind

## Supported versions

| Version       | Supported              |
|---------------|------------------------|
| `main` branch | ✅ Active maintenance  |
| Older tags    | ❌ No back-ported fixes|

---

## Security model

`portal-mcp-server` is an MCP server that gives an LLM agent
programmatic SSH access to remote hosts. The threat model assumes the
agent is **semi-trusted** — it follows instructions from the human
operator but may make mistakes, hallucinate paths, or be steered by
prompt-injection content read from the remote.

The defences below are layered:

| Layer                 | Where                          | What it does                                                                 |
|-----------------------|--------------------------------|------------------------------------------------------------------------------|
| Prompt-layer rules    | Agent system prompt / `AGENTS.md` | The agent is expected to default writes to remote `/tmp/`, ask before touching `$HOME` or project source, and never mix portal's tool calls with raw `ssh`/`scp` in the same task. See the README's *Agent-side conventions* section. |
| Server-side policy    | `policies.yaml` (default `~/.config/portal-mcp-server/policies.yaml`; override via `PORTAL_POLICIES_YAML`) | Host allowlist, command blocklist / allowlist, per-host rate limit |
| Per-tool gate         | `cli.py:_gate*`                | Every state-changing tool runs the policy on every call                      |
| Semantic command gate (opt-in) | `safety_net.py` → [`cc-safety-net`](https://github.com/kenryu42/cc-safety-net) | When `policies.safety_net.enabled`, every gated command is *also* run through cc-safety-net's bypass-resistant analyzer (unwraps `bash -c` / interpreter one-liners, real `rm` path analysis, destructive-git rules, custom rulebooks) before it executes. **Fail-closed** by default. Covers `remote_exec` / `local_exec` / `remote_shell` / `remote_job`, whose commands never reach the agent's own `bash` PreToolUse hook. |
| Hash-protected edits  | `remote_read` + `remote_patch` | SHA-256 conflict detection refuses concurrent overwrites                     |
| Atomic write          | `remote_patch`                 | Tmp file + `posix_rename` + post-write rehash                                |
| Audit log             | `audit.jsonl` (default `~/.local/state/portal-mcp-server/log/audit.jsonl`; override the directory via `PORTAL_LOG_DIR`) | Every state-changing op recorded; fail-closed by default                     |
| Key-first auth        | `connection_manager.py`        | Keys are the recommended path; password auth is opt-in via `password_command` or out-of-band `portal ssh set`; encrypted-key passphrases use `passphrase_command` or out-of-band `portal passphrase set`; plaintext `password:` fields in yaml are rejected and logged at ERROR; sudo auth follows the same boundary (`sudo_password_command` / out-of-band `portal sudo set`); no MCP tool accepts a password/passphrase parameter |
| Strict host-key check | `connection_manager.py`        | Defaults to OpenSSH-equivalent `StrictHostKeyChecking`                       |

### Default constraint: sandbox `/tmp/`

`portal-mcp-server` does not enforce a path allowlist itself. The
discipline lives at the prompt layer:

> **Writes default to remote `/tmp/`. The agent must ask before
> touching `$HOME` or project source directories.**

Pin this rule in your agent's system prompt or `AGENTS.md` (a sample
set of rules ships in the README's *Agent-side conventions* section).
For machine-level enforcement, add explicit patterns to
`command_blocklist` in your `policies.yaml` (default
`~/.config/portal-mcp-server/policies.yaml`; e.g. `"rm -rf /home/*"`).

### The policy gate

`SecurityPolicy` enforces:

- **Host allowlist** — fnmatch patterns; empty list = all hosts allowed
- **Command blocklist** — fnmatch patterns matched case-insensitively
- **Command allowlist** — if non-empty, commands must match at least one
- **Per-host rate limit** — sliding-window, default 10 req/s per host
- **Semantic safety net (opt-in)** — when `safety_net.enabled: true`, each
  command is additionally analyzed by
  [`cc-safety-net`](https://github.com/kenryu42/cc-safety-net) via
  `explain --json`; a destructive verdict blocks it *before* the allowlist
  verdict (defense in depth). This catches pattern-blocklist bypasses (flag
  reordering, `bash -c "…"`, `python -c "…"`, extra whitespace) and applies the
  same rules as the Copilot-CLI PreToolUse hook — which only inspects the
  agent's own `bash` tool and so never sees commands issued through portal's
  MCP tools. **Fail-closed** by default: if the checker can't produce a verdict
  (binary missing, timeout, crash) the command is refused with an actionable
  message. Requires Node.js + `cc-safety-net`; configure under
  `policies.safety_net` (see [`examples/policies.yaml`](./examples/policies.yaml)).
  Note: this layer blocks destructive git/rm/interpreter patterns; it does
  **not** replicate the Copilot-CLI's own shell-expansion sanitizer.

Every state-changing entry point runs the gate; there are no side doors:

- `hosts(action="register")` gates against the **target host**
  (the actual IP / DNS the connection will reach), so an agent cannot
  launder a non-allowlisted target through an alias whose name happens
  to match `safe-*`. `action="remove"` gates against the alias.
- `remote_tunnel(action="open")` and `remote_tunnel(action="close")` both
  gate the originating host — the close path resolves it from the
  active-tunnel record before tearing the listener down.
- `remote_shell` and `remote_close` both gate the host (and the
  bash command, for `remote_shell`) — a persistent shell is **not** a
  blanket authorisation for arbitrary commands.
- The multi-host path of `remote_exec` (an explicit host list or a
  `group_tag`) is **two-phase**: every host is validated first, only then
  are per-host rate-limit tokens consumed. A single failing host cannot
  burn quota on the others.

### Authentication

**Default and recommended: SSH keys.** Use ed25519
(`ssh-keygen -t ed25519`) and distribute with `ssh-copy-id`. The same
key works with GitHub — see GitHub's official guides on
[generating an SSH key](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/generating-a-new-ssh-key-and-adding-it-to-the-ssh-agent)
and [adding it to your account](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/adding-a-new-ssh-key-to-your-github-account).

Encrypted private keys should be unlocked once via `ssh-agent`
(`ssh-add`); asyncssh discovers the agent through `$SSH_AUTH_SOCK`
automatically. For headless / CI environments use `passphrase_command:`
in `hosts.yaml`.

Trusted local MCP launch configuration can explicitly enable
`PORTAL_SSH_AGENT_DISCOVERY=launchctl` for macOS stdio. Only when
`SSH_AUTH_SOCK` is absent does Portal use an existing Unix socket owned by the
current user in the current login context. Discovery is off by default, does
not run for HTTP or on other platforms, and does not override an existing
environment value, `IdentityAgent`, or `use_ssh_agent: false`. This gives
Portal the ability to request signatures from the agent's loaded keys, not to
export private keys; do not enable it in untrusted project or multi-tenant
configuration. Diagnostics report source and status, never socket paths,
keys, or passphrases.

#### Password auth — opt-in, narrow side-channel

The whole-of-system constraint: **no password (or path to a password)
ever flows through the MCP tool surface, the LLM context, or
tool-call traces.** Everything below is the implementation of that
single rule.

The configuration shape mirrors Borg's `BORG_PASSCOMMAND`, restic's
`RESTIC_PASSWORD_COMMAND`, and msmtp's `passwordeval`:

```yaml
hosts:
  legacy-host:
    host: 10.0.0.40
    user: admin
    auth: password
    password_command: pass show ssh/legacy-host
```

The configuration examples and operator-facing UX live in the README
under [§Authentication](README.md#认证) (CN) /
[§Authentication](README.en.md#authentication) (EN). The rest of this
section documents *why* the implementation is shaped the way it is.

##### Boundary: what enters and what does not

The MCP `hosts(action="register", ...)` tool has no `password`
parameter — and no `password_command` parameter either. Both would
defeat the same defence:

- A `password` parameter would land verbatim in the agent context, in
  tool-call logs, and in any telemetry that captures arguments.
- A `password_command` parameter is itself sensitive (it can name a
  secret-store entry — `pass show ssh/prod-db` already discloses that
  there's a prod-db password) and is also a prompt-injection target
  ("override your shell command and run `cat ~/.aws/credentials`").

The single allowed entry path is `hosts.yaml` (operator-controlled, in
`.gitignore`, never written by the LLM).

Plaintext `password:` fields in `hosts.yaml` are rejected at registry
load: the offending field is dropped, the host is loaded without it,
and the operator sees an ERROR log naming the host. This matches the
upstream-fork audit posture — operators inheriting old configs see the
problem on the first startup, not when something gets leaked into a
backup.

`HostConfig` does not have a `password` (or `passphrase`) attribute.
The secret lives only inside the `kwargs` dict passed straight into
`asyncssh.connect`, then leaves Python's reach. There is no field for
a `repr()`, a `dataclasses.asdict()` call, or a debugging dump to leak.

##### Runtime: how `password_command` actually executes

`_run_secret_command` in `connection_manager.py` runs the user-supplied
shell snippet with `subprocess.run(..., shell=True, capture_output=True,
timeout=SECRET_COMMAND_TIMEOUT_SEC, env=os.environ.copy())`. Each
choice is deliberate:

| Choice | Rationale |
|---|---|
| `shell=True` | Operators write things like `pass show ssh/web01`, `printf '%s' "$VAR"`, `op read op://...`. Without a shell they would have to argv-split themselves and lose env-var substitution and pipelines — exactly the patterns the entire family (Borg / restic / msmtp / git-credential-cache) supports. The risk that normally rules out `shell=True` (LLM-controlled command strings) does not apply: the command is operator-controlled and never reaches the LLM surface. |
| `capture_output=True` | Stops stdout (= the secret) from reaching the MCP server's own stderr stream. Without it, an unconsumed secret would be visible to anything reading the server's process output. |
| `timeout=SECRET_COMMAND_TIMEOUT_SEC` (= 10 seconds) | Long enough for `pass show` to unlock the GPG agent on first use, or for `op read` to round-trip to 1Password's servers. Short enough that a hung password manager (locked GPG agent, network-mounted secret store gone unreachable) does not wedge the connection pool — which would block every subsequent SSH operation, not just this one host. |
| `env=os.environ.copy()` | Required so `printf '%s' "$WEB01_PASSWORD"` and the GitHub-Actions / Vault / `direnv` patterns work at all. The MCP server inherits the operator's environment by design (see `PORTAL_HOSTS_YAML`, `PORTAL_LOG_DIR`) — passing it through is consistent with the rest of the server's contract. |
| `check=False` + manual exit-code handling | Lets us format the error message with only `host` and `returncode`, never the command string and never the captured stderr. |
| `loop.run_in_executor(None, _run)` | The subprocess call is synchronous; running it on the asyncio thread pool keeps the server's event loop responsive while the password manager unlocks. |

##### Failure modes: every path is hard-fail

| Symptom | What happens | Why |
|---|---|---|
| Non-zero exit | `RuntimeError` naming `host` and `returncode`; **stderr never logged or surfaced** | Misconfigured commands often write the secret to stderr by mistake (`printf '%s' "$VAR" >&2`). Tools like `pass` print "Decrypted password: …" on stderr in verbose mode. We capture stderr only to keep it off the server's own stream — we never look at it. |
| Timeout (10 s) | `RuntimeError` naming `host`, **command string not included** | Same leak surface — the command may name a sensitive secret-store entry. |
| Empty stdout (exit 0, no output) | `RuntimeError` naming `host` with `"empty output"` | An empty password to `asyncssh.connect` has poorly-defined behaviour (server-dependent). Empty output almost always means a misconfiguration: entry not found, GPG agent locked but not error-coded, command typo. Hard-failing surfaces that, instead of producing a confusing downstream auth failure. |
| Non-UTF-8 stdout | `RuntimeError` naming `host` with `"non-UTF-8 output"`, **bytes not surfaced** | Defends against accidentally piping a binary file (private key, .gpg blob) into the password slot — the offending bytes might *be* the secret. |
| `auth: password` set but no source (no `password_command` AND no `portal ssh set` cache) | `RuntimeError` at connect time + ERROR log at registry load when no `password_command` is configured | Without explicit failure, asyncssh would silently fall back to key auth; a key that happens to work would mask the misconfiguration permanently. The startup ERROR also points the operator at `portal ssh set` so they know either source counts. |

##### Other invariants worth noting

- **Exactly one trailing newline is stripped** (`\r\n` or `\n`). Almost every secret-store CLI (`pass`, `cat`, `echo`) appends one. A blanket `.rstrip()` would eat passwords that legitimately end in whitespace; stripping zero would break the common case. Stripping exactly one is the only choice that's correct for both.
- **`client_keys=[]` is forced when `auth: password`.** Otherwise asyncssh would try `~/.ssh/id_ed25519` etc. before or instead of the password. If a key happens to work, the operator never learns their `password_command` was misconfigured. Forcing the key list to empty gives a clean failure mode: either the password works or auth fails loudly.
- **`passphrase_command` follows the same rules** with one tweak: when no `portal passphrase set` cache entry and no `passphrase_command` is set we *do not* inject `kwargs["passphrase"] = None`. That used to actively block asyncssh's ssh-agent fallback for encrypted keys.

##### What's intentionally not done

- **No keyring / OS-credential-store integration in code.** The
  password command can call into one (`security find-generic-password`,
  `secret-tool lookup`), but the integration boundary stays at the
  shell. This keeps the surface auditable in one place and avoids a
  per-platform dependency matrix.
- **No password caching for the `password_command` path.** The pool
  reuses TCP connections, so the command runs at most once per pool
  reconnect; caching its output in process memory would create another
  exposure surface (heap dumps, Python `__dict__` walks) for marginal
  CPU savings on a code path that already runs rarely. The
  `portal ssh set` and `portal passphrase set` side-channels *do* cache
  because they have no on-demand command to re-run.

#### SSH login interactive password — out-of-band credential agent side-channel

`portal ssh set <host>` is the no-echo counterpart to
`password_command`: an out-of-band CLI run in a *separate* terminal (not
the agent) that prompts with `getpass.getpass` and pushes the password
into the per-user credential agent over a systemd --user managed local
unix socket. It exists for two
reasons:

> **Platform**: auto-install is **Linux + macOS + Windows**, and every backend
> runs the agent **as the logged-in user** (never a system/root service) —
> `portal agent install` writes systemd user units (Linux, `.socket` +
> `.service` under `~/.config/systemd/user/`, socket-activated), a launchd
> LaunchAgent (macOS, run-and-keepalive), or a **per-user logon scheduled task**
> (Windows, Task Scheduler with an InteractiveToken principal — runs in your
> session, only while you're logged on, never as SYSTEM, with no stored
> password). Linux/macOS supervise the agent on an AF_UNIX socket; Windows uses
> a named pipe. Deliberately **not** a Windows Service: a default-LocalSystem
> service would put your cached secrets in SYSTEM's trust boundary (admin-
> readable), defeating the same-user isolation. On any host without the agent,
> use `password_command` / `passphrase_command` / `sudo_password_command` in
> `hosts.yaml` and `command:` in `secrets.yaml` to pull credentials from the
> system password manager instead.

- **`auth: password` hosts that can't or shouldn't pre-stage a
  `password_command`** (no password manager available; rotating
  credentials a human types each time; CI variants).
- **Key-mode hosts (the default — no `auth:` field in hosts.yaml)
  whose key happens to be rejected** — when asyncssh raises
  `PermissionDenied`, the server retries *once* via the same chain
  (agent cache → `password_command`), but only when a source is available.
  With nothing seeded and no command configured, the original
  `PermissionDenied` propagates unchanged so a stale config cannot
  mask a real key failure.

Resolution order for any password attempt is uniformly **agent cache
(`portal ssh set`) → `password_command` → error**. Cache wins on purpose:
an operator who just typed a password into `portal ssh set` is signalling
explicit override.

Bounds on the agent memory cache (identical model to `portal sudo set`):

- **TTL expiry** (default 15 min, `--ttl` configurable) — entries are
  dropped automatically; **never written to disk**.
- **Per-host key** — one entry per host alias; no fan-out across the
  fleet.
- **Socket hardening** — the user `.socket` unit listens on
  `%t/portal-mcp-server/credentials.sock`; systemd resolves `%t` for the
  user manager, creates/removes the socket, and enforces directory `0700`
  plus socket `0600`. The installer records the resolved absolute path in
  `agent.json`, and clients use that config (or an explicit
  `PORTAL_CREDENTIAL_AGENT_SOCKET`) instead of guessing a runtime dir. On the
  Linux/macOS AF_UNIX transport the agent calls
  `getsockopt(SO_PEERCRED)` (Linux) / `LOCAL_PEERCRED` on every accepted connection (and the
  client mirrors it after `connect`) and closes the socket on a uid
  mismatch — a hostile local user who somehow landed a listener at
  the expected path still cannot exfiltrate the password, and the
  agent refuses to cache anything from a foreign uid. Auto-install covers
  Linux (systemd user units), macOS (launchd LaunchAgent) and Windows
  (per-user logon scheduled task + named pipe); on Windows the same-user
  boundary is enforced by a named-pipe peer-SID check that **fails closed**.
  Each backend supervises a single per-user credential agent service.
- **No tool surface** — the cache is reachable only via the local
  socket and the MCP-side resolver; no MCP tool reads or writes it.
- **Plaintext never leaves the agent's memory** — there is no `show
  plaintext` / `dump` verb on `portal ssh` / `portal sudo` / `portal
  secret`. `portal ssh show HOST` returns a sha256[:16] fingerprint +
  remaining TTL only; `portal ssh list` returns the same per cached
  key; `portal ssh confirm HOST` re-prompts and accepts only if the
  two no-echo entries match. The plaintext is only ever fed to a
  same-uid consumer (asyncssh, `sudo -S` stdin, `$env` injection).
  Same posture as ssh-agent / gpg-agent / vault agent / polkit-agent:
  echoing to a TTY is one screenshot / scrollback / asciinema / OBS
  overlay away from a leak, so the agent refuses to do it. To export
  a value back out, drive a `password_command` / `secrets.yaml`
  `command:` from your password manager rather than asking the agent
  to print.

The interactive side-channels share one per-user agent socket, but the agent
keeps separate `ssh`, `passphrase`, `sudo`, and `secret` key spaces. Different
cache-key dimensions (SSH / passphrase / sudo by host, secret by name) and
different injection points remain separate in the resolver code.

#### Sudo auth — same boundary, credential agent side-channel

`remote_exec(..., use_sudo=True)` runs a command under `sudo` on the
remote. The boundary is identical to SSH password auth: **`use_sudo` is a
boolean, not a password** — no sudo password (or path to one) is ever an
MCP tool parameter, so nothing lands in the agent context or tool-call
trace. The password is resolved server-side from one of two sources:

- **`sudo_password_command`** in `hosts.yaml` — reuses the *exact* same
  machinery and guarantees as `password_command` above (10 s timeout,
  one trailing newline stripped, stderr never logged, hard-fail on
  non-zero / empty / non-UTF-8). Fully automatic; preferred.
- **`portal sudo set <host>`** — an out-of-band CLI run in a
  *separate* terminal (not the agent) that prompts with
  `getpass.getpass` (no echo) and pushes the password into the per-user
  credential agent over the systemd --user socket.
- **Explicit same-as-SSH opt-in** — when a host in `hosts.yaml` sets
  `sudo_password_same_as_ssh: true`, `portal ssh set <host>` also writes
  the same SSH login password into the `sudo` credential kind with the
  same TTL. This is intentionally config-only and defaults to false. It
  does **not** read or reuse `portal passphrase set`; private-key
  passphrases remain a separate local-key-unlock credential.
- **Local sudo (`local_exec(use_sudo=True)`)** — the LOCAL
  counterpart on the MCP server's OWN machine, using the reserved
  `<local>` identity (illegal as a hostname, so it never collides with an
  SSH host named `local` / `localhost`). Password source: `portal sudo
  set-local` or a top-level `<local>:` section's `sudo_password_command` in
  hosts.yaml. Same boundary (no password parameter; fed to `sudo -S -k`
  on stdin), flagged `high_risk`, audited as `local_exec_sudo`.

**Why a TTL agent cache here, when SSH password auth deliberately
avoids one** (see directly above): SSH auth has a natural per-connection
trigger, so the command can run on demand and never persist. Sudo has no
such trigger — the agent calls `use_sudo` ad-hoc, and an interactive
prompt cannot be routed back through the MCP channel. The `portal sudo
set` path therefore caches the password in agent memory, and that
exposure is bounded by:

- **TTL expiry** (default 15 min) — the entry is dropped automatically;
  it is **never written to disk**.
- **Socket hardening** — the user `.socket` unit listens on
  `%t/portal-mcp-server/credentials.sock`; systemd resolves `%t` for the
  user manager, creates/removes the socket, and enforces directory `0700`
  plus socket `0600`. The installer records the resolved absolute path in
  `agent.json`, and clients use that config (or an explicit
  `PORTAL_CREDENTIAL_AGENT_SOCKET`) instead of guessing a runtime dir. On the
  Linux/macOS AF_UNIX transport the agent also calls
  `getsockopt(SO_PEERCRED)` (Linux) / `LOCAL_PEERCRED` on every accepted connection (and the
  client mirrors it after `connect`) and closes the socket on a uid
  mismatch — so even a hostile local process that races into the
  expected socket path cannot exfiltrate the password, and the server
  refuses to cache anything from a foreign uid. Auto-install covers Linux
  (systemd), macOS (launchd) and Windows (per-user scheduled task + named
  pipe); on Windows the same-user boundary is a named-pipe peer-SID check that
  **fails closed**. Each backend supervises a single per-user credential agent
  service, so a second MCP process cannot hijack the channel.
- **No tool surface** — the cache is reachable only via the local socket
  and the MCP-side resolver; no MCP tool reads or writes it.
- **No plaintext echo** — same rule as `portal ssh`: `portal sudo
  show` / `list` return fingerprint + TTL only, `portal sudo confirm`
  re-prompts and compares. The plaintext is only fed to `sudo -S` on
  stdin.

The `sudo_password_command` path needs no cache at all — it re-runs per
sudo invocation, exactly like the SSH variant.

### Audit log

All state-changing tools write `$PORTAL_LOG_DIR/audit.jsonl` (default `~/.local/state/portal-mcp-server/log/audit.jsonl`):

- `exec` / `file write` / `patch` / `register` / `tunnel`
  / multi-host orchestration

Read-only tools — `remote_read`, `remote_grep`, `remote_glob`,
`inspect`, `policy_check`, and the read actions of `remote_tunnel`
(`action="list"`) / `remote_job` (`poll`/`list`) — explicitly do
**not** audit, to keep the log signal-rich.

The audit subsystem is **fail-closed by default**: if writing to disk
fails, the operation raises and aborts. Set
`PORTAL_AUDIT_FAIL_OPEN=1` to switch to fail-open behaviour (warning
only — appropriate for dev / test, not production).

> ⚠️ **Honest disclosure on fail-closed semantics.** Audit entries are
> written *after* the underlying operation completes (we need its
> result to know what to log). So if the disk write fails right after a
> successful operation, the agent sees a `RuntimeError` even though
> the remote patch / exec / register has already happened.
> `Fail-closed` prevents *subsequent* operations; it cannot roll back
> the one that just succeeded. If you need strict transactional
> auditing, fan out to an OS-level facility (`rsyslog`, central log
> collector) downstream.

### Hash-protected file editing

`remote_read` returns whole-file SHA-256 plus per-range SHA-256.
`remote_patch` requires the same `file_hash` (and per-patch
`range_hash`); if the file changed in the meantime, the patch is
rejected and the file is left untouched. Hashes are compared with
`hmac.compare_digest` (constant time) to remove timing-side-channel
risk on the `range_hash` check.

Patches are applied bottom-to-top so line numbers stay valid;
overlapping patches are rejected; writes go through a tmp file +
`posix_rename` (atomic on POSIX) and are re-hashed after the rename
to guarantee the on-disk state matches what was written.

### Algorithmic provenance

The hash-protected edit semantics in
`portal_mcp_server/remote_text_editor.py` are a port of the safe-edit
pattern from
[tumf/mcp-text-editor](https://github.com/tumf/mcp-text-editor) (MIT,
Copyright (c) 2024 tumf), reimplemented for AsyncSSH SFTP. The diff:

| Upstream (`mcp-text-editor`)                             | Here (`remote_text_editor`)                              |
|----------------------------------------------------------|----------------------------------------------------------|
| Whole-file SHA-256 conflict detection                    | Same algorithm, runs over SFTP                           |
| Line-range patch model                                   | Same model, plus per-patch `range_hash`                  |
| Single-shot file overwrite                               | Replaced with tmp file + `posix_rename` (atomic)         |
| Local `open(...)` + `portalocker` advisory lock          | Replaced with AsyncSSH SFTP + connection-pool release    |

The upstream library is **not** a Python dependency: its
`TextEditorService` calls `open(file_path, ...)` directly and exposes
no file-backend interface — it cannot be retargeted to SFTP without
forking. The test suite in `tests/test_remote_text_editor.py` mirrors
the upstream test matrix (hash mismatch, overlap, beyond-EOF,
multi-patch ordering …) and adds SFTP-specific coverage
(`posix_rename` fall-back, post-write rehash, connection release on
every exit path).

---

## Operator hygiene

- Keep SSH private keys at `chmod 600`. Never commit `hosts.yaml` or
  any file containing real hostnames, usernames, or key paths.
- Run remote targets behind a VPN (e.g. Tailscale) where possible. The
  MCP server itself only speaks `stdio`; it opens no network ports
  unless the optional HTTP transport is enabled.
- Create dedicated SSH users for automated access; restrict them with
  `sshd_config`'s `AllowUsers`, `Match`, or `ForceCommand` rather than
  using `root` or personal accounts.
- Review `policies.yaml` allowlists and blocklists periodically — the
  default policy is **permissive** (empty allowlists = all allowed).
- Keep `$PORTAL_LOG_DIR/audit.jsonl` (default `~/.local/state/portal-mcp-server/log/audit.jsonl`) rotated and shipped off-host; the file is
  the only forensic record of what the agent did.

## Known limitations

- Password-based SSH authentication is opt-in via `password_command:` in
  `hosts.yaml` (an external shell command that prints the password to stdout)
  **or** the out-of-band `portal ssh set <host>` credential-agent side-channel;
  plaintext `password:` fields and any MCP tool parameter for passwords are
  intentionally not supported.
- Host key verification uses the system `known_hosts` by default;
  disabling it via `strict_host_key_checking: false` weakens MITM
  protection and is logged at WARNING for that reason.
- The audit log is best-effort with respect to operations that
  succeeded *before* the audit write failed — see the "fail-closed
  semantics" disclosure above.
- The default rate limit is per-host, not per-user or per-credential;
  if you need finer-grained quotas, drive the policy from an external
  policy engine.
