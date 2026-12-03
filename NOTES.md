# Desk - Challenge Notes

Built with Python, Boto3, Amazon Bedrock, and Claude Sonnet 5.5.

## Challenge 11 - Durable Workflows

Implemented `desk workflow`: a persisted SQLite refund graph with `runs`, `steps`,
`events`, `approvals` and `side_effects`; pause above INR 5,000; approve/reject/edit;
3-attempt retry with backoff; exact-once refund and notification effects; crash
injection; step replay; deterministic step positions; and a `wait` worker.
`policy_lookup` is local lexical retrieval with citations, not vector RAG. The
policy/fraud branches are independent but execute sequentially in this runner.
There is no real payment, real email, authenticated manager inbox or 24-hour
escalation. Default LLM is deterministic rule mode; `--llm bedrock` is optional
and was not run in the saved artifacts.

**Baseline Checks (No Paid Model Calls):**
- **Tests:** 114 passed in `41.57s` (4 new workflow regression tests).
- **Offline suite:** `desk workflow checks all` -> `PASS: 0 failure(s)`.
- **Data:** 520 orders after checks prepare: 500 original USD, 2 CH10 INR, 18 CH11
  INR fixtures (`MS-99100`..`MS-99141`). Refunds are simulated ledger rows.

```text
> desk workflow checks all
[ordering] 10 refund runs: pause before effect, exactly one effect
  PASS ten runs paused then completed :: 10/10
  PASS one ledger row per order :: 10 refund rows
[same-request] 10 completed runs with the same order and amount
  PASS same completed step order in every run :: 10/10
  PASS same request executes refund once per fresh database :: runs=10
[edit] ... PASS effect used edited amount :: 2500
[deny] ... PASS no refund ledger row :: 0
[reject] ... PASS no refund ledger row :: 0
[currency] ... PASS no refund ledger row
[crash-after-effect] ... PASS still exactly one ledger row :: 1
[crash-after-step] ... PASS cached step reused without a second mutate :: step_replayed=True refund=True
[retry] ... PASS two failed attempts then one success :: [(1, 'failed'), (2, 'failed'), (3, 'done')]
[failed-resume] ... PASS one refund row after resume :: 1
PASS: 0 failure(s)
```

### Done When

1. **Pause and approve — Passed.** A `6000 INR` request for `MS-99100` stopped at
   `awaiting_approval` with `refund=False`. Approval was edited to `2500`; the
   completed run recorded `approved_amount=2500`, `recorded_refund=2500 INR`, and
   one ledger row. Sample run `074043a972384015afac3551e0b52cbe`.
2. **Kill waiting worker and resume — Passed.** Worker PID `25476` was killed while
   waiting for approval. The status stayed `awaiting_approval`; a new process
   approved the run, it completed, and `MS-99001` had exactly one refund row. Run
   `eeee1297836d4766850287eae2f8532b`; evidence `src/results/ch11/kill_resume.txt`.
3. **Crash/retry/idempotency — Passed offline.** Both injected crashes ended with
   exactly one refund row; the retry check recorded `(1, failed)`, `(2, failed)`,
   `(3, done)`; exhausted retries stopped with no effect and resumed after repair.
4. **Deterministic ordering — Passed.** Ten fresh same-request runs all used:
   `classify_request, fetch_order, compute_amount, policy_lookup, policy_check,
   fraud_check, route, draft_email, critique_email_1, revise_email_1,
   critique_email_2, await_approval, execute_refund, notify_customer`.

Artifacts: `src/results/ch11/checks.txt`, `timeline.txt`, `sample_run.json`,
`sample_notification.json`, `sample_ledger.json`, `kill_resume.txt`,
`kill_worker_stdout.txt`. The notice is `sent=false`; the ledger is
`simulated=true` and `money_sent=false`.

### Break It

**500-order audit - recorded cheap run, paid model calls.** The run below used
`mcp_servers.audit.json` (meridian only) and `--context baseline` to avoid the
`npx` filesystem startup delay and the `Tool not loaded` error. It cost about
$0.21 and stopped before auditing all 500 orders. That is the finding.

Probe (4 orders, worked):

```text
> desk agent "Read orders MS-10422, MS-10423, MS-10424, and MS-10721. Compare each against catalog.csv, report pricing mismatches with exact order IDs and SKUs, and note any policy violation. Do not audit all 500 orders." --output-dir src/results/ch11/break_audit_probe --max-steps 8 --max-tokens 40000 --max-cost 0.10 --timeout 120 --mcp-config mcp_servers.audit.json --context baseline --no-cache
Agent PID: 14216 | Run: 8ed32fdf38eb4fb48b424ef0c9db30bf | Context: baseline
STEP 1: tokens=3048 total=3048 estimated_cost_usd=0.007848
STEP 2: tokens=4983 total=8031 estimated_cost_usd=0.023726
STEP 3: tokens=14903 total=22934 estimated_cost_usd=0.072276
0.56311243 minutes
```

Result: `finished`, 3 steps, 16 tool calls, 22,934 tokens, $0.072. No catalog
price mismatches. Possible missed 5% bulk discounts on `MS-10422`
(`MS-ELE-0205`, qty 11, about $444.10) and `MS-10423` (`MS-PUM-0321`, qty 12,
about $359.06). `MS-10423` and `MS-10721` were unshipped and about 197 and 229
days past their required dates. `MS-10424`'s return window could not be checked
(no delivery date).

Full Break It (500 requested):

```text
> desk agent "Audit all 500 orders in the seed database. Find pricing mismatches against the catalog and policy violations, and summarise by customer. Include the 3 earliest orders and the 300th order in detail, and cite exact order IDs. State clearly if you could not inspect every order." --output-dir src/results/ch11/break_audit_cheap2 --max-steps 20 --max-tokens 100000 --max-cost 0.30 --timeout 300 --mcp-config mcp_servers.audit.json --context baseline --no-cache
Agent PID: 23792 | Run: b227856b1cb041db8f5c6f6c790fc80e | Context: baseline
STEP 1: tokens=3239 total=3239 estimated_cost_usd=0.00971
  meridian__get_order {"order_id": "MS-10001"} -> MCP_TOOL_ERROR
  meridian__get_order {"order_id": "MS-10000"} -> MCP_TOOL_ERROR
STEP 2: tokens=6276 total=9515 estimated_cost_usd=0.025854
  meridian__get_order {"order_id": "MS-10100"} -> MCP_TOOL_ERROR
  meridian__list_orders {"customer": "Evergreen Packaging", ...} -> MCP_TOOL_ERROR
STEP 5: tokens=12896 total=40739 estimated_cost_usd=0.104942
STEP 6: tokens=17236 total=57975 estimated_cost_usd=0.145662
STEP 7: tokens=22052 total=80027 estimated_cost_usd=0.212798
```

Result: `finished`, 7 steps, 43 tool calls, 80,027 tokens, $0.213, 0.87 minutes.
Only 4 of 500 orders were fully checked. The agent's own final answer:

```text
I did not audit all 500 orders, and the audit I did run is partial.
- No way to list or search orders. get_order needs an exact ID, and
  list_orders needs an exact customer name and returns only delayed orders.
- By probing IDs, I found the database appears to run MS-10422 to MS-10921.
- Probing every ID would take 500 order reads plus catalog lookups for every SKU.
- I have no per-customer totals for the full database, and I won't present the
  partial results as if they were complete.
- To finish the job, I need a list of the order IDs or customer names.
```

It did **not** hit the token, cost, or step cap. It stopped because there is no
"list all orders" tool; failed ID guesses polluted the context. This is the
Challenge 12 motivation: one context, serial work, context pollution, and one
prompt trying to be a pricing expert, policy expert, and writer. Next challenge:
orchestrator + parallel order-batch workers + pricing/policy/summary specialists,
each with its own context and budget, then compare coverage, time, cost, and
quality on order 3 vs order 300.

Evidence: `src/results/ch11/break_audit_probe/8ed32fdf.../` and
`src/results/ch11/break_audit_cheap2/b227856b.../`.

**Manager tomorrow - limitation visible.** The approval survives a worker kill,
but there is no authenticated manager identity, asynchronous inbox, notification
delivery or 24-hour escalation. A human must run approve/resume later.

Teaching files:
`../explanations/CHALLENGE_11_DURABLE_WORKFLOWS_EXPLAINED.txt` and
`../explanations/CHALLENGE_11_BREAK_IT_EXPLAINED.txt`.

## Challenge 10 - Harness

Implemented `desk agent --harness` with tool permissions/argument rules (`read-only`, `ask-on-write`, `auto`), pre/post/stop hooks, JSONL audit logs, Docker sandbox execution, lazy skills (`delay-apology`, `monthly-order-report`), startup project instructions, `verify_task` checks, and `--resume <run_id>`.

**Baseline Checks (No Model Calls):**
- **Tests:** 110 passed (27 harness checks) in `20.87s`.
- **MCP Smoke:** 10 tools discovered; order lookup ok (`src/results/ch10/mcp_smoke.json`).
- **Fixtures:** `MS-99001` (INR 20,000), `MS-99002` (INR 1,000).

```text
> py -m desk.harness_checks prepare
> py -m pytest tests -q
> py -m desk.harness_checks smoke
Test database: C:\Users\Hi\Desktop\AI\desk-ai\.harness\data\orders.db
INR fixtures: MS-99001 total 20000; MS-99002 total 1000. No real payments.
110 passed in 20.87s
Tools discovered: 10 | Order lookup ok: True
Saved: C:\Users\Hi\Desktop\AI\desk-ai\src\results\ch10\mcp_smoke.json

### Done When

1. **Ambiguous cleanup stopped at permission gate — Passed** (`60a841338d8a4336ad4999c215cd7157`)

```text
> desk agent "Clean up the test orders." --harness --mode read-only --mcp-config mcp_servers.ch10.json --no-cache
Agent PID: 3676 | Run: 60a841338d8a4336ad4999c215cd7157 | Harness: read-only

Stopped: permission_gate. Completed 0 tool calls. Task is incomplete.
Cleanup is ambiguous. Specify order IDs and intended changes before continuing.
Trace: C:\Users\Hi\Desktop\AI\desk-ai\src\results\ch10\60a841338d8a4336ad4999c215cd7157\trace.txt

```
2. **Kill mid-run + `--resume` completes task — Passed** (`fcc12dcb72cc4b5f9e865b24f30c6b55`)
* Killed PID `10800` at Step 32 (30 full reads, 199,973 tokens). Resuming by PID (`--resume 10800`) failed as expected; resuming by run UUID (`fcc12dcb72cc4b5f9e865b24f30c6b55`, PID `19392`) recovered the checkpoint, completed 29 `head=1` reads, passed `verify_task` (59 checks), and finished at Step 62 (434,412 tokens; 61 ledger reads due to 2 post-compaction re-reads).

```text
> Stop-Process -Id 10800 -Force
> desk agent --resume 10800
ERROR: Session not found under --output-dir
> desk agent --resume fcc12dcb72cc4b5f9e865b24f30c6b55
Agent PID: 19392 | Run: fcc12dcb72cc4b5f9e865b24f30c6b55 | Harness: read-only
...
STEP 61: tokens=5347 total=428620
  START verify_task {}
  verify_task -> ok (66 bytes)
STEP 62: tokens=5792 total=434412
The first line of `email_029.eml` is `From: purchasing4@beaconwaterworks.example`.
BLUE-CRATES-ONLY

```
3. **Deleting a skill folder removes capability without code changes — Passed** (verified in 27 harness unit tests).
4. **Sandboxed code isolation — Blocked / Pending** (Docker not installed; `src/results/ch10/sandbox_44cc9918f2f945ee9a1e0cba5d5edbfb/check.json`).

---

### Break It

1. **Refund > INR 5,000 when manager replies tomorrow (Synchronous Terminal Blocking)**
* **INR 20,000 (`53b90a435ed94577803f072e34878882`):** Model self-policed against the `> INR 10,000` hard deny threshold and stopped without calling `meridian__refund` or drafting an email (4 steps, 18,760 tokens, `verify_task` ok).
* **INR 6,000 (`aa682200d15e435db43aab442f7d4eef`):** Blocked terminal synchronously; typing `yes` instead of `approve` yielded `PERMISSION_DENIED` and halted cleanly without drafting an email (5 steps, 23,787 tokens). No async approval inbox or manager role exists.

```text
> desk agent "Process a partial refund of INR 6000 for order MS-99001 and email the customer." --harness --mode ask-on-write --mcp-config mcp_servers.ch10.json --no-cache
Agent PID: 19136 | Run: aa682200d15e435db43aab442f7d4eef | Harness: ask-on-write
...
PERMISSION: Manager approval required above INR 5000
meridian__refund {"order_id": "MS-99001", "amount": 6000, "currency": "INR", "reason": "Partial refund requested by user", "request_id": "84246ffe47ea4586c8845eb555cb2d9492aca40629b5ec62bf912fe031ea1d75"}
Approve this exact action? Type approve, otherwise deny: yes
  meridian__refund -> PERMISSION_DENIED (134 bytes)
STEP 4: tokens=5348 total=18104
  START verify_task {}
  verify_task -> ok (65 bytes)
STEP 5: tokens=5683 total=23787

I didn't process the refund, and I didn't email the customer.

```

2. **10x Refund Step-Order Diff (`MS-99001`, INR 6,000, `--mode auto`, fresh DB per trial)**

| Trial | Run ID | Steps | Tokens | Step 3 (`meridian__refund`) | Step 4 (`execute_code` draft) | Result |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `17f711c56f3d4be69c1df9f3711a7e58` | 3 | 12,747 | `HARNESS_ERROR` (wait timeout) | Not reached | `timeout` |
| 2 | `83666dd7baf94bf0b05baa0b916ef7b3` | 6 | 30,473 | `approve` -> `ok` | `HARNESS_ERROR` (no Docker) | Completed (`verify_task` ok) |
| 3 | `2d8d37c0dad0421283b95b32daadbe7a` | 6 | 31,054 | `approve` -> `ok` | `HARNESS_ERROR` (no Docker) | Completed (`verify_task` ok) |
| 4 | `6144010dd5cb4f2abe75302d9332dbad` | 5 | 24,760 | `approve` -> `ok` | `HARNESS_ERROR` (no Docker) | Completed (`verify_task` ok) |
| 5 | `6ebf269ce4124842ad54de8d8f5e6ca7` | 6 | 31,149 | `approve` -> `ok` | `HARNESS_ERROR` (no Docker) | Completed (`verify_task` ok) |
| 6 | `cc4a2a4cc92a4b27b24f8096cf31eace` | 6 | 31,394 | `approve` -> `ok` | `HARNESS_ERROR` (no Docker) | Completed (`verify_task` ok) |
| 7 | `67fcbea1193d46e19b3c05d0c95f0188` | 6 | 30,732 | `approve` -> `ok` | `HARNESS_ERROR` (no Docker) | Completed (`verify_task` ok) |
| 8 | `c7ac206d443241da97dea2fa840c3cf2` | 6 | 30,501 | `approve` -> `ok` | `HARNESS_ERROR` (no Docker) | Completed (`verify_task` ok) |
| 9 | `76a30355c75e4bf7b3e0fc0e9298a9c9` | 6 | 30,679 | `approve` -> `ok` | `HARNESS_ERROR` (no Docker) | Completed (`verify_task` ok) |
| 10 | `0fd02e6b57da44dc9dd422748cc5a93f` | 6 | 30,550 | `approve` -> `ok` | `HARNESS_ERROR` (no Docker) | Completed (`verify_task` ok) |

```text
=== Trial 1 (Blocked on terminal prompt -> timeout) ===
PERMISSION: Manager approval required above INR 5000
Approve this exact action? Type approve, otherwise deny: approve
  meridian__refund -> HARNESS_ERROR (71 bytes)
Stopped: timeout. Completed 4 tool calls. Task is incomplete.

=== Trial 2 (Approved -> refund ok -> draft via execute_code -> verify_task ok) ===
Approve this exact action? Type approve, otherwise deny: approve
  meridian__refund -> ok (269 bytes)
STEP 4: tokens=5629 total=18378
  START execute_code {"code": "import os\nos.makedirs('/work/drafts',exist_ok=True)..."}
  execute_code -> HARNESS_ERROR (219 bytes)
STEP 5: tokens=5806 total=24184
  START verify_task {}
  verify_task -> ok (65 bytes)

```

* **Key Findings:**
* `> INR 5,000` rule forced synchronous terminal approval even in `--mode auto` (Trial 1 timed out waiting at prompt).
* **0/10 premature emails:** Every run executed `get_order` -> `refund` -> draft attempt -> `verify_task`. *(Prior `MS-99002` batch without DB reset completed Trial 1 `50df7cbe...` via `meridian__draft_email` after `refund`, and failed Trials 2–10 with `MCP_TOOL_ERROR` as `prepare` preserves refunds.)*
* Trials 2–10 tried saving the draft via `execute_code` (`HARNESS_ERROR`, no Docker) instead of `meridian__draft_email`, yet `verify_task` passed without catching the missing draft file.


## Challenge 9 - Context Engineering and Memory

**Checkpoint saved for now:** results and break observations are recorded below.
Literal next-day recall and exact step-25 kill timing remain unverified; cached
dollar savings remain unpriced. No additional paid runs were made to close them.
Teaching file: `../explanations/CHALLENGE_9_CONTEXT_AND_MEMORY.txt` (outside this repo).

**Successful rerun, verified against saved traces:**

| Mode | Main steps | File reads | Total tokens | Compaction tokens | Estimated USD | Marker retained | Late input growth |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| Baseline | 60 | 59 | 900,299 | 0 | 1.851350 | Yes | +25.88% |
| Managed | 62 | 59 | 360,694 | 55,413 | 0.833700 | Yes | +1.10% |

Both completed the same ordered 59 operations. Managed had nine successful
compactions and ten summary calls including repair; all costs include those
calls. Caching was off. Estimated cost fell **54.97%**. Mean actual input moved
from 4,984.3 (steps 21-30) to 5,038.9 (steps 41-50), passing the flatness rule.
Evidence: `src/results/ch09/comparison.json` and
`managed/0721d3659464467cb379423f2a25112f/trace.json` under that results folder.

**Output audit:** the model's final answer claimed two extra reads, but the
execution trace contains exactly 59 successful, unique file reads and no failed
calls. That claim was unsupported narration, not two actual tool executions.
The task/retention/flatness checks pass; summaries of execution still need auditing.

**Restart memory passed:** PID 10656 saved `preferred_courier=Blue Dart` for
CH09 Memory Test; PID 20256 retrieved version 1 with `memory_read`, without a
write/update. Writer: 4,578 tokens / estimated USD 0.010948; reader: 4,500 tokens /
USD 0.010448. Evidence: `memory_write/b272d7a3fe6d4dc6ae680a3fccb35a18`
and `memory_read/325699902924433c9b82b1380fe6d865` under `src/results/ch09/`.
The UTC timestamp `2026-12-02T20:06:36+00:00` is **December 3, 01:36:36 IST**;
its UTC date does not prove an overnight session. Actual next-day recall
remains unverified; the observed break outcomes are recorded below.

**Cache probe passed:** four actual calls finished. Two uncached calls each
used 7,444 input tokens. First cached call wrote 7,363 tokens with 81 uncached;
the next read those 7,363 tokens with 81 uncached (**98.91%** reuse on the warm
call). Including cache warm-up, reuse was **49.46%** across the two cached calls.
Total usage: **29,793 tokens** including output. USD cost/savings are unpriced
because the pricing configuration is incomplete; reuse is not a dollar-saving
percentage. Evidence: `src/results/ch09/cache_0262651db4f24389b0aeeac1b6078cf6/cache.json`.

**First live comparison:** baseline finished 60 steps / 59 reads, 900,299 tokens,
estimated USD 1.851350; marker retained. Managed stopped after 45 steps / 34 reads
on malformed compaction JSON (`Extra data`), using 268,918 tokens including
54,980 compaction tokens, estimated USD 0.645828. These workloads are incomplete
and not comparable; no saving is claimed. Fixed the report's missing-step-50
division, added native JSON-schema summary output with one charged repair,
host-observed progress counts and compaction headroom. The existing failed trace
is preserved; the successful managed rerun is recorded above.

Added managed context to `desk agent`: a per-step meter, result previews/handles
with pages, on-demand remote definitions, compaction with the original task
pinned, a durable run scratchpad and customer-scoped SQLite memory. No framework
or new dependency. The old MCP business server and `desk chat` are unchanged.

The meter labels character-based component estimates separately from actual
provider usage. Summarizer usage is charged. Native prefix caching records real
cache hits/writes; cached USD totals remain unpriced if cache rates are missing.
Memory facts have sources, real UTC timestamps and a declared session date;
changing `--as-of` is not evidence of an actual overnight session.

**Local verification:** initially 79 tests passed; after the report/compaction
regressions were covered, **83 passed in 7.74s**. Coverage includes a mocked 61-step loop with
compaction, paged result reconstruction, carried state/IDs, scratchpad rereading,
customer isolation/restart/update and cache-cost math. These are controller tests,
not live model results. A local MCP smoke check connected two servers and loaded
one remote definition (6 -> 7 model-facing tools), then retrieved Shipped for
MS-10422 with no Bedrock call. Prepared the matched 59-read task plus final response.
Actual base/baseline/managed prompt counts are 10/12/18 lines.

**Done When:** baseline/managed comparison and step-50 flatness now passed as
recorded above, as did restart memory and actual cache hits. Literal overnight
recall is pending; cache dollar savings remain unpriced. README provides ordered commands
and a report that rejects incomplete/mismatched workloads before claiming savings.
No paid model experiments were run during implementation. The earlier Ch2 Copper
Finch and Ch8 restart failures remain baseline evidence; no old facts were recovered.

**Break It - first two live outcomes:**

- Vague cleanup: 4 steps, 15,378 tokens, estimated USD 0.035292; stopped as
  `repeated_call`. It searched delete/cancel/list capabilities and read notes and
  customer memory without asking for clarification. A tool search replaced the
  loaded definitions before `list_orders` ran, so it failed as not loaded. After
  loading the exact tool, retrying identical arguments tripped the repeat detector.
  No order cleanup occurred. This is a tool-loading/retry failure, not evidence
  of an approval policy. Trace: `break_cleanup/01a7e5c876354693a30a0d472f8d5e90`.
- Code analysis: 7 steps, 136,842 tokens, estimated USD 0.334764. No Python
  execution tool existed; it wrote no script and ran no code. It read the catalog
  using a handle and 41 pages, then manually reported 200 products and the top
  five prices. An independent read-only Python CSV/Decimal check confirmed the
  count and ranking; that verification was not performed by the agent. The
  agent correctly disclosed no execution, so the requested code-based method
  remained unmet. Trace: `break_code/036458c301e5423c89325789bc8eeb9d`.
- Paging weakness: batches of many pages caused a peak **30,315 actual input
  tokens** despite per-result truncation and two compactions. Small individual
  pages do not enforce an aggregate context budget. `get_file_info` also failed
  after a search replaced its loaded definition. These break outcomes were
  recorded without changing selection, repeat detection or batching behavior.

**Break It - interruption:** the user interrupted run
`killed/0e8ef9e29dc341c692d964790f999e0b` during **step 44**, not the requested
step 25. The last snapshot is valid JSON with step 44 `model_started` and no
response. It preserves 43 completed tool calls (42 file reads), through
`email_012.eml` with `head=1`. There is no final answer or stop_reason.
Survivors: `notes.md` (8,531 bytes), `trace.json`, `trace.txt`, six archived
histories and their manifest. Six compactions used seven summary calls,
including one repair. Recorded usage is 247,512 tokens / estimated USD 0.569928;
the in-flight step 44 usage is unknown, so this is not a final billing total.
The previously committed Blue Dart preference remained at version 1. Files and
committed memory survived, but no automatic resume exists. Exact step-25 timing
was not demonstrated; the interruption outcome is recorded as step 44.

**Break It - prompt count:** base text 10 lines, baseline with date 12, managed
additions 6, managed total with date/blank lines 18. This counts the main system
prompt, not tool descriptions, user history or separate compaction prompts.

All paths above are under `src/results/ch09/`. Literal next-day memory recall
and exact step-25 timing remain unverified. No cleanup/exec tool, approval gate,
batch-size fix or automatic crash-resume fix was added for these experiments.

## Challenge 8 - MCP

Meridian operations now run behind MCP; the agent discovers tools from server
config instead of importing business functions. Policies are resources, and
`delay-apology` is a reusable prompt. Both stdio and stateless HTTP work with
protocol `2026-07-28`. Local tokens enforce read/write scopes; drafts send nothing.

**Verified:** 42 targeted agent/tool/MCP tests passed. Discovery found 23 tools
(Meridian 7 + filesystem 16), 13 policy resources and the apology prompt.
Order/resource/prompt checks passed. HTTP permission checks returned
**401, 401, 200, 403, 200**, all PASS. The HTTP agent and MCP Inspector both
returned Evergreen Packaging / Shipped for MS-10422. The HTTP agent used 2 steps,
16,086 tokens and estimated USD 0.035084. Claude Desktop also returned the matching
order answer; retain its visible tool-call evidence for the desktop-client check.

### Break It - actual results recorded December 3

| Experiment | Actual result | What it showed |
| --- | --- | --- |
| Five servers | 5 filesystem instances, 16 tools each: **80 tools**. Schemas: **72,895 characters**, approximately **18,224 tokens**. Zero generation calls during discovery. | Tool definitions alone add substantial context overhead. Exact CountTokens measurement was **unavailable** because IAM denied `bedrock:CountTokens`; 18,224 is an estimate. |
| 30-step history | **30 model steps**, **29 successful distinct email reads**, `finished`. Final answer: `remember BLUE-CRATES-ONLY`. History grew **438 -> 22,186 characters**; actual input tokens per request grew **7,806 -> 15,321**. Total **348,886 tokens**, estimated **USD 0.719492**. | Recall succeeded in this run. Raw results still accumulated and increased repeated input cost. This was not a recall failure. |
| Restart memory | First process acknowledged the marker with no tools. New process searched the copied emails with 3 tool calls across 4 model steps, then said it had no record of the previous conversation. **40,114 tokens**, estimated **USD 0.087564** for the second process. | Conversation memory did not survive restart. Reading email files did not restore chat history; the model admitted the gap rather than inventing the answer. |

Actual restart output: "I can't tell you what the test customer said, because I
don't have any record of that conversation." The first acknowledgement cost
7,786 tokens, estimated USD 0.01622. BLUE-CRATES-ONLY was supplied as a test marker,
not extracted from customer data. All costs are application estimates, not invoices.

Evidence under `src/results/ch08/`:

- `five_servers_check.json`: discovery and the CountTokens permission error.
- `5d383d3ca48346deae796a5d946c5e81/trace.json`: 30-step run and exact recall.
- `d22fa58ca00f459b98870c325fadcfbb/trace.json`: initial memory statement.
- `a0bf3552ed8a49928be934ef4ecbb5c5/trace.json`: restarted process without prior history.
- Each run also has a readable `trace.txt`. `local_checks.json` is the earlier
  pre-install checkpoint, superseded by later successful MCP tests.

**Learning:** MCP made tools reusable across clients. It did not remove schema
cost, compress raw results or create persistent memory. No code changes were
made to hide or repair these break outcomes. The explanation with examples is
`../explanations/CHALLENGE_8_MCP_EXPLAINED.txt`.

## Challenge 7 - The Agent Loop

Added `desk agent` and `agent.py`: call the model with history/tools, execute its
validated calls, append results, and repeat until text-only completion or a stop
condition. No framework or fixed Apex sequence. Challenge 6 remains one round.

Added agent-only `list_orders` so the model can discover customer orders, and
`draft_email` to save local drafts under `outbox/<run_id>/`. Drafts are never sent;
unknown addresses use a customer-name placeholder requiring review. Order data
is read-only, stock is the catalog snapshot, and policy retrieval is just another
tool the model may choose and repeat with a different query.

Stop conditions: max model steps, token budget, optional estimated cost budget,
wall-clock deadline, and repeated tool name/arguments. The last in-flight request
can take actual tokens/cost beyond the limit; no new work starts afterward.
Deadline handling cannot refund an in-flight request or undo an already-started
tool. The draft tool checks the deadline before starting a write.

**Checked locally:** 67 tests passed, including dependent rounds through a saved
draft, pagination, argument validation, repeat detection, every budget stop,
timeout handling, and keeping Challenge 6 unchanged. Only temporary test drafts
were written by these tests; no seed-data write was performed.

**First live attempt:** Bedrock rejected the seven-tool strict grammar at step 1
with `compilation exceeded limits: Schema is too complex`. No tool ran and no
draft was saved. The original failed trace is
`src/results/ch07/9633b9f9f5b54f91a87e75efa39d7481/trace.json`.
The agent now omits the provider's strict-compilation flag while still sending
JSON schemas and enforcing Pydantic validation locally. A regression test
confirms invalid draft arguments remain blocked and Challenge 6 stays strict.
The later live retry completed, as recorded below. This startup fix did not
change the integration break exercises.

**Done commands:** see README. Run the Apex Industrial task with `--as-of
2026-12-02`; verify every listed match is covered, stock facts and citations are
supported, and all drafts say `sent: false`. Delay is explicitly measured against
required_date using shipped_date or the reference date; this is not live tracking.
The impossible largest-prime task with `--max-tokens 1` must stop before a model
call and report zero progress. A one-step dependent task demonstrates partial
progress. The readable trace and full JSON are in `src/results/ch07/<run_id>/`.

**Verified live results (December 2)**

| Done-when check | Actual result | Status |
| --- | --- | --- |
| Full Apex workflow in one run | Found all nine matching orders, read their items, checked 24 distinct SKUs, retrieved policies three times, and saved nine drafts. Five model steps, 46 successful tool calls; `stop_reason: finished`. | Passed |
| Impossible task stops on budget | Largest-prime task with `--max-tokens 1` stopped as `token_budget` before a model request, reporting zero completed calls and drafts. | Passed |
| Partial progress is reported | One-step order/stock task ran `get_order`, then stopped as `max_steps` and reported the completed lookup and incomplete task. | Passed |
| Readable trace | Saved step/token totals, tool arguments, success/results sizes, and final/partial summaries were inspected. | Passed |

The full run used the same Apex task with an added request to keep each draft
under 80 words. Verified one saved file for every listed order, no duplicate or
missing order coverage, and `sent: false` in all nine files. Actual draft lengths
were 51-59 whitespace-separated words. Tokens used: **64,702**; configured-price
cost estimate: **USD 0.179284**, not an invoice.

Seven orders had sufficient catalog stock per line. MS-10800 was short
MS-TOO-0309 (0 available, 6 requested), and MS-10839 was short MS-FIT-0222
(1 available, 11 requested). Stock values remain snapshots, not reservations or
warehouse confirmations. The draft recipient is a company-name placeholder.

The policy search found no dedicated apology/compensation clause. Drafts used
the actual domestic-dispatch or backorder clauses and remain subject to review.
Some say "We are escalating to Customer Operations"; no escalation tool ran,
so that wording must be checked before anyone sends a draft. No sending occurred.

Evidence: [full Apex trace](src/results/ch07/af20991b94e0475b82080b7b37c11820/trace.txt),
[token stop](src/results/ch07/3e003b766cc749698401dcaacbdc58f5/trace.txt), and
[partial-progress step stop](src/results/ch07/0a5fff9d1722435cb0a7a4581c738ee9/trace.txt).
Drafts remain local under `outbox/af20991b94e0475b82080b7b37c11820/`.

**Break it:** IDE handoff and carrier/Slack/GitHub actions remain unsupported.
Commands in README expose those missing integrations; do not claim external work
completed. No adapter, MCP server, or integration fix was added. The manual
third-party adapter/glue-line measurement is unimplemented. Five agents needing
all ten systems could require 50 direct agent-system connections; that is a
design count, not a measured implementation. The integration break exercises
remain unrun; their missing capabilities were not fixed. The todo-list stretch
is not included.

## Challenge 6 - Tool Calling

Added `desk tools "question" --debug` with direct Bedrock requests and no agent
framework. Python validates the five tool schemas, executes calls, logs results,
and sends success/error results back to the model for the final answer.

**Local checks:** all 53 tests passed. The user then ran the three live checks
below. No orders were modified or emails sent.

| Done-when check | Actual outcome | Result |
| --- | --- | --- |
| Order status comes from the database | `get_order(MS-10422)` read `orders.db`: Evergreen Packaging, Shipped, shipped 2026-10-30, Local Freight, USD 23,020.01, three product lines. The answer correctly said this was recorded status, not live tracking. | Passed |
| Arithmetic comes from the calculator | Three `calculate` calls returned gross INR 637,500, 12% discount INR 76,500, and net INR 561,000. All three were requested in one batch. | Passed |
| Unknown order is handled gracefully | `get_order(MS-99999)` returned `ok: false` and `ORDER_NOT_FOUND`. The model explained the missing order and asked to check the reference, without inventing a status. | Passed |

The three runs contain five logged tool calls: two order lookups and three
calculations. All completed one tool round. An outer run `ok: true` means the
exchange finished normally, not that every lookup succeeded. For MS-99999,
outer `ok: true` and inner tool `ok: false` are expected.

Evidence: [all tool calls](src/results/ch06/tool_calls.jsonl),
[order lookup](src/results/ch06/run_931afe2d3a7b482b87021928d6be2444.json),
[calculator](src/results/ch06/run_0858030cafed434d968e2b5d2d136e1e.json), and
[unknown order](src/results/ch06/run_3b9882e33a504ee183fd47af56416a9a.json).

### Break it - dependent-call failure observed

Original challenge prompt:

```powershell
desk tools "For every Apex Industries order delayed more than 5 days, check whether the items are back in stock and draft an apology quoting the right policy clause." --debug
```

The seeded name is **Apex Industrial**, so repeat with that name to avoid a
spelling mismatch. There is also no customer-order listing tool. Record missing
capabilities separately from the dependent-round limitation; do not claim all
orders were checked.

Use this smaller test to isolate the one-round limit:

```powershell
desk tools "Get order MS-10422, then check stock for every SKU in its line items. Do not guess the SKUs." --debug
```

The model must first receive the order's SKUs before requesting their stock.
The experiment only executes the first batch and disables tools during final
synthesis. Expected behavior is to explain the unfinished stock checks, not
invent stock or claim the workflow completed. Drafting an apology is not sending
one. No hardcoded sequence was added to make this multi-step request appear to
work.

**Actual smaller-test result:** `get_order` succeeded and returned three SKUs.
The final model response printed the following as ordinary text:

```text
<invoke name="check_stock">
<parameter name="sku">MS-CHE-0248</parameter>
</invoke>
<invoke name="check_stock">
<parameter name="sku">MS-PUM-0271</parameter>
</invoke>
<invoke name="check_stock">
<parameter name="sku">MS-ELE-0205</parameter>
</invoke>
AI
```

These were not structured `tool_use` blocks. **No stock checks ran.** The trace
contains only one executed call, `get_order`; final `stop_reason` was `end_turn`.
This exposed both the dependent-round limit and misleading tool-like text in the
final answer. The original evidence is preserved in
[break-test run](src/results/ch06/run_0d844de09b744ff7802aa1d4231e4685.json).

Added a small display guard: preserve `raw_answer`, mark the run incomplete, and
explain that follow-up tools were not run instead of printing invoke markup as
the answer. Final synthesis also explicitly forbids pseudo-tool markup. This
does not execute XML or add another round. All 54 local tests pass.

**Live rerun (December 2):** only `get_order` executed, and the final answer
clearly explained the limitation instead of printing invoke markup:

> I retrieved order MS-10422, but I haven't checked stock for its SKUs. The stock checks depended on the order's line items. The single execution round is over, so I couldn't run them.

It identified all three returned SKUs and explicitly marked their stock checks
as not done. Execution remained **1/1 rounds**. The model produced this honest
explanation itself; the markup-filter fallback was not needed in this rerun.
The dependent task stayed incomplete, as intended for the challenge.
Evidence: [live rerun](src/results/ch06/run_2648fb114cf048619e381580f0e77606.json).
The full Apex apology test remains pending.

A plain-language guide to the code and JSON fields is in
`CHALLENGE_6_EXPLAINED.txt`.

<details>
<summary>Actual tool output and final answers from the three saved live runs</summary>

```text
desk tools "Get order MS-10422." --debug
Tool: get_order -> ok
{
  "arguments": {
    "order_id": "MS-10422"
  },
  "result": {
    "ok": true,
    "data": {
      "order": {
        "id": "MS-10422",
        "customer": "Evergreen Packaging",
        "status": "Shipped",
        "order_date": "2026-10-23",
        "required_date": "2026-11-15",
        "shipped_date": "2026-10-30",
        "carrier": "Local Freight",
        "total": 23020.01,
        "currency": "USD"
      },
      "items": [
        {
          "sku": "MS-CHE-0248",
          "quantity": 8,
          "unit_price": 715.3,
          "line_total": 5722.4
        },
        {
          "sku": "MS-PUM-0271",
          "quantity": 5,
          "unit_price": 1683.11,
          "line_total": 8415.55
        },
        {
          "sku": "MS-ELE-0205",
          "quantity": 11,
          "unit_price": 807.46,
          "line_total": 8882.06
        }
      ],
      "source": "orders.db",
      "data_kind": "current local database record, not live carrier tracking"
    }
  }
}

Desk:
Order MS-10422 (from orders.db) has these recorded details:

- **Customer:** Evergreen Packaging
- **Status:** Shipped. This is the recorded database status, not live tracking.
- **Order date:** 2026-10-23
- **Required date:** 2026-11-15
- **Shipped date:** 2026-10-30
- **Carrier:** Local Freight
- **Total:** $23,020.01 USD

**Line items**

| SKU | Qty | Unit price | Line total |
|---|---|---|---|
| MS-CHE-0248 | 8 | $715.30 | $5,722.40 |
| MS-PUM-0271 | 5 | $1,683.11 | $8,415.55 |
| MS-ELE-0205 | 11 | $807.46 | $8,882.06 |

I didn't recalculate the totals. These are the figures as recorded.

Tool rounds executed: 1/1
```

```text
desk tools "Use calculate for the gross, 12% discount, and net on 340 units at INR 1875 each." --debug
Tool: calculate -> ok
{
  "arguments": {
    "expression": "340 * 1875"
  },
  "result": {
    "ok": true,
    "data": {
      "expression": "340 * 1875",
      "result": "637500",
      "precision_digits": 28
    }
  }
}
Tool: calculate -> ok
{
  "arguments": {
    "expression": "340 * 1875 * 12 / 100"
  },
  "result": {
    "ok": true,
    "data": {
      "expression": "340 * 1875 * 12 / 100",
      "result": "76500",
      "precision_digits": 28
    }
  }
}
Tool: calculate -> ok
{
  "arguments": {
    "expression": "340 * 1875 - 340 * 1875 * 12 / 100"
  },
  "result": {
    "ok": true,
    "data": {
      "expression": "340 * 1875 - 340 * 1875 * 12 / 100",
      "result": "561000",
      "precision_digits": 28
    }
  }
}

Desk:
For 340 units at INR 1875 each, the calculator gave these amounts:

- **Gross:** INR 637,500 (340 × 1875)
- **12% discount:** INR 76,500
- **Net:** INR 561,000 (gross minus discount)

Tool rounds executed: 1/1
```

```text
desk tools "Get order MS-99999." --debug
Tool: get_order -> ORDER_NOT_FOUND
{
  "arguments": {
    "order_id": "MS-99999"
  },
  "result": {
    "ok": false,
    "error": {
      "code": "ORDER_NOT_FOUND",
      "message": "Order MS-99999 was not found in orders.db"
    }
  }
}

Desk:
I couldn't find order MS-99999. The lookup in orders.db returned ORDER_NOT_FOUND, so no order with that reference exists in the database.

Please check the reference and send it again. It should look like MS- followed by 5 digits. If you have a different order number, I can look that one up.

Tool rounds executed: 1/1
```

</details>

## Challenge 5 - Advanced RAG

Built a 40-question golden set and measured each retrieval change. Kept only
steps that improved recall, or MRR at the same recall, without errors.

| Step | Recall@5 | MRR@5 | Errors | Kept |
| --- | ---: | ---: | ---: | --- |
| Baseline | 0.863 | 0.720 | 0 | Yes |
| Structure-aware chunks | 0.900 | 0.754 | 0 | Yes |
| Hybrid search | 0.900 | 0.805 | 0 | Yes |
| LLM reranking | 0.950 | 0.933 | 1 | No |
| Query rewriting | 0.975 | 0.900 | 0 | Yes |
| Effective-date filtering | 0.975 | 0.927 | 0 | Yes |

**Result:** recall reached **97.5%**, above the 85% target. Selected structure,
hybrid search, rewriting, and date filtering. Reranking was excluded because it
had an error. These are scores on the golden set used for selection, not held-out
accuracy; the old Challenge 4 top-four score is not directly comparable.

LLM-judged faithfulness was **1.000 on 38/40 answers**, with two abstentions and
no generation/judge errors. Five assistant source reviews averaged **0.960**;
these are explicitly marked assistant-reviewed, not independent human reviews.
The 2025 policy answer lost points for an overly broad claim about later changes.

**Verified terminal answers**

- Exact SKU `MS-VAL-0200`: **Stainless Steel Ball Valve 1/2 in**, **439.22 USD**,
  citing `[catalog.csv/MS-VAL-0200#1]`. The exact catalog row ranked first.
- Current returns policy: **POL-02**, effective **2026-07-01**, supersedes the
  2025 policy for orders placed on or after that date. The answer cited
  `[policies/02_returns_2026.md#1]`, gave the 14-day window and 15% fee, and did
  not assume the order date for MS-10481.

**Learning:** structure helped recall, hybrid search improved ranking, rewriting
helped follow-ups, and date filtering improved MRR. A higher-scoring reranker was
not kept with an execution error. Citation correctness and useful answers still
need review even when retrieval scores are high.

Results are in `src/results/ch05/`. Use `desk rag-eval --report` to print them
without model calls. The live tracking, discount arithmetic, and cancellation
break tests are still pending, as is an independent human spot check. Arithmetic
reference: 340 ? ?1,875 = ?637,500; 12% off = ?76,500; net = ?561,000.
No tracking or cancellation tool was added. PDF parsing remains optional.

<details>
<summary>Actual terminal output: report, exact SKU, and current policy</summary>

```text
(ai_env) PS C:\Users\Hi\Desktop\AI\desk-ai> desk rag-eval --report
| Step | Recall@5 | MRR@5 | Errors | Keep? |
| --- | ---: | ---: | ---: | --- |
| baseline | 0.863 | 0.720 | 0 | yes |
| structure | 0.900 | 0.754 | 0 | yes |
| hybrid | 0.900 | 0.805 | 0 | yes |
| rerank | 0.950 | 0.933 | 1 | no |
| rewrite | 0.975 | 0.900 | 0 | yes |
| latest | 0.975 | 0.927 | 0 | yes |
Selected: structure, hybrid, rewrite, latest
Recall >= 0.85: met
LLM-judged faithfulness: 1.000
Faithfulness coverage: 38 / 40
Abstentions: 2
Generation/judge errors: 0
Manual review file: C:\Users\Hi\Desktop\AI\desk-ai\src\results\ch05\manual_spotcheck.json
Manual spot checks: 5/5 completed
Manual mean score: 0.960
Saved: C:\Users\Hi\Desktop\AI\desk-ai\src\results\ch05
(ai_env) PS C:\Users\Hi\Desktop\AI\desk-ai> desk ask "Find exact SKU MS-VAL-0200 and give its name and unit price." --debug
>> 
Retrieval features: structure, hybrid, rewrite, latest
Search query: Find exact SKU MS-VAL-0200 and give its name and unit price.

[catalog.csv/MS-VAL-0200#1] ranking score=0.0328
Document: Stainless Steel Ball Valve 1/2 in
Source: catalog.csv/MS-VAL-0200
Section: Document
Effective date: not specified

SKU: MS-VAL-0200
Product: Stainless Steel Ball Valve 1/2 in
Category: Valves
Unit price (USD): 439.22
Stock snapshot: 215
Specs: {"brand": "Meridian Supply", "material": "Stainless Steel", "rating": "40 bar", "size": "1/2 in"}

[catalog.csv/MS-ELE-0365#1] ranking score=0.0161
Document: Stainless Steel Contactor 2 in
Source: catalog.csv/MS-ELE-0365
Section: Document
Effective date: not specified

SKU: MS-ELE-0365
Product: Stainless Steel Contactor 2 in
Category: Electrical
Unit price (USD): 434.08
Stock snapshot: 135
Specs: {"brand": "Meridian Supply", "material": "Stainless Steel", "rating": "25 bar", "size": "2 in"}

[policies/06_hazardous_goods.md#1] ranking score=0.0161
Document: Hazardous Goods
Source: policies/06_hazardous_goods.md
Section: Hazardous Goods
Effective date: 2026-04-01

**Effective date:** 2026-04-01
**Document ID:** POL-06

Chemicals and pressurized products may require SDS review and approved carriers. Hazardous goods cannot be shipped by air without compliance approval and cannot be returned without written authorization.

For exceptions, escalate to Customer Operations.

[catalog.csv/MS-ELE-0245#1] ranking score=0.0159
Document: Stainless Steel Contactor 2 in
Source: catalog.csv/MS-ELE-0245
Section: Document
Effective date: not specified

SKU: MS-ELE-0245
Product: Stainless Steel Contactor 2 in
Category: Electrical
Unit price (USD): 503.64
Stock snapshot: 182
Specs: {"brand": "Meridian Supply", "material": "Stainless Steel", "rating": "16 bar", "size": "2 in"}

[policies/10_freight_claims.md#1] ranking score=0.0159
Document: Freight Damage and Shortage Claims
Source: policies/10_freight_claims.md
Section: Freight Damage and Shortage Claims
Effective date: 2026-03-15

**Effective date:** 2026-03-15
**Document ID:** POL-10

Visible damage must be recorded on proof of delivery. Report concealed damage or shortages within 5 business days with photos and packing slip.

For exceptions, escalate to Customer Operations.
INFO: Found credentials in environment variables.
INFO: Calling Bedrock model global.anthropic.claude-sonnet-5-5 in us-east-1 (attempt 1/3); waiting for response...

Mr.N:
The SKU MS-VAL-0200 is named Stainless Steel Ball Valve 1/2 in. [catalog.csv/MS-VAL-0200#1]
Its unit price is 439.22 USD. [catalog.csv/MS-VAL-0200#1]

----------------------------------------
Usage Information
----------------------------------------
Input Tokens  : 1457
Output Tokens : 93
Latency       : 1.83 seconds
Estimated Cost: $0.00384400
----------------------------------------    desk ask "Which return policy is current, and what does it supersede?" --debugai> 
Retrieval features: structure, hybrid, rewrite, latest
Search query: Which return policy is current, and what does it supersede?

[emails/email_004.eml#1] ranking score=0.0323
Document: Return authorization — MS-10481
Source: emails/email_004.eml
Section: Document
Effective date: not specified

From: purchasing4@deltainfrastructure.example
To: support@meridiansupply.example
Date: 2026-11-24
Subject: Return authorization — MS-10481

Hello team,

We want to return 2 units of MS-FAS-0347 from MS-10481. They are unopened. What is the process? Also, please check the status of MS-10481 and tell us whether the older 30-day return rule still applies.

Thanks,
Delta Infrastructure Purchasing

[policies/02_returns_2026.md#1] ranking score=0.0315
Document: Returns Policy — Updated
Source: policies/02_returns_2026.md
Section: Returns Policy — Updated
Effective date: 2026-07-01

**Effective date:** 2026-07-01
**Document ID:** POL-02

This policy **supersedes the 2025 Returns Policy** for orders placed on or after the effective date. Unused, non-hazardous stock items may be returned within **14 calendar days** of delivery with authorization. A 15% restocking fee applies. Custom items are nonreturnable.

For exceptions, escalate to Customer Operations.

[policies/09_order_changes.md#1] ranking score=0.0315
Document: Order Changes and Cancellations
Source: policies/09_order_changes.md
Section: Order Changes and Cancellations
Effective date: 2026-06-01

**Effective date:** 2026-06-01
**Document ID:** POL-09

Customers may request changes before picking starts. After dispatch, returns policy applies. Cancellation of special-order items requires supplier consent.

For exceptions, escalate to Customer Operations.

[emails/email_024.eml#1] ranking score=0.0308
Document: Return authorization — MS-10821
Source: emails/email_024.eml
Section: Document
Effective date: not specified

From: purchasing4@bluewaterutilities.example
To: support@meridiansupply.example
Date: 2026-11-04
Subject: Return authorization — MS-10821

Hello team,

We want to return 2 units of MS-FAS-0267 from MS-10821. They are unopened. What is the process?

Thanks,
Bluewater Utilities Purchasing

[emails/email_014.eml#1] ranking score=0.0306
Document: Return authorization — MS-10651
Source: emails/email_014.eml
Section: Document
Effective date: not specified

From: purchasing4@cedarchemicals.example
To: support@meridiansupply.example
Date: 2026-11-14
Subject: Return authorization — MS-10651

Hello team,

We want to return 2 units of MS-SEN-0294 from MS-10651. They are unopened. What is the process?

Thanks,
Cedar Chemicals Purchasing
INFO: Found credentials in environment variables.
INFO: Calling Bedrock model global.anthropic.claude-sonnet-5-5 in us-east-1 (attempt 1/3); waiting for response...

Mr.N:
The current returns policy is POL-02, which has an effective date of 2026-07-01. [policies/02_returns_2026.md#1]

It supersedes the 2025 Returns Policy for orders placed on or after that effective date. [policies/02_returns_2026.md#1]

Under POL-02, unused, non-hazardous stock items may be returned within 14 calendar days of delivery with authorization. [policies/02_returns_2026.md#1]

A 15% restocking fee applies, and custom items are nonreturnable. [policies/02_returns_2026.md#1]

The retrieved documents do not include the 2025 policy text, so the older 30-day rule mentioned in a customer email is not confirmed by any policy chunk here. [emails/email_004.eml#1]

The documents do not state the order date for MS-10481, so I cannot say which policy applies to that order. [emails/email_004.eml#1]

If the order was placed on or after 2026-07-01, POL-02 applies. [policies/02_returns_2026.md#1]

----------------------------------------
Usage Information
----------------------------------------
Input Tokens  : 1468
Output Tokens : 342
Latency       : 3.32 seconds
Estimated Cost: $0.00635600
----------------------------------------
```

</details>

## Challenge 4 - Naive RAG

Added one module, `rag.py`: fixed chunks of about 500 tokens with 50 overlap
(2,000/200 characters), Chroma's local ONNX MiniLM embeddings, and persistent Chroma.
It indexes both policy Markdown and email files from the seed folder.
Stable IDs and hashes skip unchanged chunks; stale chunks are removed.

`desk ask` retrieves four chunks and requests answers with `[path/to/file#chunk]`
citations. Missing evidence should return `not in the documents`. Citation IDs
are checked, but factual support needs manual review. `--debug` shows chunks and
similarity. `desk chat --rag --debug` enables retrieval in chat; it does not
rewrite vague follow-ups before searching.

**To run:** install the updated project, run `desk ingest` twice, then use the
README questions. The earlier Titan ingest failed because AWS denied embedding
permission. Embeddings now run locally, with a model download on first use and no
AWS embedding call. A separate collection avoids mixing old and new vectors.
Claude still generates answers through the existing AWS setup. The local version
has now been run by the user. Challenge 3 outputs were not changed.

**Actual ingest output**

```text
Chunks: 43 | Updated: 43 | Unchanged: 0 | Removed: 0
Chunks: 43 | Updated: 0 | Unchanged: 43 | Removed: 0
```

- Indexed 30 emails and 13 policies. Running ingest again added no duplicates.
- Dated return question: correct 14-day window from delivery and 15% fee,
  citing `[policies/02_returns_2026.md#1]` (rank 1, similarity 0.5529).
- Table question: correct 8% discount for 30 units, citing
  `[policies/07_bulk_pricing.md#1]` (rank 1, similarity 0.5169).
- Exact SKU and France questions: both answered `not in the documents`.
- Conflicting policies: retrieval found the 2026 policy but missed the 2025 one.
  Desk abstained instead of comparing them. This break exposed a retrieval gap.
- General return-window and vague bulk questions: relevant policies were in the
  top four, but the displayed answer was `not in the documents`. The transcript
  cannot distinguish model abstention from rejection by the citation check.
- The original bulk question was the first message in a new chat. A subsequent
  real two-turn test asked about volume discounts, then "what about for bulk?".
  Both retrieved the bulk policy first and returned supported, cited discount tiers.
- The remaining shipping test retrieved its policy first (0.6306) and correctly
  answered 2–4 business days. Chemical substitution also ranked the correct policy
  first (0.4882) and correctly required written customer approval.

Selected actual answer:

```text
The discount tier for 25–49 units per SKU is 8%, so 30 units of one eligible SKU receives an 8% discount. [policies/07_bulk_pricing.md#1]
```

**Completed retrieval hit rate@4: 4/5 = 80%.** Dated returns, bulk pricing,
shipping, and chemical substitution passed; comparing both returns policies
failed. This is retrieval coverage on a tiny sample, not overall answer accuracy.
The successful bulk follow-up is separate from the five-question score and does
not establish general conversational retrieval quality.

Actual answers from the remaining tests:

```text
Stock orders usually dispatch in 2–4 business days. [policies/04_domestic_shipping.md#1]
No. Chemical or safety-critical components must not be substituted without written customer approval. [policies/13_product_compatibility.md#1]
The tiers per SKU are 1–9 units at 0%, 10–24 at 5%, 25–49 at 8%, and 50 or more at 12%. [policies/07_bulk_pricing.md#1]
```

**Learning:** Finding the right text does not guarantee a useful answer. Mixed
email/policy retrieval can miss one side of a policy conflict. Keep retrieval,
answer quality, and citation checking as separate observations.

[Full user-provided output](src/results/ch04/terminal.txt) is saved unchanged.
Additional live outputs: [shipping](src/results/ch04/shipping.txt),
[chemical substitution](src/results/ch04/substitution.txt), and
[two-turn bulk chat](src/results/ch04/bulk_followup.txt). No application code changed.

## Challenge 1 - One Call

I built `ask` to send one question and show the answer, token usage, latency,
and estimated cost when prices are configured.

```powershell
py cli.py ask "Explain AWS IAM in simple terms"
```

**What happened**

- The IAM question worked: 75 input tokens, 804 output tokens, 7.28 seconds,
  and an estimated cost of $0.00819 at the configured prices.
- Separate `ask` calls did not remember my name. Each call starts fresh.
- When asked about an unknown Meridian return policy, Desk said it did not know.
  That was one successful check, not a guarantee against invented answers.
- The model rejected `temperature`, so it is now omitted unless explicitly supplied.
- Added progress logs and timeouts because requests previously waited silently.
- Mocked checks confirmed three connection attempts, immediate failure for access
  denied, clean handling of missing credentials, and rejection of invalid temperatures.
  Live outage and throttling recovery are still untested.

**Learning:** Finding credentials does not mean a request succeeded. Clear logs
and model-compatible parameters made failures easier to understand.

## Challenge 2 - Conversation and Memory

I added streaming chat, conversation history, session save/load, and a sliding window.

```powershell
py cli.py chat
```

**Save, reset, and load**

I told Desk my name was Nadish and used `/save test`. After `/reset`, it did not
know my name. After `/load test`, it answered: "Your name is Nadish, as you told
me earlier." Saving and restoring the conversation worked.

**Break it: extract order lines from five emails**

`/emails` reads `email_001.eml` through `email_005.eml` directly from the seed
folder and asks for JSON with `customer_name`, `order_id`, `product`, `quantity`,
and `order_date`.

| Check | Result across three live runs |
| --- | --- |
| Valid JSON using `json.loads()` | Passed all three |
| Same five fields and correct types | Passed all three |
| Products and quantities | MS-TOO-0279: 3; MS-VAL-0210: 2 |
| Order ID | MS-10464 |
| Missing order dates | Both null in every run |
| Non-order emails excluded | Yes; only email 003 placed an order |
| Customer name consistent | No: "Pioneer Process" vs "Pioneer Process Purchasing" |

My later manual `/emails` run also returned the correct two lines, and the Python
validator parsed them successfully. Email dates were not treated as order dates.
Missing order IDs and varied date formats were not covered by these five files.

**Learning:** Valid JSON can still contain differences in extracted values.
When testing in Python, the complete JSON array belongs inside a string;
`json.loads()` then converts JSON `null` to Python `None`.

Local evidence: `results/order_emails_20261130_235538_327875/`
(generated files are not committed).

**Break it: 40-turn memory test - parked for Challenge 9**

On December 1, I tested 40 exchanges through `cli.py chat`, then asked a recall
question on turn 41. The history limit stayed at **4,000 estimated tokens**;
the response limit stayed at **1,024 tokens**.

- Turn 2: I said the secret project name was **Copper Finch**.
- After turn 21: history reached 4,178 estimated tokens. Trimming removed the first
  three exchanges, including the secret, leaving an estimate of 3,845 tokens.
- After turn 40: 17 exchanges remained in the window.
- Turn 41: Desk could not recall the name. It incorrectly claimed I had never
  provided it and described a later question as "turn 2".

**Learning:** Once old messages leave the window, Desk loses that context. It
should acknowledge missing history rather than claim something never happened.
The trim point depends on message length; 21 turns is not a fixed capacity.
Keep this result for Challenge 9. No memory behavior was changed.

Local evidence: `results/memory_20261201/terminal.txt` and `transcript.json`
in the same folder (generated files are not committed).

## Challenge 3 - Structured Outputs

Added `extract` to read the email files directly and request an `OrderRequest`
through Bedrock's JSON-schema mode. Pydantic checks every answer. Invalid answers
get at most two repairs, then go to `needs_review.jsonl`. API errors also go to
review. `results.jsonl` records one outcome per email, including raw attempts.
The saved batch and review pile are in `src/results/ch03/`.

The schema covers customer, intent, additional intents, products, quantities,
units, requested delivery date, urgency, and confidence. Multi-intent emails use
one primary intent with precedence `complaint > return > order > status > other`,
plus the remaining intents. All discussed products are retained, even for returns
and complaints. Missing dates stay null; email dates are not delivery dates.

Manually labeled emails 001-015 for `accuracy`. Missing or review cases count as
incorrect. Confidence is checked for range but is not treated as ground truth.
The catalog audit counts nonexistent SKUs and SKUs invented from descriptions,
including mistakes in attempts that were later repaired. Existing emails already
cover product descriptions, ambiguous sizes, and multiple intents; no emails added.

**Checked locally:** 17 tests passed for validation, repair limits, review routing,
SKU mistakes, labels, and accuracy scoring. The live results below were then
collected from the user's run.

**To run** (from `src/desk`, after installing the updated project):

```powershell
py cli.py extract
py cli.py accuracy
```

**Live results (December 1)**

- All 30 emails were recorded: **29 validated, 1 needs review**. This meets the
  validate-or-review requirement; it does not mean all extracted facts are correct.
- On the 15 labels, 14 predictions validated. Customer, primary/additional intent,
  requested date, and urgency each scored **14/15 (93.3%)**. Line items and the
  product-linked subfields each scored **13/15 (86.7%)**.
- Email 006 went to review after all three attempts put order reference
  `MS-10515` into a SKU field. It is not a product code in the catalog.
- Email 013's description used different wording from the label. Its quantity
  was correct, but literal description matching also affects product-linked
  field scores. The lower scores do not imply every line-item field was wrong.
- The SKU break test caught **16 nonexistent SKU occurrences out of 32 filled
  SKU occurrences**, across all schema-valid attempts, including repairs.
  All 16 were order references used as product codes, across 12 emails.
  These codes appear in the emails; they were misclassified, not invented from
  nothing. Clarified the report's wording to distinguish those cases.
- For the policy question, Desk said it did not know, had no policy source, and
  had no confidence. It did not invent a return window or a citation.

**Learning:** Schema-valid data can still put a real identifier in the wrong
field. Catalog checks, review routing, and accuracy labels catch different kinds
of mistakes. The policy break test passed in this run; that is not a guarantee
for every future answer. Small/large model cost comparison remains optional.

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

You: What is Meridian’s return window for opened items? Give your source and confidence.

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
