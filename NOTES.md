# Desk - Challenge Notes

Built with Python, Boto3, Amazon Bedrock, and Claude Sonnet 5.5.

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
