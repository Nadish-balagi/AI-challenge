# Desk - Challenge Notes

Built with Python, Boto3, Amazon Bedrock, and Claude Sonnet 5.5.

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
