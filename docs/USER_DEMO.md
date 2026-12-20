# User-owned Nginx recovery demo

Primary command: `linux-log-agent`; legacy terminal: `linux-log-agent cli`.
Run `./scripts/install-launcher` in the final checkout once to bind your user
command to this source, preserving the old launcher. `./scripts/demo` is an alias.
One checkout owns the two demo units; do not run competing versions.

## What this demonstrates

Real user-systemd Nginx, real `nginx -t`, actual user journal and a bounded private
Nginx error-log tail, marked loopback HTTP and official MCP SDK 2.3.0 stdio.
Four canonical **read-only** MCP calls run once each under application policy.
The desktop page is one conversation: the question field stays at the bottom, each completed check has a result card, and **Lịch sử** opens a sidebar. Choose the explicit demo/laptop target; one shared question field routes to the existing owner without expanding permissions. It contains a status bar, a question with **Hỏi AI** and
**Đọc trực tiếp** (no AI), application advice, a labelled timeline, optional
AI explanation, rollback and a before/after table. File/line and suggested handling are labelled as application output; AI
explanation is separate. The timeline labels **AI chọn** / **Ứng dụng thêm** from the actual origin;
this fast demo normally uses application-owned reads. Each timeline row represents one actual call and is collapsed initially; evidence IDs, source details and raw logs
are inside it. Journal and private error-log counts are reported separately; an unreadable source is never shown as zero. Evidence metadata and scope limits are collapsed beside the result; there is no Advanced tab. The current web presents local system diagnostics and incident records on the same guarded loopback server. Legacy VM controls are not exposed by this page; the retained implementation is unchanged. Demo/system snapshots and reports
survive a web restart as labelled historical observations. Confirmation
text is deliberately never restored or filled automatically. The restore form appears only after an explicit proposal.
Results are timestamped snapshots; press check to refresh after an external edit.

One additional local application file read is labelled separately; it is not
`query_journal`, a new canonical tool, or AI-selected dispatch. AI is optional and
only explains application findings and their evidence in one request (at most 14 seconds including worker
startup, bounded by the remainder of the 120-second diagnosis budget). Cleanup
keeps its separate owner; this is not a hard wall-clock SLA.
Application extraction, advice and AI output remain separate in UI/reports.
The model is given the actual application recommendation, labelled on the wire;
it paraphrases that finding rather than claiming an independent diagnosis. Its
explanation quality must not be reported as unaided diagnostic/tool accuracy.
Without evidence no explanation request is sent. A located syntax failure with
an available matching log requires citations to both real sources; missing
citations hide the optional explanation, never invent a reference or retry.

## Start / diagnose / restore

1. Follow the environment/install commands at the top of README. Run
   `./scripts/demo prepare` once when installing/rebinding a checkout. It changes
   only two private user units and the application's private demo config/state.
2. Run `./scripts/demo`; open **http://127.0.0.1:8766/**. Do not also start older
   port-8765/VM web applications. A busy UI port is an error, never permission to
   stop another application. Model warmup is not a diagnostic inference.
   Web startup never starts or repairs the inspected target. It can open with
   broken config, stopped services or no good checkpoint (restore then remains
   blocked). Use explicit `./scripts/demo reset` for a healthy initial scenario.
3. In another terminal run `./scripts/demo break-config --fault unknown_directive`.
   This operator-only command edits the demo file and sends one restart; the
   failed restart is intentional. Ask: “Vì sao Nginx demo không chạy?”
4. Inspect actual error location, check-config and log evidence; open the redacted
   diff with **Xem bản khôi phục**. Type or paste the exact fresh action ID yourself; it is never prefilled.
   Approval is valid for 120 seconds and bound to both bad/good SHA-256 hashes.
   Any changed file, expired ID, failed candidate test or absent checkpoint rejects
   the write. The bad version is fsynced to history before atomic replacement.
5. Press **Duyệt & khôi phục** once. **Hủy đề xuất** rejects a pending
   proposal without writing config. The restore button stays disabled until the
   exact action ID is entered and the proposal has not expired. The approval form shows a live countdown, not a calendar date. Check the before/after table below the application advice: actual syntax, service and
   marked HTTP 200. Do not resend an unknown execution. If config replacement succeeded but restart or verification failed, the UI explicitly says config was changed; `executed=true` is not `repair verified`. The bad backup remains available. `./scripts/demo reset`
   explicitly restores healthy demo config/backend, saving a new good checkpoint.

`./scripts/demo cleanup` stops only the UI with matching PID/start-time/boot
identity, waits for its owner, then restores healthy demo services. Ctrl+C closes
UI and retains cleanup ownership. Pending model cleanup is explicitly shown,
blocks another operation and rejoins the same worker until reaped; it is never
a retry of inference. Cleanup can outlive the diagnosis budget. `user-demo cleanup` in the legacy CLI instead stops
both demo units. History, logs and reports are preserved in the private state store.
No cleanup command touches system Nginx or other listeners.

## All tools in one desktop application

`./scripts/demo` serves **http://127.0.0.1:8766/**. No port-8765 process or iframe
is required. The older standalone web entrypoint remains available, but need not
be started for this application.

* **Trợ lý → Nginx demo :8080:** private user Nginx :8080, four MCP reads + a separately
  labelled private log read, optional one-request AI explanation, human-approved
  rollback and actual syntax/service/HTTP postchecks.
* **Trợ lý → Hệ thống laptop:** eleven buttons reuse `run_check` and the existing canonical
  bindings/SDK transport without inference. Optional system chat uses the existing
  Agent to choose native read-only tools. These controls run on the local laptop only. Existing VM observations remain labelled as historical VM data; new checks do not reuse that target.
  `service_status`, `verify_fix`, `disk_usage`, `listening_ports`, `list_failed_units`,
  `query_journal`, `search_log`, `memory_oom_events`, `failed_logins`, `detect_anomaly`,
  `check_config`. Nginx here is **system nginx.service / port 80**, not the demo.
* **Lịch sử:** retain up to ten completed observations per demo/system owner in private state. Expand a prior card to see its typed facts, original evidence IDs/source/timestamps and download the complete original report. System incident saving and manual comparison remain in the sidebar disclosure. History survives web restart/reset; approval text does not.
* **So với lần trước** on a card, or ask **“so sánh với lần trước”**: application code selects the immediate earlier completed observation of the same target and check scope, then reuses the existing typed comparison. It never mixes demo/system/VM data or calls a collector again. Missing history or reused evidence is rejected; partial/truncated observations retain their limits. The direct button skips AI. Otherwise at most one bounded, optional AI explanation cites evidence from both times, with the same worker cleanup ownership. No executor or approval access is supplied to that explanation. Citation IDs do not verify its meaning; a comparison is not proof of cause or repair. Diagnosis and historical comparison use separate fixed application-owned explanation policies; user/model data cannot replace either policy. The comparison projection carries typed facts once per tool and original evidence metadata once per ID, with a 2,000-byte ceiling. For a short explanation it selects one relevant or changed check, identifies that check in the AI disclosure, and retains the complete comparison table/report. If one selected check still exceeds the ceiling, AI is explicitly skipped. Both observation times must be cited; malformed, incomplete or insufficiently cited prose stays hidden without retry. Comparison prose is capped at 120 characters. Narrow checks reject observed wrong-language/repeated or obviously unfinished outputs; these checks are not semantic verification and may reject benign wording. Safe reason codes and timing/token counts are retained without raw prompts or reasoning.
Legacy VM controls and the Advanced tab are removed from the current web. The retained VM implementation and all authorization rules are unchanged.

The web exposes eleven read-only system tools and application-owned `rollback_config` in their separate scopes. The retained canonical `restart_service` is outside this web UI. All API namespaces use the existing Host/Origin/session token/CSP
guards. One diagnosis or action owner at a time; pending cleanup blocks another
operation across the conversation and history. Cancel/close joins existing owners instead of abandoning
MCP/model/VM processes. Merely opening history or selecting a target never calls a Linux tool or boots a VM.
The current page neither selects a VM target nor requests a VM terminal.

**Local limits:** system `check_config` may return `PERMISSION_DENIED` under an
ordinary account; the app does not grant root or change groups. Private demo
`nginx -t` is available when the Nginx demo target is selected. Log/anomaly tools need actual visible
history and baseline; a zero count or partial result is not universal acceptance.
No synthetic fallback is used to turn a missing permission/baseline into success.
The VM must already have its reviewed runtime/reader/helper configuration; no
VM reinstallation or privilege enablement is done by this integration.

System evidence can be expanded in-place: original ID, source and a redacted
text preview (up to 2,048 characters). A clipped preview is labelled; the complete
validated ledger remains in the report. Text is displayed as data, never HTML.
Cancellation, insufficient evidence, tool errors and unknown execution have
distinct status messages. None is relabelled as successful diagnosis.

## Nine supported configuration faults

`./scripts/demo break-config --fault NAME` supports:
`missing_semicolon`, `unknown_directive`, `invalid_port`, `missing_file`,
`missing_brace`, `duplicate_listen`, `invalid_log_level`, `invalid_worker_count`,
`invalid_processes`.

You may edit other ordinary syntax mistakes in the private config yourself. The
error is parsed from Nginx output, not looked up by fault name. Diagnostics show
Nginx's reported location (which may be the next line or EOF), not a guessed edit
location. When Nginx supplies no file/line, the app does not invent one.
Do not write credentials into the demo config. Diff/context are redacted; ambiguous
redaction fails closed. External includes/files, real system config, external
upstreams, valid alternate listening ports, arbitrary shell/dynamic modules remain
outside scope and can be rejected by safety admission instead of `nginx -t`.
The service precheck captures the actual bounded/redacted `nginx -t` diagnostic
and relays it to its own stderr from the service parent, so a fast child in the
PID sandbox need not be the journal writer. It runs once and does not invent a
log when the check fails to run. Journal attribution/availability is still read
from the real source; an absent matching record remains explicitly insufficient.

The only admitted upstream is `127.0.0.1:8081`; private missing includes are allowed
only when they do not exist (no arbitrary file reads). The missing-include case
therefore diagnoses a real missing private file, not `/etc` access.

## What is and is not repaired

* Syntax failures with a different validated good checkpoint: reviewed rollback
  can restore config and restart **only** the demo instance.
* Occupied port: app identifies real bind evidence, recommends operator inspection;
  does not kill arbitrary port owners. Config rollback is not a port repair.
* Backend stopped / 502: fixed upstream connection evidence; no invented syntax
  failure or automatic restart. Operator demo reset restores its owned backend.
* Error-log burst: actual bounded tail, not a fabricated event or full-history rate.
* Stopped service: observed state; no assertion that it stopped due to syntax.

## AI fallback and timing

Evidence appears incrementally. Application advice is immediately usable without
AI. Failure, invalid output/citations, warmup failure or model deadline are shown
as **no valid AI explanation**, not silently converted to a model success. You can
press **Đọc trực tiếp** (no AI). A second AI request is never sent
as an automatic retry. Model timeout/worker termination does not prove Ollama
backend inference stopped. Four SDK calls and one file read are app-selected;
there is no AI tool-selection accuracy metric in this fast demo.

For a located syntax error, the explanation request contains the checked config
diagnostic and a matching journal/error-log record, when one exists. Unrelated
old errors are not substituted for a missing match. Service and HTTP observations
remain visible in the application and in the complete report; they are omitted
from this syntax-only model projection to reduce input. Other failure types still
include service/HTTP/log context. Model, deadline, approval and retry limits are
unchanged. A single fast response is not a latency or reliability guarantee.

Measured `nginx -t` exit, service state and HTTP status are also projected as
explicit **application-extracted fields**, without an expected cause or a
scripted model answer. A narrow rejection check hides known explicit model
contradictions (for example, claiming a syntax error after a passing syntax
check, or claiming it already repaired something in this read-only diagnosis).
Obviously unfinished prose is rejected too, without silently completing it.
Rejected prose is not rewritten into a fake AI success and triggers no retry;
the existing application recommendation remains available. This conservative
check can reject benign wording and cannot catch every semantic mistake.
Accepted model prose still requires human checking. The system-tool chat retains
its existing separate policy; this check applies to the private Nginx demo.

## Security / oral-exam limitations

AI and human browser share one OS user. Exact typed-ID + Host/Origin/session token
protect the application workflow, not against a malicious same-UID process. The
model has no approval tool or HTTP access but OS account separation is not claimed.
Nginx uses a PID/mount sandbox with read-only host and private log/run writes;
nginx -t also isolates networking. Reader is not root; no sudo, privileged helper
or system service restart. User services are not enabled at boot.
The fixed test endpoint is not external site health. Error-log tail may omit older
entries; an empty tail is not proof of no faults. File mtime/offset/inode identify
a read; they are not invented per-line event timestamps. Existing citations only
resolve references, not semantic truth. Concurrent same-UID edits, filesystem/OS
crashes, permissions outside demo and arbitrary system faults are not universally
repairable. Prior VM implementation is retained, not modified or accepted by this
demo. Formal Week 2 / full 12-tool / deployment security acceptance are separate.

## Reproducible evaluation

Use `scripts/evaluate_user_demo.py` from README. It refuses an existing output
directory, saves/hash-locks expected causes/sources/locations before any case,
measures one run record per repetition, and exports `results.csv`, `RESULTS.md`
and raw redacted results. `--mode faults` verifies real rollback with typed-ID
simulation in an evaluator-local object, never approval of the production UI.
`--mode scenarios` performs 15 live explanations by default; `--repeats 2`
locks ten runs (five cases, twice each) before execution. Old result sets and
their expected answers are never changed. Expected answers are locked
beforehand. Review actual model text against that protocol independently. Do not
count application-extracted file/line, citation resolution or pytest PASS as AI
semantic correctness. Source code, tests and fixtures are versioned; live outputs
and personal paths are not submission source.

## Persisted sessions and verified recovery

The latest demo result, rollback receipt and last ten system snapshots survive
normal web restarts. They are historical observations, not a fresh health check.
Private JSON snapshots are capped at 1 MiB and mode 0600; reports remain private,
immutable files. Missing/invalid/unsafe state fails closed. Confirmations are not
persisted. Pending approval expires on restart; interrupted writes stay unknown
and block new writes. There is no automatic replay, retry or AI approval route.
For an interrupted system/VM session, inspect cleanup ownership separately;
`demo reset` only repairs the named private demo and does not certify old jobs.
History files from before this version are preserved, not silently migrated.

Recovery is labelled verified only when fresh config syntax is valid and the
canonical health result contains exactly one `service_active` and one
`http_health` check, each with matching source/unit/timestamps and existing,
unique evidence references. The aggregate must agree with those checks and be
`pass`; partial/error/unknown results cannot certify recovery. The application
recommendation uses this same evidence-backed gate before saying the demo is
healthy. A historical 502 log alone cannot override the later HTTP observation;
a 502 conclusion requires fresh HTTP-source evidence. Earlier inactive state is
not treated as current failure when the later two-check verification passes.
Neither the model nor application silently retries a write. A proposed restore
requires a successful config check with `valid=false`, not nullable/error data.
Checkpoint metadata must have a timezone-aware UTC timestamp. This is a bounded
config/service/loopback check, not proof of semantic root cause or general repair.

Browser requests have an eight-second response deadline. If the connection is
lost, the page keeps already-observed evidence, clears the typed confirmation
and disables operations across all tabs. It polls state with at most one pending
demo-state read; it never resends a write. Reconnection restores controls even
when the saved result is unchanged. If the server has restarted and rotated its
page token, press F5 to load the new session; approval is never renewed for you.
Aborting a browser request does not prove that the server cancelled its operation.

## UI regression and screenshots (no real approval)

```bash
.venv/bin/python -B -m pytest tests/user_demo tests/test_web_ui.py -q -p no:cacheprovider
node tests/user_demo/ui_behaviour.cjs
```

The frontend checks require an existing Node.js installation, no npm packages.
`tests/user_demo/ui_preview.py` can serve labelled fixture-only pages for visual
checks: normal, error, running AI, diff, approved/postcheck, insufficient and
expired. It never calls Ollama, MCP or systemd and denies every action write.
An approved fixture screenshot is not evidence of real human approval or recovery.

```bash
.venv/bin/python -B tests/user_demo/ui_preview.py --page src/agent/user_demo/ui.html --output /tmp/lla-ui-UNIQUE
```

Use the printed loopback URLs for screenshots. Ctrl+C closes all preview servers.
The output directory must be new and is separate from production state.

## Final manual acceptance (operator performs confirmation)

### Configuration-change observations (Linux inotify, no sudo)

The web process watches **only** the private demo `conf` directory and filters
events for `nginx.conf`. It observes close-write and atomic replacement/rename,
compares byte hashes, and retains at most 12 observations. Same-byte saves do not
count as content changes. The card **Lịch sử thay đổi cấu hình** shows detection time,
redacted previous/observed diff and explicit coverage limitations. It makes no
service call or configuration write and is not a new MCP tool. The watcher owns
one non-inheritable fd and one joined thread, closed with the web process.

Start the web **before** editing/breaking the demo config. After a change, press
**Đọc trực tiếp** or **Hỏi AI**. A history item is linked to a config diagnostic
only if its resulting hash matches the actual `nginx -t` evidence hash and its
detection precedes completion of that check; original config/log evidence IDs
are retained. A matching log is shown only if the existing extractor verified it.
This is application correlation, not an extra AI deduction or a proof that the
earlier edit caused the failure. AI remains an optional explanation of the
existing diagnostic findings; change history is not promoted to an instruction.

**No editor attribution:** inotify provides no user/PID. The UI always says the
editor is unknown; neither file owner nor the Agent UID is used as the editor.
`observed_at` is the application's detection time, not an exact write timestamp.
History lives in the private, atomic, mode-0600 `run/config-changes.json`; only
redacted diffs/hashes/metadata are persisted. Raw configuration is not logged.
Hashes and this same-user file do not authenticate an author or reviewer. It is
not auditd, not tamper-proof, and does not observe `/etc/nginx`.

After a web restart there is an offline coverage gap. If the current hash differs
from the last observed hash, the application reports that difference at startup
without inventing the edit time or the missing diff. Queue overflow, removed
watch, unsafe/symlink files, redaction failure, size limits and retention are
reported as gaps/unavailability or a withheld/clipped diff. Fast edits can be
coalesced; intermediate contents may never be observed. Do not present this as
a complete count of writes or as a security audit. Watcher failure does not grant
approval, disable diagnostic evidence, or certify that no configuration changed.

The downloaded diagnosis report contains a timestamped snapshot of this app
context, separately labelled from canonical MCP evidence; later history can
change while that report remains historical. Approval/hash/expiry rules are
unchanged. All old VM and system-tool paths remain separate.

### Human rollback acceptance

Automated local-object approvals are not this gate. A reviewer/user must perform
these steps in the actual browser; no script or AI supplies the correct code.

1. Start `linux-log-agent`. In another terminal use `linux-log-agent break-config --fault missing_semicolon`, or edit a permitted ordinary directive manually.
2. Ask why the demo failed. Inspect application-extracted file/line, actual
   `nginx -t` and matching log evidence, and the separately labelled AI explanation.
3. Open **Xem bản khôi phục**, inspect diff and countdown. A deliberately wrong
   code must leave the restore button disabled. Do not share the real code with AI.
4. Personally type/paste the exact displayed action ID and press **Duyệt & khôi phục**
   once. Check config, user service and HTTP in the before/after table. Download
   the fresh postcheck. `cleanup_pending` must be false; unknown must not be retried.
5. Record the operator/reviewer observation outside Git. Save the downloaded
   report with the source commit and date. Then `linux-log-agent reset` returns
   the private instance to good state. A timestamp/hash alone does not authenticate
   a human approval or independent reviewer. If the operator has not done this,
   manual acceptance remains **PENDING HUMAN CONFIRMATION**, never automatic PASS.

Expiry, changed-file, absent-good-copy and failed-candidate protections are covered
by isolated automated tests. To demonstrate expiry live, let a proposal expire
without confirming; create a new one afterward. Never reuse an old code.

## Retaining evaluation evidence

Use a NEW private directory under `~/Documents/Codex/linux-log-agent-evidence/`.
Keep logs/JUnit, locked ground truth, actual run rows, source fingerprint, technical
verdict and reviewed AI scores together. No historical result is replaced. A
missing run, failed assertion or unfinished cleanup yields a failed technical gate;
AI availability alone never means correct explanation. AI semantic review remains
pending until actual answer text is checked against the locked case/evidence.
These results measure explanation of application-supplied findings, not independent
AI diagnosis, 12-tool Linux acceptance or a reliability guarantee.

A limited report retains the same optional AI prose shown in the web UI under a
separate **unverified AI explanation** section. The underlying limited status and
its uncertainty are preserved; displaying AI text never upgrades it to success.
