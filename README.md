# AI-challenge

- [Challenge notes and Break it results](NOTES.md)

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
desk ask "What is a 12% bulk discount on 340 units at ₹1,875 each?" --debug
```

There is no live tracking connection: the first question should abstain, not
invent a location. Check the second by hand: 340 × 1,875 = ₹637,500;
12% discount = ₹76,500; net = ₹561,000. The supplied price is not a catalog price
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
**Retrieval hit rate@4 = hits / 5 × 100%.** Check answer/citation correctness and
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
| How long do domestic stock orders take to dispatch? | Shipping policy ranked first (0.6306). Correct answer: 2–4 business days, with citations. |
| Can I substitute a chemical component without written approval? | Compatibility policy ranked first (0.4882). Correct answer: no; written customer approval is required, with citations. |
| What volume discounts are available? → what about for bulk? | Both messages were sent in one RAG chat. Bulk policy ranked first for both (0.6547 and 0.3399). Both answers gave the documented tiers with citations. |

Selected actual answers:

```text
Unused, non-hazardous stock items may be returned within 14 calendar days of delivery with authorization [policies/02_returns_2026.md#1].
A 15% restocking fee applies, and custom items are nonreturnable [policies/02_returns_2026.md#1].

The discount tier for 25–49 units per SKU is 8%, so 30 units of one eligible SKU receives an 8% discount. [policies/07_bulk_pricing.md#1]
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
Stock orders usually dispatch in 2–4 business days. [policies/04_domestic_shipping.md#1]

No. Chemical or safety-critical components must not be substituted without written customer approval. [policies/13_product_compatibility.md#1]

Bulk pricing (POL-07) gives volume discounts only on eligible standard catalog products. [policies/07_bulk_pricing.md#1]
The tiers per SKU are 1–9 units at 0%, 10–24 at 5%, 25–49 at 8%, and 50 or more at 12%. [policies/07_bulk_pricing.md#1]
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
