# AI-challenge

- [Challenge notes and Break it results](NOTES.md)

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
