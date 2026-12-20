# Linux Log Agent — evidence-based Nginx recovery

The supported application command is **`linux-log-agent`**, opening one web UI at
**http://127.0.0.1:8766/**. `linux-log-agent cli` explicitly retains the older terminal mode.
It diagnoses and restores only `lla-nginx-demo.service`, an unprivileged
`systemctl --user` Nginx on `127.0.0.1:8080`, with its own backend on
`127.0.0.1:8081`. System Nginx, port 80 and old VM components are untouched.

## Install once, from a clean checkout

Prerequisites already required on the machine: Ubuntu with a working user systemd
session, Python **3.12**, `/usr/sbin/nginx`, `/usr/bin/bwrap` with permitted
unprivileged user namespaces, and Ollama on `127.0.0.1:11434` with the pinned
`qwen2.5:1.5b` model. No root installation is performed by these commands.
If Python 3.12 is not on PATH, set `PYTHON312` to its existing executable before running `scripts/setup-demo`. The installer refuses to overwrite an existing venv and uses `requirements-demo.lock` to reproduce the tested dependency versions.
Keep checkout paths free of spaces. Existing unrelated listeners are never killed.
The launcher installer changes only `~/.local/bin/linux-log-agent`; an old link/file
is retained in `~/.local/state/linux-log-agent/launcher-backups/`. It never edits
the old repository. Make sure `~/.local/bin` is on PATH. `./scripts/demo` remains
a compatibility alias to the same application entrypoint, not a second application.

```bash
./scripts/setup-demo
./scripts/install-launcher   # user-only command; preserves any previous launcher
linux-log-agent prepare
linux-log-agent
```

`prepare` is an explicit operator command: backs up/rebinds only the two named demo
user units to this checkout, resets demo config, starts its backend and Nginx,
checks `nginx -t` + marked HTTP 200, and saves a private good checkpoint.
It preserves existing demo history. Never run two checkouts against the same demo
state simultaneously. Ordinary startup does **not** overwrite a modified config.
The launcher checks unit/config ownership, checkpoint availability, pinned model
and Python/MCP, then warms the model (zero generated tokens). Opening the web
does not start, stop, reset or repair the inspected service: it also opens when
the config is broken or the service is stopped. The first check reads actual HTTP.
After a reboot, use the explicit `./scripts/demo reset` if you want a healthy
starting scenario; otherwise diagnose the stopped state as it is.
If the model is unavailable, evidence and application advice still work without AI.

## Five-minute demonstration

In another terminal in this same checkout:

```bash
./scripts/demo break-config --fault unknown_directive
```

Ask the web UI: “Why did the demo stop? Explain the configuration error.”
Actual `nginx -t`, user journal, service status, HTTP and the private error-log tail
appear before the optional AI explanation. AI paraphrases the labelled application findings, not an independent diagnosis.
File/line and suggested handling are
labelled **application extraction/advice**, never model accuracy.
The desktop page groups service/syntax/HTTP/log results in one status bar.
It shows application advice and a labelled tool timeline, with evidence behind disclosures.
Click **Xem bản khôi phục**, inspect the redacted diff, and **type the action
ID yourself**. Press **Duyệt & khôi phục** once to restore, or
**Hủy đề xuất** to cancel without writing. Observe fresh config/service/HTTP
results. Model failure, invalid citations or its 14-second request deadline do not
remove the application evidence/advice. No model retry or mock fallback is used. Use **Đọc trực tiếp** (no AI) for
evidence-only checks, or **Hỏi AI** for the optional explanation. The web uses one conversation with its question field at the bottom and completed checks as result cards. Select **Nginx demo :8080** for diagnosis/recovery or **Hệ thống laptop** for the 11 read-only system tools. Open **Lịch sử** for previous observations and saved reports. **So với lần trước** (or ask “so sánh với lần trước”) compares the latest completed observation with its immediate predecessor of the same target and check scope; it does not collect new data. AI explanation is optional and does not verify the comparison semantically. The older VM action UI is excluded from this web workflow; its implementation remains in the repository.
No second web port is needed. Evidence and scope limits are available in disclosures next to the result; there is no Advanced tab.
The demo also observes its private `conf/nginx.conf` with Linux inotify: the
**Lịch sử thay đổi cấu hình** card shows detection time and redacted before/after diffs.
It links matching checked bytes to existing config/log evidence, not an inferred
editor or a causal verdict. inotify does not identify who edited the file;
system `/etc/nginx` and auditd configuration are outside this feature's scope.
Existing backend authorization rules remain unchanged; opening a tab does not boot a VM.
Details and evidence IDs stay collapsed until requested.
The report download switches to the fresh postcheck after a restore. A pending
cleanup blocks another operation; it is not converted into success.

```bash
./scripts/demo reset       # explicit restore to known good; preserves history
./scripts/demo cleanup     # close owned UI, reset good; leaves intended demo services up
./scripts/demo             # one UI port, same command every presentation
```

Full instructions, safe fault names, limitations and fallback: [docs/USER_DEMO.md](docs/USER_DEMO.md).
Store submission evidence in a new private folder outside Git, for example
`~/Documents/Codex/linux-log-agent-evidence/final-YYYYMMDD-UNIQUE/`; do not use
`/tmp` for the only copy. Preserve failed runs as well as successful runs.
Offline regression (does not invoke Ollama or host collectors):

```bash
.venv/bin/python -B scripts/test_offline.py --output "$HOME/Documents/Codex/linux-log-agent-evidence/offline-UNIQUE"
```

Real private-demo evaluation is explicit, creates a NEW private evidence folder,
locks expected answers before measurements, and always resets the instance:

```bash
.venv/bin/python -B scripts/evaluate_user_demo.py --mode faults --output /tmp/lla-faults-UNIQUE --run-private-demo
.venv/bin/python -B scripts/evaluate_user_demo.py --mode scenarios --output /tmp/lla-scenarios-UNIQUE --run-private-demo
```

The second command performs 15 real model requests (5 scenarios × 3), without
retry. These are measurements, **not a reliability guarantee**. Test-local typed-ID
approval simulation is not human acceptance. CSV/Markdown/JUnit and runtime logs
belong outside the repository; do not commit them. Missing AI ground truth/review
must stay `NOT_REVIEWED`, never be inferred from application extraction.

## Project structure and retained modes

- `src/agent/user_demo/`: private instance policy, MCP binding, evidence-first diagnosis,
  application advice, optional model explanation, human-confirmed rollback, web UI.
- `src/agent/mcp_client/`, `integration_boundary/`, `coordinator.py`: existing SDK
  transport, trusted validation/budgets and application state machine.
- `src/agent/llm/`: pinned synchronous/async adapters, subprocess ownership and redaction.
- `src/mcp_server/`, `schemas/`: existing canonical scaffold/contracts and worker runtime.
- `src/control_plane/`, `deploy/lab/`: retained VM/helper implementation; not used
  or re-accepted by this user-demo path.
- `tests/`: offline regression; `scripts/test_offline.py` runs suites separately
  to avoid conflicting historical flat fixture names.

Architecture and historical component scopes: [ARCHITECTURE](docs/ARCHITECTURE.md),
[SECURITY](docs/SECURITY.md), [legacy read-only CLI](docs/READ_ONLY_AGENT.md),
[canonical scaffold](docs/P01-01-server-scaffold.md).
Older CLI/VM launchers remain in code for compatibility; they are not required
for the single-port presentation route above. Full 12-tool real-Linux acceptance,
formal Week 2 gate and deployment hardening are not claimed by this demo.

## Reopening a session

The unified web keeps the latest demo diagnosis, rollback receipt, system result
and up to ten system comparison snapshots in private application state. Reports
remain separate immutable private artifacts. Reopened observations are labelled
historical, with their date/time; read again for current status. Confirmations
are never saved or filled in. A pending proposal expires after web restart.
An interrupted write remains unknown and blocked, never automatically replayed.
Inspect outstanding processes/outcomes before an explicit `./scripts/demo cleanup`
for the private instance. This reset closes the demo scenario without claiming
that an interrupted earlier operation succeeded. An interrupted system/VM session
requires ownership/cleanup inspection; resetting the private instance does not
clear its uncertainty. No code in this persistence feature grants new privileges.
