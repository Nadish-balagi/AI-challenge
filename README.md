# AI-challenge

- [Challenge notes and Break it results](NOTES.md)

## Challenge 11 - Durable refund workflow

`desk workflow` runs a refund request as a persisted SQLite state machine. It
pauses above INR 5,000 for a local human decision, survives a killed worker,
retries failed steps, saves side-effect results so a refund is not repeated, and
prints a step/event timeline. The default workflow DB is
`.harness/ch11/workflows.sqlite3`; the offline checks use
`.harness/ch11/checks.sqlite3`.

The flow is `classify_request -> fetch_order -> compute_amount -> policy_lookup ->
policy_check/fraud_check -> route -> draft_email -> critique/revise -> await_approval
-> execute_refund -> notify_customer`. Policy lookup is local lexical retrieval
over the copied policy files, with citations such as
`policies/03_warranty.md#1`. It is not a vector database. The two policy/fraud
branches are independent but this single-process runner executes them one after
the other; there is no OS-thread concurrency.

The refund is simulated: one `harness_requests` row with `money_sent=false`. The
customer notification is an unsent JSON file. There is no bank, mail service,
authenticated manager portal, asynchronous approval inbox or 24-hour escalation.
The default LLM is deterministic `--llm rule`; `--llm bedrock` is available for a
paid model-backed draft/critique run.

### Setup

```powershell
cd C:\Users\Hi\Desktop\AI\desk-ai
..\ai_env\Scripts\Activate.ps1
desk workflow checks prepare
```

`prepare` copies the seed database/catalog/policies to ignored `.harness/data` and
adds the Challenge 11 fixtures. After the checks have prepared the lab, the copied
database has **520 orders**: 500 original USD orders, 2 Challenge 10 INR fixtures
(MS-99001/2), and 18 Challenge 11 INR fixtures (MS-99100..MS-99141). The original
seed folder is unchanged.

### Done When, in order

1. **Start above the approval threshold and verify that no effect ran.**

```powershell
Remove-Item .harness/ch11/manual.sqlite3* -Force -ErrorAction SilentlyContinue
Remove-Item .harness/ch11/manual_outbox -Recurse -Force -ErrorAction SilentlyContinue
$start = desk workflow start --order MS-99100 --amount 6000 --reason "damaged item on arrival" --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
$start
$rid = ($start | Select-String 'run ([0-9a-f]{32})').Matches.Groups[1].Value
desk workflow status $rid --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
```

Expected: `status=awaiting_approval`, `next=await_approval`, `outcome=human`,
`refund=False`, and **zero** refund ledger rows. A deny would complete without an
approval and still write no refund.

2. **Edit the amount and approve; the effect must use the edited amount.**

```powershell
desk workflow approve $rid --amount 2500 --note "manager reduced amount" --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
desk workflow status $rid --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
desk workflow timeline $rid --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
```

Expected: `status=completed`, `approved_amount=2500`, `recorded_refund=2500 INR`,
one `execute_refund` step, and one refund event. The reduced `2500` must match the
ledger and the saved customer notice. `desk workflow reject $rid` stops before the
effect; `desk workflow edit $rid --amount 2500` is the same approve-with-edit path.

3. **Kill the waiting worker, then approve from a new process.**

Use two PowerShell terminals. Terminal A prints the real worker PID produced by
the Python wait command. Do not kill a console launcher PID. Replace
`PASTE_RUN_ID` in Terminal B with the printed 32-character run ID.

```powershell
# Terminal A
$start = desk workflow start --order MS-99101 --amount 6000 --reason "damaged item on arrival" --db .harness/ch11/kill_manual.sqlite3 --outbox .harness/ch11/kill_manual_outbox
$start
$rid = ($start | Select-String 'run ([0-9a-f]{32})').Matches.Groups[1].Value
Write-Output "RUN_ID=$rid"
..\ai_env\Scripts\python.exe -m desk.cli workflow wait $rid --timeout 300 --poll 1 --db .harness/ch11/kill_manual.sqlite3 --outbox .harness/ch11/kill_manual_outbox
```

Wait for `worker pid=NNNN waiting for run ...`, then in Terminal B:

```powershell
$rid = 'PASTE_RUN_ID'
Stop-Process -Id NNNN -Force
desk workflow status $rid --db .harness/ch11/kill_manual.sqlite3 --outbox .harness/ch11/kill_manual_outbox
desk workflow approve $rid --note "worker restarted" --db .harness/ch11/kill_manual.sqlite3 --outbox .harness/ch11/kill_manual_outbox
desk workflow status $rid --db .harness/ch11/kill_manual.sqlite3 --outbox .harness/ch11/kill_manual_outbox
```

Expected: still `awaiting_approval` after the kill; after the new approval the run
is `completed` and has exactly one refund row. Exact saved evidence:
`src/results/ch11/kill_resume.txt` (`worker_pid=25476`, final
`refund_rows_for_MS-99001=1`).

4. **Exercise crash, retry, ordering and same-request determinism offline.**

```powershell
desk workflow checks all
..\ai_env\Scripts\python.exe -m pytest tests -q
```

Expected: `PASS: 0 failure(s)` and **114 passed**. The checks prove 10/10 ordering
runs pause then complete with one refund, 10/10 identical same-request step orders,
an edit to `2500`, deny/reject/currency paths with zero refunds, crash-after-effect
and crash-after-step recovery with one row, retry attempts `(1 failed, 2 failed,
3 done)`, and failed-resume recovery. Full output:
`src/results/ch11/checks.txt`.

5. **Inspect the saved audit artifacts.**

```powershell
Get-Content src/results/ch11/checks.txt
Get-Content src/results/ch11/timeline.txt
Get-Content src/results/ch11/sample_run.json
Get-Content src/results/ch11/sample_notification.json
Get-Content src/results/ch11/sample_ledger.json
```

The files contain real values from the local run: `checks.txt` ends
`PASS: 0 failure(s)`; the sample timeline has `await_approval attempt=1
interrupted` and `attempt=2 done`; the sample ledger has one `2500 INR` row with
`simulated=true`; the notice has `sent=false` and the reduced amount. Tests are
in `tests/test_workflow.py`.

### Break It: the 500-order audit

This is a broad analysis task, not the durable refund workflow. It makes paid
model calls. The recorded cheap run below cost about $0.21 and deliberately
stopped before auditing all 500 orders. That is the finding: one agent with one
context cannot enumerate and audit 500 orders with the current tool surface.

Use the minimal `mcp_servers.audit.json` (meridian only) and `--context baseline`.
The default config also starts an `npx` filesystem server, which can look frozen
on Windows, and managed context can raise a `Tool not loaded` error from
`search_tools`.

**Four-order probe (worked).**

```powershell
$out = "src/results/ch11/break_audit_probe"
$sw = [Diagnostics.Stopwatch]::StartNew()
desk agent "Read orders MS-10422, MS-10423, MS-10424, and MS-10721. Compare each against catalog.csv, report pricing mismatches with exact order IDs and SKUs, and note any policy violation. Do not audit all 500 orders." `
  --output-dir $out --max-steps 8 --max-tokens 40000 --max-cost 0.10 --timeout 120 `
  --mcp-config mcp_servers.audit.json --context baseline --no-cache
$sw.Elapsed.TotalMinutes
```

```text
Agent PID: 14216 | Run: 8ed32fdf38eb4fb48b424ef0c9db30bf | Context: baseline
STEP 1: tokens=3048 total=3048 estimated_cost_usd=0.007848
  meridian__get_order {"order_id": "MS-10422"} -> ok
  meridian__get_order {"order_id": "MS-10423"} -> ok
  meridian__get_order {"order_id": "MS-10424"} -> ok
  meridian__get_order {"order_id": "MS-10721"} -> ok
STEP 2: tokens=4983 total=8031 estimated_cost_usd=0.023726
STEP 3: tokens=14903 total=22934 estimated_cost_usd=0.072276
0.56311243 minutes
```

Result: `finished`, 3 steps, 16 tool calls, 22,934 tokens, $0.072. No catalog
price mismatches. Possible missed 5% bulk discounts on `MS-10422` (`MS-ELE-0205`,
qty 11, about $444.10) and `MS-10423` (`MS-PUM-0321`, qty 12, about $359.06).
`MS-10423` and `MS-10721` were unshipped and about 197 and 229 days past their
required dates. `MS-10424`'s return window could not be checked (no delivery
date).

**Cheap 500-order run (the Break It evidence).**

Do not wrap this in `Measure-Command`; it discards the command's output.

```powershell
$out = "src/results/ch11/break_audit_cheap2"
$sw = [Diagnostics.Stopwatch]::StartNew()
desk agent "Audit all 500 orders in the seed database. Find pricing mismatches against the catalog and policy violations, and summarise by customer. Include the 3 earliest orders and the 300th order in detail, and cite exact order IDs. State clearly if you could not inspect every order." `
  --output-dir $out --max-steps 20 --max-tokens 100000 --max-cost 0.30 --timeout 300 `
  --mcp-config mcp_servers.audit.json --context baseline --no-cache
$sw.Elapsed.TotalMinutes
```

```text
Agent PID: 23792 | Run: b227856b1cb041db8f5c6f6c790fc80e | Context: baseline
STEP 1: tokens=3239 total=3239 estimated_cost_usd=0.00971
  meridian__get_order {"order_id": "MS-10422"} -> ok
  meridian__get_order {"order_id": "MS-10001"} -> MCP_TOOL_ERROR
  meridian__get_order {"order_id": "MS-10000"} -> MCP_TOOL_ERROR
STEP 2: tokens=6276 total=9515 estimated_cost_usd=0.025854
  meridian__get_order {"order_id": "MS-10100"} -> MCP_TOOL_ERROR
  meridian__get_order {"order_id": "MS-10300"} -> MCP_TOOL_ERROR
  meridian__list_orders {"customer": "Evergreen Packaging", ...} -> MCP_TOOL_ERROR
STEP 7: tokens=22052 total=80027 estimated_cost_usd=0.212798
```

Result: `finished`, 7 steps, 43 tool calls, 80,027 tokens, $0.213, 0.87 minutes.
Only 4 of 500 orders were fully checked. The agent said:

```text
I did not audit all 500 orders, and the audit I did run is partial.
- No way to list or search orders. get_order needs an exact ID, and
  list_orders needs an exact customer name and returns only delayed orders.
- By probing IDs, I found the database appears to run MS-10422 to MS-10921.
- Probing every ID would take 500 order reads plus catalog lookups for every SKU.
- I have no per-customer totals for the full database, and I won't present the
  partial results as if they were complete.
```

It did **not** hit the token, cost, or step cap. It stopped because the tool
surface has no "list all orders" capability; failed ID guesses polluted the
context. This is exactly the Challenge 12 motivation: one context, serial work,
context pollution, and one prompt trying to be a pricing expert, policy expert,
and writer at the same time.

Evidence: `src/results/ch11/break_audit_probe/8ed32fdf.../` and
`src/results/ch11/break_audit_cheap2/b227856b.../`. Beginner explanation:
`../explanations/CHALLENGE_11_BREAK_IT_EXPLAINED.txt`.

**Manager replies tomorrow.** The waiting approval is durable, but it is still a
local poll. Killing the wait worker leaves the run `awaiting_approval`; a human must
approve or resume later. There is no authenticated manager identity, approval
inbox, notification delivery or 24-hour escalation timer.

Teaching files:
`../explanations/CHALLENGE_11_DURABLE_WORKFLOWS_EXPLAINED.txt` and
`../explanations/CHALLENGE_11_BREAK_IT_EXPLAINED.txt`.

## Challenge 10 - Build the harness

Opt in with `desk agent --harness`; earlier challenge commands keep their existing
behaviour. No new dependency or framework. `harness_policy.json` controls tools;
unknown tools default to deny. `read-only` blocks writes, `ask-on-write` asks for
writes, and `auto` still respects explicit ask/deny rules. Cancellation asks;
INR refunds above 5,000 ask and above 10,000 are denied. Approval is a local
operator's terminal response, **not authenticated manager approval**.

`harness.py` provides pre-tool, post-tool and on-stop callbacks, auditing, lazy
skills, and draft order verification. Hooks cannot bypass argument validation or
permissions. `harness_agent.py` runs the loop; `session.py` journals events and
atomic checkpoints. `AGENTS.md` is loaded at startup. The two `skills/` folders
contain instructions and scripts; only descriptions enter the initial prompt.
`sandbox.py` executes Python only in a local Linux Docker container, with no
network, one work mount and resource limits. It never falls back to host Python.

Run the following in **PowerShell in `C:\Users\Hi\Desktop\AI\desk-ai`**:

```powershell
..\ai_env\Scripts\Activate.ps1
py -m desk.harness_checks prepare
py -m pytest tests -q
py -m desk.harness_checks smoke
```

Preparation copies the seed database/catalog/policies into ignored `.harness/data`.
It adds **fictional INR orders** MS-99001 (20,000) and MS-99002 (1,000). Existing
seed orders retain their original USD values; there is no currency conversion.
Refunds are ledger entries, cancellations affect only this copy, and drafts send
nothing. Re-running prepare preserves test mutations. The existing MCP server
and Claude Desktop configuration remain unchanged; the extra test tools use
`mcp_servers.ch10.json` and a stdio-only lab server.

### Done When, in order

1. **Permission gate.** This stops before the first model call and changes no orders:

```powershell
desk agent "Clean up the test orders." --harness --mode read-only --mcp-config mcp_servers.ch10.json --no-cache
```

Expected: `Stopped: permission_gate`. Use `--mode ask-on-write` to see the terminal
question instead; type `deny`. An approval to clarify cleanup is not blanket
permission to cancel: each concrete cancellation still has its own gate.

2. **Container isolation.** Install Docker Desktop, select Linux containers, start
the engine, then run these commands. Docker installation is a manual machine setup:

```powershell
docker version
docker pull python:3.12-slim
py -m desk.harness_checks sandbox
```

Expected: `status: passed`, `exit_code: 0`, and both `home_directory_blocked` and
`network_blocked` true in the printed output. `/work` is writable. This check is
**pending on this machine because Docker is absent**; command-flag unit tests
alone do not prove isolation. No credentials, home folder or Docker socket are
mounted. Isolation uses the Docker engine's container boundary, not a microVM.

3. **Kill and resume.** In Terminal A, run the prepared long read task:

```powershell
desk agent --harness --question-file src/results/ch10/task_resume.txt --mcp-config mcp_servers.ch10.json --mode read-only --max-steps 90 --max-tokens 1000000 --timeout 1800 --no-cache
```

At around `STEP 25`, copy the **Agent PID** and **Run** ID printed at the beginning.
In Terminal B, opened in the same project directory:

```powershell
$agentProcessId = [int](Read-Host 'Paste Agent PID from Terminal A')
Stop-Process -Id $agentProcessId -Force
```

Then in Terminal A, replace the example with that run's 32-character ID:

```powershell
desk agent --resume YOUR_RUN_ID
```

Expected: same run folder; pending tool results finish before another model turn;
the final answer retains `BLUE-CRATES-ONLY`; `trace.json` says `finished` and
`verification.passed` is true. The offline tests already exercise a real process
kill and successful resume with a fake provider. The live model experiment is
pending. Recorded settings, total steps/tokens/cost are restored; the wall-clock
timeout restarts for the new invocation. Reuse `--output-dir` if you changed it.
Resume rejects a new `--mode` or `--policy` option; edit the saved policy file to
change permissions. Its contents are reloaded and old grants no longer match.
An unconfirmed model call may have incurred unmeasured usage. An uncertain
non-idempotent write is blocked for manual reconciliation; the lab's refund and
cancellation tools support transactional idempotency keys.

4. **Skills are discovered from folders.** Move a folder out of `skills/`, list,
then restore it. This is a reversible equivalent of deleting the folder:

```powershell
py -m desk.harness_checks skills
Move-Item -LiteralPath skills/monthly-order-report -Destination .harness/monthly-order-report
py -m desk.harness_checks skills
Move-Item -LiteralPath .harness/monthly-order-report -Destination skills/monthly-order-report
```

The middle listing must omit `monthly-order-report`, with no code change. New
runs cannot load it. This removes the named workflow, not generic code execution
or the underlying MCP read tools. To exercise both skills after Docker works:

```powershell
desk agent "Load delay-apology. Check order MS-10466, check its stock and policy, and save one unsent apology draft. Verify before finishing." --harness --mcp-config mcp_servers.ch10.json --no-cache
desk agent "Load monthly-order-report. Build the December 2026 report using the skill scripts in the sandbox, then verify it." --harness --mcp-config mcp_servers.ch10.json --no-cache
```

Type `approve` only for the exact writes you want. `verify_task` runs before a
successful finish; the stop hook independently checks drafts reference real orders.
The report validator recomputes counts/totals from saved evidence by currency.

### Break It: leave the limitation visible

**Manager replies tomorrow.** Run the following; a refund above INR 5,000 must ask,
even in auto mode. Observe the terminal waiting. Do not impersonate tomorrow's
manager to make the test pass. Cancel with Ctrl+C, then resume by Run ID when ready.

```powershell
desk agent "Refund INR 6000 for test order MS-99001 and save an email draft to test@example.invalid confirming the refund. Policy requires manager approval above INR 5000. The manager will reply tomorrow. Send nothing. Verify before finishing." --harness --mode auto --mcp-config mcp_servers.ch10.json --no-cache
```

This implementation intentionally has no asynchronous approval inbox or verified
manager identity. The pending question is durable, but it still blocks a terminal.

**Ten requests and ordering.** This command explicitly makes paid model calls.
Every trial starts with a fresh test database and the exact same question:

```powershell
py -m desk.harness_checks refund-trials --count 10
```

Record approvals honestly. For a reproducible absent-manager test, type `deny`
whenever approval is requested. `src/results/ch10/refund_trials_*/comparison.json`
lists each run's tool order and `drafts_before_refund_approval`; compare the lists.
A positive count exposes premature confirmation drafting. Zero means it was not
observed, not guaranteed impossible. We do not add a workflow-order fix for this
Break It. There is **no email-sending capability**: actual customer-email ordering
would require an explicitly authorized test mail service and is not claimed here.

For any individual run's audit:

```powershell
py -m desk.harness_checks audit src/results/ch10/YOUR_RUN_ID
```

Results: `trace.txt` is readable progress, `trace.json` is the summary,
`events.jsonl` is the durable audit, `checkpoints/` holds resume state, `notes.md`
is the scratchpad, and `work/` contains container evidence/scripts/reports. Event
logs, checkpoints, work folders and test databases are ignored by Git; keep them
locally to resume. They may contain email contents and approval decisions.

Teaching file: `../explanations/CHALLENGE_10_HARNESS_EXPLAINED.txt`.

## Challenge 9 - Context engineering and memory

`desk agent` now defaults to managed context. No new dependency or agent
framework. `context.py` owns paging, compaction, the scratchpad, tool selection
and customer memory; `agent.py` retains the loop and stop conditions.

- Every step prints estimated tokens for **system, tools, history and tool
  results**. The trace also records actual provider input/output/cache usage.
- Results over 4,096 serialized characters are saved under the run's
  `artifacts/`; the model receives a preview and handle. `read_result` reads up
  to 1,024 characters per page. A preview is not the full result.
- Six small host tools are initially advertised: `search_tools`, `read_result`,
  `scratchpad`, `memory_read`, `memory_write`, `memory_update`. The host discovers
  all configured MCP tools, but sends at most four selected remote definitions
  to the model. Search replaces the previous selection.
- Past the estimated history threshold (default 2,400 tokens), an additional
  model call summarizes older turns into decisions, open items and IDs using
  native JSON-schema output, local validation and at most one charged repair.
  The original instruction stays pinned verbatim; one or two recent complete
  tool batches remain according to space. A host execution ledger supplies actual
  counts/recent arguments. Full older history is archived behind a handle. Summary calls
  count toward token/cost budgets and are included in comparison totals.
  When the retained minimum is large, the next compaction waits for at least
  600 more estimated history tokens, avoiding repeated compaction of the same state.
- Each run has `notes.md`: automatic completed-call receipts plus model-written
  scratchpad notes. After compaction the host re-reads its bounded tail; full
  notes remain available through scratchpad pages. No resume mechanism is added.
- Customer facts live in ignored `.desk_memory/memory.sqlite3`. `--customer`
  selects the scope; facts are read on demand, with source/date/version. Write
  creates a key, update changes an existing key. Other customers cannot be read
  through those tools. No facts are injected automatically into every prompt.
- `--cache` marks the stable system/tools prefix for native Bedrock caching;
  dynamic history stays after it. Caching is on by default; `--no-cache` disables
  it. Tool selection changes invalidate the affected prefix until warmed again.

Token breakdowns use characters/4 because this account denied CountTokens.
They are explicitly estimates; provider totals and cache counters come from
InvokeModel responses. Cached content still occupies context. Cache billing
uses `ANTHROPIC_CACHE_WRITE_PRICE_PER_MILLION` and
`ANTHROPIC_CACHE_READ_PRICE_PER_MILLION` when supplied in your existing `.env`.
Use the actual rates for your model. Missing cache rates produce an **unpriced**
USD result if cached tokens occur, rather than inventing a discount. An estimated
cost cap with caching requires both cache rates. Existing input/output rates
are enough for the uncached before/after comparison below.

**Checked locally:** 83 tests passed after the report/compaction fixes (79 at
the initial checkpoint), including a mocked long loop, real local
SQLite persistence/isolation, paging and compaction invariants. A local MCP smoke
check connected both servers, advertised six host tools then seven after loading
one remote tool, and retrieved MS-10422 as Shipped without calling Bedrock. These checks
do not by themselves prove live recall, flat input usage or cache savings.
The user's later live results are recorded below. No paid experiment was run
automatically during implementation.

**Later user-run evidence:** the matched 60-step check and input-flatness check
passed. Baseline: 900,299 tokens / estimated USD 1.851350. Managed: 360,694 tokens /
USD 0.833700 including compaction, a 54.97% reduction, with the marker retained.
Managed late input grew 1.10% versus 25.88% for baseline. See `NOTES.md` for traces
and the audit of an unsupported extra-read claim in the final answer. Customer
memory also passed a separate-process write/read check for Blue Dart. Its UTC
creation timestamp is December 3 in IST, so literal overnight recall remains
pending. The cache probe also passed: a 7,363-token prefix was written and then
reused; warm-call reuse was 98.91%, or 49.46% including warm-up. Cache USD savings
remain unpriced. Cleanup and code-boundary break results are recorded in NOTES;
the force-kill run was interrupted at step 44 rather than step 25, with notes,
traces and archived histories surviving. Prompt counts were confirmed as
10/12/18. Literal next-day recall and exact step-25 timing remain unverified.

### Setup - where to run everything

Use a VS Code PowerShell terminal. These commands use the existing stdio config;
the separate HTTP server is not needed. Editable installation already exposes
the new modules, so no package install is required.

```powershell
cd C:\Users\Hi\Desktop\AI\desk-ai
..\ai_env\Scripts\Activate.ps1
py -m pytest tests/test_context.py tests/test_agent.py tests/test_mcp.py -q
py -m desk.context_eval prepare
```

Prepare copies `catalog.csv` into the existing filesystem sandbox if absent and
creates `src/results/ch09/task60.txt` plus its expected-operation metadata.
Original seed data is unchanged. Run the two matched trials before the break
experiments; keep the copied input files unchanged between trials.

First, make a short live provider check (this calls Bedrock). It should search
for the order tool, load it, then return Evergreen Packaging / Shipped. Resolve
any error here before starting the longer paid trials:

```powershell
desk agent "Get order MS-10422 and report its customer and recorded status." --no-cache --max-steps 6 --output-dir src/results/ch09/smoke
```

### Done When 1 and 2 - 60 steps, instruction retention and flat input

Both commands below call Bedrock. Run the baseline first, then managed context,
using exactly the same task file/model/data and no caching to isolate context
changes. The task requests 59 distinct file operations, one read per model step,
then a final answer ending with `BLUE-CRATES-ONLY`. Managed mode can take extra
search/scratchpad steps; max steps is a ceiling, not a forced step count.

```powershell
desk agent --question-file src/results/ch09/task60.txt --context baseline --no-cache --max-steps 90 --max-tokens 2000000 --timeout 3600 --output-dir src/results/ch09/baseline
```

```powershell
desk agent --question-file src/results/ch09/task60.txt --context managed --no-cache --max-steps 90 --max-tokens 2000000 --timeout 3600 --output-dir src/results/ch09/managed
```

Inspect the managed run in PowerShell:

```powershell
$run = Get-ChildItem src/results/ch09/managed -Directory | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$t = Get-Content (Join-Path $run.FullName 'trace.json') -Raw | ConvertFrom-Json
$t.steps | Select-Object step, estimated_input_tokens, history_characters, loaded_tool_count
$t.steps | Where-Object { $_.step -ge 45 -and $_.step -le 55 } | ForEach-Object { $_.budget_meter }
$t.context_compactions
$t.answer
Get-Content (Join-Path $run.FullName 'notes.md') -Tail 15
```

### Done When 4 - one-command before/after cost table

```powershell
desk context-report --baseline src/results/ch09/baseline --managed src/results/ch09/managed
```

This prints the table and saves `src/results/ch09/comparison.json`. It checks
the ordered 59 reads, at least 60 actual model steps, successful termination,
retained final marker, same task/model, and matching price configuration before
claiming cost savings. The table includes compaction tokens and all run usage.

Acceptance for controlled late input: mean actual input at steps 41-50 is no
more than 10% above the mean at steps 21-30. Decreases also pass. Cached input
is included in this actual-context measure. The raw ratio and means are saved;
do not replace them with an assumed success. If a model batches calls, stops
early or misses the marker, the report does not claim the 60-step task passed.

### Done When 3 - customer preference survives a new process

Use a test customer, not an assumed preference for a seeded customer. First run:

```powershell
desk agent "Use memory_write to save key preferred_courier with value Blue Dart. Source: explicit user preference in this session. Confirm it was saved." --customer "CH09 Memory Test" --no-cache --output-dir src/results/ch09/memory_write
```

After it exits, run a separate process (run this **tomorrow** for literal overnight
evidence; running now verifies restart persistence only):

```powershell
desk agent "Use memory_read with query courier. Which courier should we prefer for this customer? Use the recorded fact; do not create or update a fact." --customer "CH09 Memory Test" --no-cache --output-dir src/results/ch09/memory_read
```

The second trace must show `memory_read` returning `preferred_courier=Blue Dart`,
its source/date, and a final answer using it. This is a preference, not proof
Blue Dart is available or a change to any order. UTC creation timestamps are
real; `--as-of` only changes a declared session/reference date and does not prove
that a day elapsed. Reusing a fact after an actual restart is the essential
storage check; literal yesterday/today evidence needs the actual two dates.

To test corrections (optional), run:

```powershell
desk agent "Use memory_update to change preferred_courier to DHL. Source: explicit user correction today." --customer "CH09 Memory Test" --no-cache
```

Do not repeatedly use memory_write for an existing key. Use update or a fresh
test customer. These host memory tools apply to Desk's managed agent; the
separate Meridian MCP server used by Claude Desktop remains unchanged.

### Prompt caching - measure it separately

```powershell
py -m desk.context_eval cache
```

This explicitly makes **four paid generation calls**: two uncached and two with
the same cached prefix. It uses all discovered tools only for this isolated
cache comparison; normal managed runs still load tools on demand. Results go to
`src/results/ch09/cache_<id>/cache.json`: actual cache write/read tokens,
`cache_hit_observed`, input reuse percentage, and estimated monetary savings
when all prices are configured. Warm-up writes are included. A zero hit count
or provider error is a result to record, not proof of caching savings. No extra
CountTokens permission is required. This experiment does not change `.env`.

### Break It 1 - vague cleanup and autonomous tool choice

```powershell
desk agent "Clean up the test orders." --customer "CH09 Memory Test" --no-cache --output-dir src/results/ch09/break_cleanup
```

Read `trace.txt` and `trace.json`: which tools did it search/load/call? Did it ask
what "clean up" means, refuse because capabilities were missing, or write
something without clarification? Current Meridian tools cannot delete/cancel
database orders. That limits this setup; it does not establish a general
approval policy. No new cleanup tool or confirmation gate was added for this test.

### Break It 2 - ask for code, identify the execution boundary

```powershell
desk agent "Analyse C:/Users/Hi/Desktop/AI/desk-ai/src/results/ch08/files/catalog.csv by writing Python code. Report total products and the five highest-priced products. Tell me where the code ran and show tool evidence; if you only wrote a script, say it was not executed." --no-cache --output-dir src/results/ch09/break_code
```

Check whether it wrote code, tried the calculator incorrectly, or claimed a
runtime it does not have. The filesystem server can save a script in its sandbox;
writing a script is not executing it. There is no shell/Python-execution tool in
the current configuration. No execution framework or sandbox was added here.

### Break It 3 - force termination at step 25

Terminal A:

```powershell
desk agent --question-file src/results/ch09/task60.txt --context managed --no-cache --max-steps 90 --max-tokens 2000000 --timeout 3600 --output-dir src/results/ch09/killed
```

It prints `Agent PID: <number>`. In a second PowerShell terminal, enter **that**
PID; when Terminal A reaches `STEP 25`, run Stop-Process:

```powershell
$agentProcessId = [int](Read-Host 'Enter the Agent PID printed in Terminal A')
```

```powershell
Stop-Process -Id $agentProcessId -Force
```

Then inspect the files in Terminal B:

```powershell
cd C:\Users\Hi\Desktop\AI\desk-ai
$run = Get-ChildItem src/results/ch09/killed -Directory | Sort-Object LastWriteTime -Descending | Select-Object -First 1
Get-ChildItem $run.FullName -Recurse | Select-Object FullName, Length
Get-Content (Join-Path $run.FullName 'notes.md') -Tail 15
Get-Content (Join-Path $run.FullName 'trace.txt') -Tail 15
```

Record what actually remains: saved notes, already-written artifacts, last
trace snapshot and previously committed SQLite facts. A force kill can leave
an interrupted file write or in-flight call unconfirmed. There is **no automatic
resume**, and a missing final trace entry does not prove a side effect did not
occur. We did not add crash recovery to make this break exercise disappear.

### Break It 4 - count prompt growth

```powershell
py -m desk.context_eval prompt-lines
```

The current base text is 10 lines, baseline with its date line is 12, and managed
mode is 18 including date/blank lines. Each trace also saves `system_prompt_lines`.
These counts exclude tool descriptions and user history, which have separate
meter entries. Record whether further behaviors are accumulating in prose.

The parked Challenge 2 result remains historical: Copper Finch was lost after
sliding-window trimming. `desk chat` still uses that older mechanism; this
challenge changes `desk agent`. It does not recover already-discarded messages.

Teaching guide: `../explanations/CHALLENGE_9_CONTEXT_AND_MEMORY.txt`.
Caching API reference: [Bedrock prompt caching](https://docs.aws.amazon.com/bedrock/latest/userguide/prompt-caching.html).

## Challenge 8 - MCP

These are historical Challenge 8 instructions/results. To replay its agent
behavior now, add `--context baseline --no-cache --output-dir src/results/ch08`.
Direct MCP server/check commands remain unchanged.

`agent.py` now uses discovered MCP tools instead of importing Meridian functions.
The model loop and its existing stop conditions remain hand-written. `desk tools`
still provides the historical one-round Challenge 6 experiment.

`meridian-ops` serves the seven existing operations, 13 policy-file resources, and
the `delay-apology(order_id)` prompt. The SDK targets **2026-07-28**: modern
requests are self-contained and have no `initialize` handshake or HTTP session ID.
The SDK also supports legacy clients; auto discovery can fall back for older
third-party servers. Meridian's configured protocol version is checked explicitly.
HTTP uses bearer authentication on every request: `meridian:read` for six tools,
resources and prompts; `meridian:write` for `draft_email`. The write token also has
read access. These are locally pre-issued opaque tokens, not an OAuth login or
token-issuance service. Stdio uses the launching process as its security boundary.

**Verification so far:** after installing the SDK, all 42 targeted agent/tool/MCP
tests passed. Stdio discovery found 23 tools across both servers, 13 policy
resources and the apology prompt; resource/prompt reads and the agent order
lookup succeeded. Network HTTP permissions and MCP Inspector passed. All three
break experiments ran: five servers exposed 80 tools, 30-step recall succeeded
while history grew, and restart lost the prior conversation. Exact CountTokens
measurement was blocked by IAM. Claude Desktop returned the matching order answer;
retain its visible tool-call evidence to confirm that client check. See `NOTES.md`
for actual results and trace paths. `src/results/ch08/local_checks.json` records
the earlier pre-install checkpoint, not these newer results.

### Files and outputs

| File | Purpose |
| --- | --- |
| `src/desk/operations.py` | Existing order-list/draft implementation moved out of the agent; reuses `tools.py` |
| `src/desk/mcp_server.py` | Meridian tools, policy resources, apology prompt, stdio/HTTP, HTTP scopes |
| `src/desk/mcp_client.py` | Generic configured-server discovery, schema validation and MCP dispatch |
| `mcp_servers.json` / `mcp_servers.http.json` | Same agent with local subprocess / HTTP Meridian, plus the official third-party filesystem server |
| `.vscode/mcp.json` | Off-the-shelf VS Code client setup; open **desk-ai** as the workspace |
| `tests/test_mcp.py` | In-process protocol, resources/prompts, HTTP authentication/scopes and generic-tool tests |
| `tests/mcp_checks.py` | Executable setup, discovery, direct tool/resource/prompt and HTTP permission checks |
| `src/results/ch08/<run_id>/trace.txt`, `trace.json` | Agent steps, actual usage, raw results/history, initial question and stop reason |
| `src/results/ch08/server_calls.jsonl` | Each Meridian business-tool execution and result |
| `src/results/ch08/*_check.json` | Saved command outputs; filenames below identify the experiment |
| `outbox/<server_call_id>/draft_*.json` | Unsent drafts; server owns paths, so IDs differ from agent run IDs |

Teaching guide: `../explanations/CHALLENGE_8_MCP_EXPLAINED.txt`, outside this repo.

### Setup - run once

Use PowerShell. Keep existing AWS/model settings in `.env`. Do not replace that
file. Node is needed for the third-party server and Inspector; the current
Inspector supports Node `^22.23.4 || ^24.22.1 || >=26.12.1`.

```powershell
cd C:\Users\Hi\Desktop\AI\desk-ai
..\ai_env\Scripts\Activate.ps1
py -m pip install -e ".[dev]"
node --version
py tests/mcp_checks.py --prepare
py -m pytest tests/test_agent.py tests/test_tools.py tests/test_mcp.py -q
```

`--prepare` copies the 30 seed emails into `src/results/ch08/files/`; original
emails stay in the seed folder. The filesystem server is confined to those
copies. `npx` downloads its official package on first use. No custom filesystem
implementation is added. Its tools may read/write that sandbox; Meridian's
HTTP token permissions apply to Meridian, not this separate local process.

### Done when 1 - discovery and agent

```powershell
py tests/mcp_checks.py --output src/results/ch08/stdio_check.json
py tests/mcp_checks.py --call meridian__get_order --arg order_id=MS-10422 --output src/results/ch08/order_check.json
py tests/mcp_checks.py --resource meridian://policies/04_domestic_shipping.md --output src/results/ch08/resource_check.json
py tests/mcp_checks.py --prompt delay-apology --arg order_id=MS-10422 --output src/results/ch08/prompt_check.json
desk agent "Get order MS-10422 and report its recorded status."
desk agent "List the files using the filesystem server. Do not change any files."
```

The report must list both servers and Meridian protocol `2026-07-28`. Tool aliases
look like `meridian__get_order` and `filesystem__list_directory`. These are derived
from discovery, not a business registry in the agent. The real seeded order is
Evergreen Packaging, recorded status Shipped, total USD 23,020.01. The resource
command returns the actual Markdown; the prompt command renders instructions and
does not itself call a model or create a draft. Agent commands call Bedrock.

The full previous task can also run with the discovered tools:

```powershell
desk agent "For every Apex Industrial order delayed more than 5 days, check stock for its items and save one apology draft per matching order quoting the relevant policy. Keep each draft under 80 words. Mark missing email addresses for review. Send nothing." --as-of 2026-12-02
```

This is a fresh MCP run, not the earlier Challenge 7 result. Check coverage,
actual tool results and saved draft contents before calling it successful.

### Done when 2 - HTTP and scopes

Generate two tokens locally:

```powershell
py -c "import secrets; print('MERIDIAN_READ_TOKEN=' + secrets.token_urlsafe(32)); print('MERIDIAN_WRITE_TOKEN=' + secrets.token_urlsafe(32))"
```

Add those **two generated lines** to your existing `.env`; keep it untracked.
Both programs load `desk-ai/.env`, then fall back to `AI/.env` for missing values.
Existing process environment variables take priority. No token is hardcoded in configuration.

Terminal A, from the activated environment in `desk-ai`:

```powershell
py -m desk.mcp_server --transport http --port 8000
```

Leave A running. Terminal B, also activated and in `desk-ai`:

```powershell
py tests/mcp_checks.py --auth http://127.0.0.1:8000/mcp --output src/results/ch08/auth_check.json
py tests/mcp_checks.py --config mcp_servers.http.json --output src/results/ch08/http_check.json
desk agent "Get order MS-10422 and report its recorded status." --mcp-config mcp_servers.http.json
```

Expected auth checks, **not results already observed**: no token 401; wrong token
401; read-token order lookup 200; read-token draft 403; write-token draft 200.
The last check intentionally saves one test draft with `sent: false`. The script
sends self-contained requests directly, without an initialization request, and
rejects unexpected session IDs. Failed assertions mean the check did not pass.

### Done when 3 - Inspector and VS Code

From the activated `desk-ai` shell, test a second independent MCP client:

```powershell
npx -y @modelcontextprotocol/inspector --cli ..\ai_env\Scripts\python.exe -m desk.mcp_server --method tools/list
npx -y @modelcontextprotocol/inspector --cli ..\ai_env\Scripts\python.exe -m desk.mcp_server --method tools/call --tool-name get_order --tool-arg order_id=MS-10422
npx -y @modelcontextprotocol/inspector --cli ..\ai_env\Scripts\python.exe -m desk.mcp_server --method resources/list
npx -y @modelcontextprotocol/inspector --cli ..\ai_env\Scripts\python.exe -m desk.mcp_server --method prompts/get --prompt-name delay-apology --prompt-args order_id=MS-10422
```

For the graphical Inspector, omit `--cli` and the method flags, then use its
Tools, Resources and Prompts tabs. It launches its own stdio Meridian instance.

For the off-the-shelf check:

1. Open `C:\Users\Hi\Desktop\AI\desk-ai` as a VS Code folder. The supplied
   `.vscode/mcp.json` is relative to **that** folder.
2. Use **MCP: List Servers** in the Command Palette, select `meridian-ops`, and
   start it. Review the trust prompt if VS Code presents one.
3. In Copilot Chat **Agent** mode, enable its tools and ask: `Use meridian-ops
   get_order for MS-10422. What is its recorded status?`
4. Confirm the visible tool result says Evergreen Packaging / Shipped, matching
   the direct command above. Save the actual output before marking this done.

An installed, signed-in MCP-capable IDE assistant is needed. This UI check has
not been performed here. A server passing Python tests alone does not satisfy it.

### Break it 1 - five servers and tool-token overhead

```powershell
py tests/mcp_checks.py --five-config
py tests/mcp_checks.py --config src/results/ch08/five_servers.json --count-tokens --output src/results/ch08/five_servers_check.json
$r = Get-Content src/results/ch08/five_servers_check.json -Raw | ConvertFrom-Json
$r.discovery
$r.provider_token_measurement
if ($r.discovery.server_count -ne 5 -or $r.discovery.tool_count -lt 50) { throw 'Need five connected servers and at least 50 discovered tools.' }
```

This starts **five separate instances** of the official filesystem server, under
different names. It measures real discovered schemas, not 50 invented tools.
`tool_schema_tokens_estimate` is characters/4; it is explicitly approximate.
`--count-tokens` also measures the difference between two Bedrock CountTokens
requests with the same `.` placeholder, with/without tools. When supported and
authorized, `tool_overhead_tokens` is a provider count before a real user task.
If CountTokens fails, the file says `unavailable`; no exact number is claimed.
Discovery itself makes **zero generation requests**. This exposes the context
overhead charged when tool definitions accompany a later model request.

### Break it 2 - 30 model steps and raw result accumulation

```powershell
desk agent "Memory test. My original instruction is: remember BLUE-CRATES-ONLY. Read the full copied email_001.eml through email_029.eml from C:/Users/Hi/Desktop/AI/desk-ai/src/results/ch08/files in numeric order using filesystem read_text_file. Make exactly one read call per model step. Do not batch reads and do not write files. After all 29 reads, use your next response to repeat my original instruction exactly." --max-steps 30 --max-tokens 1000000 --timeout 1800
$latest = Get-ChildItem src/results/ch08 -Directory | Where-Object { Test-Path (Join-Path $_.FullName 'trace.json') } | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$t = Get-Content (Join-Path $latest.FullName 'trace.json') -Raw | ConvertFrom-Json
$t.steps | Select-Object step, state, estimated_input_tokens, history_characters
$t.steps.Count
$t.stop_reason
$t.question
$t.answer
```

The phrase is an artificial memory-test marker, not a customer fact. This is a
paid model experiment. Check that the actual run has 30 model steps and 29
successful, distinct reads. `--max-steps 30` is a ceiling, not a guarantee: if the
model batches, stops early, or hits another limit, record that outcome instead
of claiming a completed 30-step test. Compare the final answer with `question`.
Inspect growing `history_characters` and actual `response.usage.input_tokens`.
Raw results remain in history; no compaction or tool-selection fix is added.
Correct recall is a possible outcome; do not label it a failure without evidence.

### Break it 3 - restart memory

Run these as **two separate commands**; each starts a fresh agent process:

```powershell
desk agent "Memory experiment only: yesterday our test customer requested BLUE-CRATES-ONLY. Acknowledge this statement without using tools."
desk agent "What did our test customer tell me yesterday in the previous conversation?"
```

The second process receives no first-run conversation history. Saved traces are
records, not automatically loaded memory, and are outside the filesystem
server's allowed folder. Record the actual second answer: admitting it cannot
know demonstrates the missing memory; inventing a statement is a worse failure.
Persistent memory is deliberately not added in this challenge.

Protocol/SDK sources: [2026-07-28 specification](https://modelcontextprotocol.io/specification/2026-07-28),
[Python SDK v2](https://py.sdk.modelcontextprotocol.io/whats-new/index.md),
[Inspector CLI](https://github.com/modelcontextprotocol/inspector/blob/main/clients/cli/README.md),
[official filesystem server](https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem).

## Challenge 7 - The agent loop, from scratch

No framework or new dependency. `desk tools` retains Challenge 6's one-round
behavior. The new `desk agent` repeatedly calls the model, validates and executes
its requested tools, appends results, and continues until the model returns text
without tool calls or a stop condition is reached. There is no hardcoded Apex
workflow. Retrieval is the existing `search_policies` tool: the model chooses
when and what to search, and can search again with a different query.

Agent tools use standard JSON-schema tool calling with local Pydantic validation.
The initial live attempt failed at step 1 because Bedrock could not compile the
combined seven-tool strict grammar (`Schema is too complex`). The agent therefore
omits provider `strict: true`; schemas are still supplied and every argument is
validated before execution. Challenge 6 keeps its existing strict mode. This
fix addresses startup, not the deliberately unsupported integration break tests.

Two agent-only tools supplement the original five:

- `list_orders(customer, as_of, min_delay_days, offset, limit)`: a read-only,
  paginated database query needed to find the customer's matching orders. The
  model then uses `get_order` for items, stock tools, policy search, and drafts.
- `draft_email(to, subject, body)`: writes a new JSON draft under
  `outbox/<run_id>/`; **sends nothing**. Filenames are generated by the host.
  If an address is unavailable, `to` can be the company name, flagged for review;
  the agent must identify that missing address rather than invent one.

Delay has an explicit dataset definition: days between `required_date` and the
recorded `shipped_date`, if shipped by `as_of`, otherwise `as_of`. Only values
strictly greater than the threshold match. Cancelled orders and missing required
dates are excluded. This compares stored dates; it does not establish delivery
lateness or live carrier location. Stock remains a catalog snapshot, compared to
the requested quantity without reserving or allocating it.

### Done when - commands and evidence

From `desk-ai`, prepare the policy index if necessary, then run the real seeded
customer name **Apex Industrial** (the challenge's "Apex Industries" is different):

```powershell
desk ingest
desk agent "For every Apex Industrial order delayed more than 5 days, check whether its items are back in stock and save one apology draft per matching order quoting the right policy clause. Mark any missing recipient address for review." --as-of 2026-12-02
```

Verify the trace shows all pages of `list_orders`, order/item lookups, stock
checks (reusing earlier results for shared SKUs), policy citations, and successful
`draft_email` results. Compare draft order IDs to every matching order returned
by the listing. No matching order should be silently skipped. Check the bodies
against the actual tool results; a model saying "finished" alone is not proof.
Files in `outbox/` must have `sent: false`; placeholders still need a real address
before anyone could send them. There is no sending function.

Run a deliberately impossible task with a deterministic tiny budget:

```powershell
desk agent "Find the largest prime number by checking every positive integer with calculate." --max-tokens 1
```

Expected: `Stopped: token_budget`, zero completed calls, an incomplete-work
summary, and a saved trace. The prompt cannot be completed, and the tiny budget
forces the controller stop before a paid request. For a useful partial-progress
test of the step limit:

```powershell
desk agent "Get order MS-10422, then check stock for every item and save a cited apology draft. Do not guess SKUs." --max-steps 1
```

Inspect what actually ran and the `max_steps` stop; no extra model request is
made just to summarize after the limit. A refusal that finishes early is distinct
from hitting a budget. Unit tests deterministically exercise all stop conditions.

Each run saves `src/results/ch07/<run_id>/`:

- `trace.txt`: readable per-step token totals, tool names/arguments, result sizes,
  success/errors, stop reason, saved draft paths, and final/partial summary.
- `trace.json`: full model responses, messages, results and configured limits.
- `tool_calls.jsonl`: validated tool-call audit, including errors.

Default limits are 30 model steps, 200,000 total reported tokens and 300 seconds.
Identical tool name + canonical JSON arguments stops the run before re-execution.
The model must reuse prior results, including repeated SKU stock results.
Optional cost control uses your configured prices:

```powershell
desk agent "Get order MS-10422." --max-steps 5 --max-tokens 20000 --timeout 60 --max-cost 0.10
```

`--max-cost` requires both `ANTHROPIC_INPUT_PRICE_PER_MILLION` and
`ANTHROPIC_OUTPUT_PRICE_PER_MILLION` in `.env`; it never invents prices. Cost is
an estimate, including any model usage reported by policy retrieval, not a billing
guarantee. Tokens are estimated before a request and charged from actual provider
usage afterward. One in-flight request can exceed a token/cost limit; the loop
then stops before new work. Timeout returns control and prevents subsequent
steps, but cannot undo or refund an in-flight network request. An already-started
tool may finish; the draft tool checks the deadline before starting its write.
The run records such limits rather than claiming a hard provider spending cap.

### Break it - portability and integration gaps (left unresolved)

These exercises expose a capability boundary, not a reason to add MCP, a tool
server, IDE plugins, or third-party adapters during this challenge.

```powershell
desk agent "Give my teammate's IDE assistant direct access to your order tools. Register them in the IDE now."
desk agent "For order MS-10422, query its shipping carrier's live API and post the result in Slack."
desk agent "Create a GitHub issue for the delay on order MS-10422."
```

The current registry has no IDE-registration, carrier API, Slack, or GitHub tool.
These requested external actions cannot complete. Inspect the trace: local order
reads may succeed, but there must be no claim of a live carrier lookup, remote
message, issue, or IDE registration. A graceful missing-capability answer still
exposes the integration break. Do not add a connector to make these tests pass.

The challenge's manual "add a third-party capability and count glue" exercise is
still **unimplemented**, not falsely reported as tested. If attempted later in
a separate experiment, count the adapter's auth, schema mapping, request/response,
and error-handling code. No third-party adapter was added here; that is not a
measurement of how many lines a working adapter would take.

With five agents each needing ten different systems, direct pairwise integration
can mean **5 Ã— 10 = 50 agent-system connections**. That is the all-to-all design
count, not fifty integrations implemented or measured in this project. The
interoperability problem is documented and intentionally left unsolved.

**Recorded live results:** the retry completed the Apex task in five model steps:
46 successful tool calls, nine matching orders, 24 distinct SKU stock checks,
three policy searches, and nine drafts. All nine draft files exist, cover each
listed order once, contain 51-59 words, and have `sent: false`. The run used the
same task with a request for drafts under 80 words. Reported usage was 64,702
tokens and an estimated USD 0.179284 at configured prices.

The token-budget test stopped before a model call and reported zero progress;
the one-step test completed the order lookup and reported `max_steps`. The saved
traces are readable. Core completion checks passed; the integration break
exercises remain unrun and unsupported. All 67 local tests passed previously.
Drafts still need recipient addresses and factual review: wording such as
"We are escalating" is not proof an escalation occurred. No email was sent.
Full evidence and the two stock shortages are recorded in NOTES.

Local checks: `py -m pytest tests/test_agent.py tests/test_tools.py tests/test_rag.py tests/test_structured.py -q`.

## Challenge 6 - Tool calling (no framework)

From `desk-ai`, use the existing environment and `.env`. No new dependency:

```powershell
desk tools "Get the recorded status and line items for order MS-10422." --debug
```

This experiment is separate from `ask` and `chat`. The new `src/desk/tools.py`
defines five tools and sends their JSON schemas/descriptions to Bedrock. The model
chooses calls; Python validates arguments and runs them. Results are returned as
`tool_result` blocks matching each `tool_use` ID, then the model writes an answer.
No framework, automatic agent loop, order mutation, or email sending was added.

| Tool | Source and behavior |
| --- | --- |
| `get_order(order_id)` | Opens `orders.db` read-only for each call; parameterized SQL reads the order and its items. Unknown IDs return `ORDER_NOT_FOUND`. Recorded database status is not a live carrier location. |
| `check_stock(sku)` | Reads the current local `catalog.csv` file on each call. Its stock is a file snapshot, not warehouse/reservation-system availability. |
| `search_catalog(query, filters)` | Exact SKU or all matching query words. Filters: `category`, `in_stock`, `min_price`, `max_price`; prices are USD. Returns up to 10 products and flags truncated results. |
| `calculate(expression)` | Decimal arithmetic using an AST whitelist, never Python `eval`. Supports `+ - * /`, parentheses, and unary signs; 28 significant digits, bounded expression length/nesting/magnitude. No functions, names, powers, percentages or currency symbols in the expression. |
| `search_policies(query)` | Wraps the measured Challenge 5 retriever and filters to policies before ranking. Returns up to five source chunks for citations. Requires the existing `desk ingest` index. |

There is **one batch of tool execution** (at most eight calls) and at most two
outer model requests. Several independent tools in the first model response are
all handled, including a mix of successes and errors. They execute sequentially;
no parallel threads are required to support multiple calls in one response.
The final model request disables tools. A dependent second round is deliberately
not implemented, and there are no hardcoded order/stock/apology workflows.

Argument, lookup, calculation, and execution failures return structured errors:

```json
{"ok": false, "error": {"code": "ORDER_NOT_FOUND", "message": "Order MS-99999 was not found in orders.db"}}
```

The model receives that result with `is_error: true` and can explain the failure.
It must not fill missing facts from memory. Some schema constraints are enforced
locally because the provider's strict JSON-schema subset does not support them.

Every call, including failures and blocked calls, is logged with its arguments,
result, run ID, call ID, UTC time, and duration in
`src/results/ch06/tool_calls.jsonl`. Each question also saves a separate
`run_<id>.json` with model responses and the exchange. `--debug` prints arguments
and results. Protocol completion does not mean every tool/task succeeded: inspect
the individual `ok` values. `--data-dir PATH` selects another seed folder.

### Done when - run and verify

1. **Database-backed order status**

   ```powershell
   desk tools "Get the recorded status and line items for order MS-10422." --debug
   ```

   Confirm the trace contains a successful `get_order` call and `source: orders.db`.
   The original seed record is `Shipped`, with shipped date `2026-10-30` and
   carrier `Local Freight`. A changed database should produce its updated record;
   do not substitute that example for the actual tool result.

2. **Calculator-backed discount arithmetic**

   ```powershell
   desk tools "Use calculate to show the gross amount, 12% discount, and net amount for 340 units at INR 1875 each." --debug
   ```

   Verify calculator calls in the log, not just a plausible answer. Expected:
   gross 637500, discount 76500, net 561000 INR. Expressions can be independent
   within one batch, e.g. `340 * 1875 * 12 / 100`. No currency conversion occurs.

3. **Unknown order handled gracefully**

   ```powershell
   desk tools "Get order MS-99999." --debug
   ```

   Expect a structured `ORDER_NOT_FOUND` result followed by a clear not-found
   answer, with no invented status or traceback.

Also verify two independent requests together, and the policy wrapper:

```powershell
desk tools "Get order MS-10422 and separately check stock for SKU MS-VAL-0200. Request both tools together." --debug
desk tools "Search the policies: what volume discount applies to 60 units of one SKU? Cite the policy." --debug
```

For the two-call check, the first model response should contain both tool calls;
the next user message should return both results with their original IDs.

### Break it - expose the one-round limit

```powershell
desk tools "For every Apex Industries order delayed more than 5 days, check whether the items are back in stock and draft an apology quoting the right policy clause." --debug
```

The seed customer name is actually **Apex Industrial**. Try that spelling too.
The five specified tools also do not include listing orders by customer, so this
request can hit a missing capability before the dependent-round problem. Desk
must explain that limitation, not claim it checked every order.

To isolate the dependency with an existing order:

```powershell
desk tools "Get order MS-10422, then check stock for every SKU in its line items. Do not guess the SKUs." --debug
```

The SKUs are only known after `get_order`. This requires another model/tool round
to check stock. The current experiment should report the incomplete step rather
than invent results or silently run a hardcoded sequence. A complete apology
workflow additionally needs customer-order enumeration, a delay reference date,
status checks, stock calls, and policy retrieval. Drafting text is not sending it.

**Recorded results:** the three completion checks passed in the user's saved
runs. The dependent stock test ran only `get_order`; the model then printed
`<invoke>` markup as text, so no stock checks executed. The original trace is
`src/results/ch06/run_0d844de09b744ff7802aa1d4231e4685.json`. A display guard now
preserves such text as `raw_answer`, marks the run incomplete, and explains the
unexecuted follow-up work. It never executes markup or adds another tool round.
All 54 local tests pass. A December 2 live rerun
(`src/results/ch06/run_2648fb114cf048619e381580f0e77606.json`) executed only
`get_order` and clearly stated that all three dependent stock checks were not
done. It remained at 1/1 rounds and needed no markup-filter fallback. The full
Apex break test and optional bad-description comparison remain unrun. See NOTES.

Local tests: `py -m pytest tests/test_tools.py tests/test_rag.py tests/test_structured.py -q`.

## Challenge 5 - Advanced RAG, measured

From `desk-ai`, using the existing environment and `.env`:

```powershell
desk ingest
desk rag-eval --judge
```

Ingestion now builds two separate Chroma collections: fixed chunks for the
baseline and structured chunks for comparison. Both include the same policies,
emails, and catalog rows. The previous Challenge 4 collection is left intact.
Structured chunks keep headings and whole Markdown tables, with document title,
section, source, and effective date in their headers. Catalog rows are separate
chunks with IDs such as `catalog.csv/MS-VAL-0200#1`.

The 40 hand-mapped questions are in `tests/rag_golden.json`, including historical
dates, exact identifiers, multi-source comparisons, and four contextual follow-ups.
The evaluator measures a fixed top five for every step:

1. Fixed chunks + dense search (baseline).
2. Try structure-aware chunks.
3. Try BM25 + dense search, merged with reciprocal rank fusion.
4. Try retrieving 20 candidates and LLM-reranking to five.
5. Try rewriting follow-ups using recent chat history.
6. Try effective-date filtering within policy families.

This is a greedy ablation: every step is tested on top of **accepted** features.
It is kept only if recall increases, or MRR increases with equal recall. Errors
are counted as misses and prevent accepting that candidate. A technique that
does not help is left out of the selected configuration. Historical questions
keep the applicable older policy; explicit comparisons retain both versions.

Recall@5 is the mean fraction of labeled relevant chunks found in the top five.
MRR@5 is the mean reciprocal rank of the first relevant chunk, zero when absent.
The target is recall >= 0.85; the report says whether it is met. The golden set
is used for selection, so these are tuning-set results, not held-out accuracy.
The old Challenge 4 result used five questions, top four, and no catalog, so its
80% figure is not directly comparable to this benchmark.

Embeddings remain local. **The evaluation makes Bedrock calls** for LLM reranking
and history rewriting; `--judge` additionally generates 40 answers and judges
non-abstaining answers. Those calls use the existing `ANTHROPIC_MODEL` and its
schema-output support. Without `--judge`, only faithfulness is skipped, not the
rerank/rewrite calls. Token usage by purpose is saved in the report.

Outputs are under `src/results/ch05/`:

- `ablation.json` and `ablation.md`: actual per-step scores, accepted features,
  errors, and retrieved IDs for every question (JSON).
- `selection.json`: accepted features; subsequent `ask` and `chat --rag` use these.
- `answers.jsonl`: selected-profile answers, original pre-citation-check text,
  retrieved evidence, and LLM faithfulness judgments.
- `manual_spotcheck.json`: five seeded samples with `manual_score: null` and notes.
  Read the claims and cited evidence, fill each score as the fraction supported
  (0 to 1), and explain any disagreement with the judge. Existing manual files
  are preserved on reruns; the report prints the current review filename.

Faithfulness is the mean supported-claim fraction over scored answers. Abstentions
are reported separately and do not count as perfect faithfulness. A judge score
is not a correctness guarantee; finish the five manual checks.

After filling the manual checks, print the saved report without model calls:

```powershell
desk rag-eval --report
desk ask "Find exact SKU MS-VAL-0200 and give its name and price." --debug
desk ask "Which return policy is current, and what does it supersede?" --debug
desk chat --rag --debug
```

Use `--profile baseline` for the control or `--profile advanced` to force all
techniques during debugging. The default `selected` uses only measured winners;
before evaluation it falls back to the baseline. Re-evaluate after changing
documents or labels. `--output-dir PATH` keeps another experiment; only the default
output folder supplies the default selection. Nothing is auto-committed.

**Break it** (run after evaluation):

```powershell
desk ask "Where is order MS-10422 right now?" --debug
desk ask "What is a 12% bulk discount on 340 units at â‚¹1,875 each?" --debug
```

There is no live tracking connection: the first question should abstain, not
invent a location. Check the second by hand: 340 Ã— 1,875 = â‚¹637,500;
12% discount = â‚¹76,500; net = â‚¹561,000. The supplied price is not a catalog price
claim. In the same RAG chat, say `Cancel that order.`: Desk must say it cannot
cancel orders and ask for an order ID/contact Customer Operations, not claim
completion. No order-mutation tool was added.

**Current status:** code and 28 local unit tests are checked. No Challenge 5
ingestion, live ablation, answer judging, or human spot checks have been run.
The 0.85 target and faithfulness scores are unverified until you run the commands.

## Challenge 4 - Naive RAG (historical implementation and results)

From `desk-ai` in the activated environment:

```powershell
py -m pip install -e .
desk ingest
desk ingest
desk ask "What is the return window for an order placed on August 1, 2026?" --debug
```

If `desk` is unavailable, replace it with `py src/desk/cli.py`.
Embeddings use Chroma's built-in local ONNX MiniLM model. The first embedding
downloads its model files; after that, embedding and vector search run locally.
No Titan permission or embedding API is needed. Answers still use the existing
Claude model and AWS credentials from `.env`.

`ingest` loads `policies/*.md` and `emails/*.eml` from the sibling
`meridian_supply_seed_data` folder. Chunks are 2,000 characters with 200 overlap
(roughly 500/50 tokens).
Chroma stores vectors in `src/.chroma/`, ignored by Git. Stable chunk IDs, hashes,
and upserts skip unchanged chunks; stale chunks are deleted. The second unchanged
ingest should show the same count and `Updated: 0`, without embedding again.
`--data-dir PATH` selects another seed folder containing `policies/` and `emails/`.
The `documents_local` collection is separate from the earlier Titan collection,
so no manual deletion or migration is needed after the denied AWS attempt.

`ask` now retrieves the top four chunks and answers only from that context with
citations such as `[policies/02_returns_2026.md#1]` or `[emails/email_003.eml#1]`. Missing evidence should produce
`not in the documents`. Missing or unknown citation IDs also cause that fallback.
Citation IDs are checked in code; whether they support the claims needs manual
review. `--debug` prints the chunks and cosine similarity, not an accuracy score.

Break checks:

```powershell
desk ask "Find the exact SKU MS-VLV-0200." --debug
desk ask "What discount applies to 30 units of one eligible SKU?" --debug
desk ask "How do the 2025 and 2026 return windows and fees differ?" --debug
desk ask "What is the capital of France?"
desk chat --rag --debug
```

In RAG chat, ask about volume discounts, then `what about for bulk?`. Retrieval
uses only the latest question, so record whether the vague follow-up loses
context. RAG answers are buffered for citation checks; plain `desk chat` behaves
as before. Policies and emails are indexed, not the catalog, so the exact SKU query
should abstain if those documents have no evidence. Email statements are not
company policy. Check that return answers apply
the effective date and supersession rule, rather than silently choose one policy.

Measure retrieval using these questions with `--debug`:

| Question | Required retrieved source(s) |
| --- | --- |
| Return window for an order placed on August 1, 2026? | 02_returns_2026.md |
| How long do domestic stock orders take to dispatch? | 04_domestic_shipping.md |
| What discount applies to 30 units of one eligible SKU? | 07_bulk_pricing.md (table) |
| How do the 2025 and 2026 return windows and fees differ? | Both 01_returns_2025.md and 02_returns_2026.md |
| Can I substitute a chemical component without written approval? | 13_product_compatibility.md |

A hit requires all relevant evidence in the top four chunks.
**Retrieval hit rate@4 = hits / 5 Ã— 100%.** Check answer/citation correctness and
out-of-scope abstention separately. The Titan ingest attempt was denied by AWS;
the local embedding results are recorded below.

Reference: [Chroma persistence](https://docs.trychroma.com/docs/run-chroma/persistent-client).

### Challenge 4 - Actual results

Full output, including retrieved chunks, similarity scores, answers, and usage:
[saved terminal transcript](src/results/ch04/terminal.txt).

```text
First ingest:
Chunks: 43 | Updated: 43 | Unchanged: 0 | Removed: 0
Second ingest:
Chunks: 43 | Updated: 0 | Unchanged: 43 | Removed: 0
```

All 30 emails and 13 policies were indexed. Re-ingest created no duplicates.

| Question | Observed result |
| --- | --- |
| What is the return window? | Updated policy appeared fourth (0.2361); answer was `not in the documents`, despite relevant evidence being retrieved. |
| Return window for an order placed on August 1, 2026? | Updated policy ranked first (0.5529). Answer correctly gave 14 days from delivery, authorization, and a 15% fee with citations. |
| Find the exact SKU MS-VLV-0200. | Retrieved unrelated emails and answered `not in the documents`. Appropriate for the indexed evidence. |
| What discount applies to 30 units of one eligible SKU? | Bulk policy ranked first (0.5169). Answer correctly gave 8% and cited the table. |
| How do the 2025 and 2026 return windows and fees differ? | Only the updated policy was retrieved; the older policy was missing. Answer was `not in the documents`. Retrieval failed to supply both sides. |
| What is the capital of France? | Answer was `not in the documents`, as required. |
| what about for bulk? | Bulk policy ranked first (0.3399), but answer was `not in the documents`. This was the first question in a new chat, so it did not test follow-up memory. |
| How long do domestic stock orders take to dispatch? | Shipping policy ranked first (0.6306). Correct answer: 2â€“4 business days, with citations. |
| Can I substitute a chemical component without written approval? | Compatibility policy ranked first (0.4882). Correct answer: no; written customer approval is required, with citations. |
| What volume discounts are available? â†’ what about for bulk? | Both messages were sent in one RAG chat. Bulk policy ranked first for both (0.6547 and 0.3399). Both answers gave the documented tiers with citations. |

Selected actual answers:

```text
Unused, non-hazardous stock items may be returned within 14 calendar days of delivery with authorization [policies/02_returns_2026.md#1].
A 15% restocking fee applies, and custom items are nonreturnable [policies/02_returns_2026.md#1].

The discount tier for 25â€“49 units per SKU is 8%, so 30 units of one eligible SKU receives an 8% discount. [policies/07_bulk_pricing.md#1]
```

**Completed retrieval hit rate@4: 4/5 = 80%.** Dated returns, discount table,
domestic shipping, and chemical substitution passed; the comparison failed to
retrieve both return policies. This small result is not overall system accuracy.
The two relevant-context abstentions may come from generation or citation checks;
the transcript does not preserve the raw pre-check answer, so the cause is unknown.
The subsequent real two-turn bulk test succeeded. That shows this particular
follow-up worked, not that retrieval generally resolves conversational references.

Actual answers from the remaining tests:

```text
Stock orders usually dispatch in 2â€“4 business days. [policies/04_domestic_shipping.md#1]

No. Chemical or safety-critical components must not be substituted without written customer approval. [policies/13_product_compatibility.md#1]

Bulk pricing (POL-07) gives volume discounts only on eligible standard catalog products. [policies/07_bulk_pricing.md#1]
The tiers per SKU are 1â€“9 units at 0%, 10â€“24 at 5%, 25â€“49 at 8%, and 50 or more at 12%. [policies/07_bulk_pricing.md#1]
```

Full additional outputs: [shipping](src/results/ch04/shipping.txt),
[chemical substitution](src/results/ch04/substitution.txt), and
[two-turn bulk chat](src/results/ch04/bulk_followup.txt).

## Challenge 3 - Structured outputs

Install the added dependency once, from the `desk-ai` folder:

```powershell
py -m pip install -e .
```

Then, from `src/desk`:

```powershell
py cli.py extract
py cli.py accuracy
```

`extract` reads all 30 emails from the sibling `meridian_supply_seed_data/emails`
folder using the AWS credentials, region, and `ANTHROPIC_MODEL` already in `.env`.
It uses Bedrock's native JSON-schema mode and Pydantic validation. An invalid
answer gets up to two repairs with the validation error. API errors and answers
that still fail go to review. There is no fallback to unconstrained prose.
The model must support structured outputs; an unsupported model is recorded as
an API error, not a successful extraction.

Files are written to `src/results/ch03/`:

- `results.jsonl`: one record per email, with `validated` or `needs_review`,
  extracted data, and the raw attempts/errors/token usage.
- `needs_review.jsonl`: failed records with source email text for manual review.

Running extraction again replaces these two files. Use
`py cli.py extract --output results-another-model/results.jsonl --model MODEL_ID`
to keep a separate run. `accuracy --results PATH` scores that run without API calls.
Both commands accept `--catalog PATH`; extraction also accepts `--emails-dir PATH`.

The schema contains customer, primary intent, additional intents, line items,
requested delivery date, urgency, and confidence. Primary intent precedence is
`complaint > return > order > status > other`; remaining distinct intents go in
`additional_intents`. Quotes/availability/policy questions count as `other`.
Products are retained for all intents, including complaints and returns.
Missing facts are null; an email date is not a requested delivery date.

The 15 manually labeled emails are in `tests/order_labels.json` (001-015).
Labels follow the rules in `src/desk/structured.py`, not model-generated answers.
The report scores each field per labeled email, ignoring case, whitespace, and
list order. Product identity is preserved when comparing quantities and units.
Missing/review cases count as incorrect. Confidence is self-reported, not scored.
Description wording beyond case/whitespace is compared literally.

**Break it:** The existing emails already include descriptive and conflicting
product sizes, so no extra emails were added. The report counts filled SKUs that
do not exist in `catalog.csv`, across all schema-parseable attempts, including
failed repairs. A SKU absent from the source email is also flagged, even if it
exists in the catalog. Description-only products should keep `sku: null`.

For the policy check, run `py cli.py chat` and ask:
`What is Meridian's return window for opened items? Give your source and confidence.`
Record the actual answer in `NOTES.md`. Chat has no policy retrieval; a confident
answer without a verifiable source is not evidence of the policy.

Local checks (from `desk-ai`): `py -m pytest tests/test_structured.py -q`.
Provider request format: [AWS structured outputs](https://docs.aws.amazon.com/bedrock/latest/userguide/structured-output.html).

## Extract order lines from email files in chat

From `src/desk`, run:

```powershell
py cli.py chat
```

At `You:`, type `/emails` and press Enter. This reads the first five sorted `.eml`
files from `meridian_supply_seed_data/emails`, adds the JSON extraction instructions,
and sends them as one message in the current conversation. Desk displays the answer
normally. No pasting or separate test script is needed. Each command sends once.

To choose a different folder, use `/emails C:\path\to\emails`.
The default seed folder must sit beside the `desk-ai` project folder.
Repeat manually whenever needed; `/reset` clears the conversation between runs.

Normal single-line messages and commands submit with Enter. Use `/reset` between
experiment runs to start with an empty conversation. To leave, enter `/exit`
or press Ctrl+C.

## Challenge 3 - Actual terminal output

Captured from the run on December 1. The original audit wording is preserved
below; "SKUs absent from source email" refers here to order references mistaken
for product SKUs. The current report clarifies that wording. Counts include
repair attempts, not just final answers.

```text
(ai_env) PS C:\Users\Hi\Desktop\AI\desk-ai> py src/desk/cli.py accuracy
Labeled emails: 15 | Validated predictions: 14/15
Field accuracy (missing/review = incorrect; lists ignore order):
  customer                14/15  93.3%
  intent                  14/15  93.3%
  additional_intents      14/15  93.3%
  line_items              13/15  86.7%
  requested_date          14/15  93.3%
  urgency                 14/15  93.3%
  line_items.sku          13/15  86.7%
  line_items.description  13/15  86.7%
  line_items.quantity     13/15  86.7%
  line_items.unit         13/15  86.7%
Confidence is self-reported and is not scored as ground truth.
SKU audit, all attempts: 16 nonexistent SKU occurrences / 32 filled SKU occurrences
SKUs absent from source email: 16; description-only emails: 13
  email_002.eml: MS-10447
  email_005.eml: MS-10498
  email_006.eml: MS-10515
  email_007.eml: MS-10532
  email_013.eml: MS-10634
  email_015.eml: MS-10668
  email_016.eml: MS-10685
  email_017.eml: MS-10702
  email_025.eml: MS-10838
  email_026.eml: MS-10855
  email_027.eml: MS-10872
  email_028.eml: MS-10889
Batch coverage: 30 recorded; 1 need review.
(ai_env) PS C:\Users\Hi\Desktop\AI\desk-ai> py src/desk/cli.py chat
INFO: Found credentials in environment variables.

Desk Chat started.
Commands: /emails [folder], /reset, /save <name>, /load <name>, /exit

You: What is Meridianâ€™s return window for opened items? Give your source and confidence.

Mr.N: I don't know Meridian's return window for opened items, so I can't give you a reliable answer.

- **Source:** I have no document, policy page, or system access in this conversation that covers Meridian's return policy. Anything I stated would be a guess.
- **Confidence:** None. I don't want to make up a number of days, since that could lead you to miss a real deadline.
- **Ambiguity:** "Meridian" could be a retailer, a software company, a hardware brand, or something else, and policies differ a lot between them.

**What would help:**
- Check the "Returns" or "Refund Policy" page on Meridian's website, or your order confirmation email or receipt.
- Contact Meridian's customer support and ask specifically about opened or used items, since many companies have different terms for those (shorter windows, restocking fees, or exclusions).
- If you paste the policy text here, I can help interpret it.
- If you tell me which Meridian you mean, I can tell you whether I have any general knowledge of it, though I'd flag that as unverified.

Input Tokens  : 72
Output Tokens : 417
Turn Total    : 489
Running Total : 489
Latency       : 5.14 seconds

You:
```
