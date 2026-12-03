# Challenge 11 - Test Commands

Durable refund workflow. All commands run from `C:\Users\Hi\Desktop\AI\desk-ai`.

## 0. Setup (once per terminal)

```powershell
cd C:\Users\Hi\Desktop\AI\desk-ai
..\ai_env\Scripts\Activate.ps1
desk workflow checks prepare
```

If `desk` is not on PATH, replace it with `..\ai_env\Scripts\python.exe -m desk.cli`.

`prepare` copies the data to `.harness/data` and adds the Challenge 11 fixtures.
After it runs there are 520 orders (500 USD originals, 2 CH10, 18 CH11).

---

## 1. DONE WHEN - Start above threshold, no effect yet

```powershell
Remove-Item .harness/ch11/manual.sqlite3* -Force -ErrorAction SilentlyContinue
Remove-Item .harness/ch11/manual_outbox -Recurse -Force -ErrorAction SilentlyContinue

$start = desk workflow start --order MS-99100 --amount 6000 --reason "damaged item on arrival" `
  --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
$start
$rid = ($start | Select-String 'run ([0-9a-f]{32})').Matches.Groups[1].Value

desk workflow status $rid --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
```

Expected: `status=awaiting_approval`, `next=await_approval`, `outcome=human`,
`refund=False`, zero refund ledger rows.

---

## 2. DONE WHEN - Edit amount, approve, effect uses edited amount

```powershell
desk workflow approve $rid --amount 2500 --note "manager reduced amount" `
  --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox

desk workflow status $rid --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
desk workflow timeline $rid --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
```

Expected: `status=completed`, `approved_amount=2500`, `recorded_refund=2500 INR`,
one `execute_refund` step, one refund event, matching ledger and customer notice.

Other decision paths:

```powershell
desk workflow edit   $rid --amount 2500 --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
desk workflow reject $rid --note "not eligible" --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
```

`reject` must stop before the effect (zero refund rows).

---

## 3. DONE WHEN - Kill the waiting worker, approve from a new process

Use two PowerShell terminals. Terminal A prints the real Python worker PID.

Terminal A:

```powershell
cd C:\Users\Hi\Desktop\AI\desk-ai
..\ai_env\Scripts\Activate.ps1
$start = desk workflow start --order MS-99101 --amount 6000 --reason "damaged item on arrival" `
  --db .harness/ch11/kill_manual.sqlite3 --outbox .harness/ch11/kill_manual_outbox
$start
$rid = ($start | Select-String 'run ([0-9a-f]{32})').Matches.Groups[1].Value
Write-Output "RUN_ID=$rid"
..\ai_env\Scripts\python.exe -m desk.cli workflow wait $rid --timeout 300 --poll 1 `
  --db .harness/ch11/kill_manual.sqlite3 --outbox .harness/ch11/kill_manual_outbox
```

Wait for `worker pid=NNNN waiting for run ...`. Then in Terminal B:

```powershell
cd C:\Users\Hi\Desktop\AI\desk-ai
..\ai_env\Scripts\Activate.ps1
$rid = 'PASTE_RUN_ID'
Stop-Process -Id NNNN -Force

desk workflow status $rid --db .harness/ch11/kill_manual.sqlite3 --outbox .harness/ch11/kill_manual_outbox
desk workflow approve $rid --note "worker restarted" --db .harness/ch11/kill_manual.sqlite3 --outbox .harness/ch11/kill_manual_outbox
desk workflow status $rid --db .harness/ch11/kill_manual.sqlite3 --outbox .harness/ch11/kill_manual_outbox
```

Expected: still `awaiting_approval` after the kill; after approval the run is
`completed` with exactly one refund row (refund executes once).

---

## 4. DONE WHEN - Crash, retry, idempotency, ordering

```powershell
desk workflow checks all
..\ai_env\Scripts\python.exe -m pytest tests -q
```

Expected: `PASS: 0 failure(s)` and `114 passed`.

Individual checks:

```powershell
desk workflow checks prepare
desk workflow checks ordering --runs 10
desk workflow checks same --runs 10
desk workflow checks edit
desk workflow checks deny
desk workflow checks reject
desk workflow checks currency
desk workflow checks crash
desk workflow checks retry
desk workflow checks failed
desk workflow checks timeline
```

Proves: 10/10 pause-then-complete with one refund, 10/10 identical step order,
edited amount `2500`, deny/reject/currency with zero refunds, crash-after-effect
and crash-after-step recovery, retry `(1 failed, 2 failed, 3 done)`, failed-resume.

---

## 5. DONE WHEN - Inspect saved artifacts

```powershell
Get-Content src/results/ch11/checks.txt
Get-Content src/results/ch11/timeline.txt
Get-Content src/results/ch11/sample_run.json
Get-Content src/results/ch11/sample_notification.json
Get-Content src/results/ch11/sample_ledger.json
Get-Content src/results/ch11/kill_resume.txt
```

Also list runs and sweep stale workers:

```powershell
desk workflow list  --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
desk workflow sweep --older-than 60 --db .harness/ch11/manual.sqlite3 --outbox .harness/ch11/manual_outbox
```

---

## 6. BREAK IT - the 500-order audit

This is the Break It scenario, not the durable refund workflow. It makes paid
model calls, so run it only when you are ready to spend tokens. The recorded
cheap run below cost about $0.21 and deliberately stopped before auditing all
500 orders. That is the finding, not a setup bug.

### 6a. Use the minimal MCP config first

The default `mcp_servers.json` also starts a filesystem server through `npx` on
Windows. That can take a long time to start and looks like a freeze. Use
`mcp_servers.audit.json`, which starts only the meridian order/policy server.

Also use `--context baseline` for a short audit. The default managed context
loads tool definitions lazily and can produce:

```text
CONTEXT_TOOL_ERROR: Tool not loaded: search_tools must load its definition first
```

### 6b. Cheap four-order probe (worked)

```powershell
$out = "src/results/ch11/break_audit_probe"
$sw = [Diagnostics.Stopwatch]::StartNew()
desk agent "Read orders MS-10422, MS-10423, MS-10424, and MS-10721. Compare each against catalog.csv, report pricing mismatches with exact order IDs and SKUs, and note any policy violation. Do not audit all 500 orders." `
  --output-dir $out --max-steps 8 --max-tokens 40000 --max-cost 0.10 --timeout 120 `
  --mcp-config mcp_servers.audit.json --context baseline --no-cache
$sw.Elapsed.TotalMinutes
```

Recorded result:

```text
Agent PID: 14216 | Run: 8ed32fdf38eb4fb48b424ef0c9db30bf | Context: baseline
STEP 1: tokens=3048 total=3048 estimated_cost_usd=0.007848
  meridian__get_order {"order_id": "MS-10422"} -> ok
  meridian__get_order {"order_id": "MS-10423"} -> ok
  meridian__get_order {"order_id": "MS-10424"} -> ok
  meridian__get_order {"order_id": "MS-10721"} -> ok
STEP 2: tokens=4983 total=8031 estimated_cost_usd=0.023726
STEP 3: tokens=14903 total=22934 estimated_cost_usd=0.072276
Trace: src/results/ch11/break_audit_probe/8ed32fdf38eb4fb48b424ef0c9db30bf/trace.txt
0.56311243 minutes
```

```text
stop reason         finished
model steps         3
tool calls          16
tokens used         22,934
estimated cost      $0.072
wall-clock time     0.56 minutes
```

Findings:

- No unit-price mismatch on the four orders.
- `MS-10422` / `MS-ELE-0205`, qty 11: possible missed 5% bulk discount
  (POL-07), about $444.10. Contract data was not available.
- `MS-10423` / `MS-PUM-0321`, qty 12: possible missed 5% bulk discount,
  about $359.06.
- `MS-10423` still Pending/unshipped, required 2026-05-20, about 197 days late.
- `MS-10721` still Confirmed/unshipped, required 2026-04-18, about 229 days late.
- `MS-10424` Return Requested; window could not be checked (no delivery date).
- No emails drafted, nothing changed.

### 6c. Cheap full 500-order run (the Break It evidence)

Do **not** wrap this in `Measure-Command` if you want live output.
`Measure-Command` discards the command's output and only returns the time.

```powershell
$out = "src/results/ch11/break_audit_cheap2"
$sw = [Diagnostics.Stopwatch]::StartNew()
desk agent "Audit all 500 orders in the seed database. Find pricing mismatches against the catalog and policy violations, and summarise by customer. Include the 3 earliest orders and the 300th order in detail, and cite exact order IDs. State clearly if you could not inspect every order." `
  --output-dir $out --max-steps 20 --max-tokens 100000 --max-cost 0.30 --timeout 300 `
  --mcp-config mcp_servers.audit.json --context baseline --no-cache
$sw.Elapsed.TotalMinutes
```

Recorded result:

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
STEP 5: tokens=12896 total=40739 estimated_cost_usd=0.104942
STEP 6: tokens=17236 total=57975 estimated_cost_usd=0.145662
STEP 7: tokens=22052 total=80027 estimated_cost_usd=0.212798
```

```text
stop reason         finished (the agent chose to answer; no budget stop)
model steps         7
tool calls          43
tokens used         80,027
estimated cost      $0.213
wall-clock time     0.87 minutes
orders fully checked 4 out of 500
```

Agent's own final answer:

```text
I did not audit all 500 orders, and the audit I did run is partial.

- No way to list or search orders. get_order needs an exact ID, and
  list_orders needs an exact customer name and returns only delayed orders.
- By probing IDs, I found the database appears to run MS-10422 to MS-10921.
  That is exactly 500 IDs.
- Probing every ID would take 500 order reads plus catalog lookups for every SKU.
- I have no per-customer totals for the full database, and I won't present the
  partial results as if they were complete.
- To finish the job, I need a list of the order IDs or customer names. With that,
  I can check the remaining orders in batches. That is roughly 496 order reads
  and the distinct SKU lookups.
```

It checked only `MS-10422`, `MS-10423`, `MS-10424`, and `MS-10721` in full.
It found the same two possible missed discounts and the same two very late
unshipped orders as the probe.

### 6d. Why this is the right Break It result

- It did not hit `--max-cost`, `--max-tokens`, or `--max-steps`; it used 80,027
  of 100,000 tokens and $0.213 of the $0.30 cap.
- It stopped because the tool surface has no "list all orders" capability. The
  agent had to guess IDs, and those failed guesses polluted its context.
- It could not produce a true customer summary or identify the true earliest
  orders by date without reading all 500.
- This is exactly the Challenge 12 motivation: one context, serial work, context
  pollution, and one prompt trying to be a pricing expert, policy expert, and
  writer at the same time.

The next challenge should split the audit into an orchestrator, parallel
order-batch workers, and pricing/policy/summary specialists, each with its own
context and budget. Then compare coverage, wall-clock time, tokens, dollars, and
finding quality on order 3 vs order 300 against this baseline.

### 6e. Evidence and full explanation

Evidence:

- `src/results/ch11/break_audit_probe/8ed32fdf38eb4fb48b424ef0c9db30bf/`
- `src/results/ch11/break_audit_cheap2/b227856b1cb041db8f5c6f6c790fc80e/`
- `mcp_servers.audit.json`

Beginner-friendly explanation:

- `../explanations/CHALLENGE_11_BREAK_IT_EXPLAINED.txt`

---

## Notes

- Default workflow DB: `.harness/ch11/workflows.sqlite3`; checks DB:
  `.harness/ch11/checks.sqlite3`.
- Default LLM is deterministic `--llm rule`; `--llm bedrock` is the paid path.
- Approvals only allow approve/reject; an edit may only reduce the requested amount.
- The refund is simulated: `simulated=true`, `money_sent=false`; the notification
  is an unsent JSON file (`sent=false`).
