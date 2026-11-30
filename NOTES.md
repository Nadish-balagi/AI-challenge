# Challenge 1 - Desk: One Call

## What I built

A Python CLI that sends one question to Claude through Amazon Bedrock using
`boto3`, then prints the answer, token usage, latency, and an estimated cost when
prices are configured. Each invocation is independent; there is no conversation
memory.

Run from `src/desk`:

```powershell
py cli.py ask "Explain AWS IAM in simple terms"
```

## Break it results

The live observations below come from the terminal output shared during debugging
and the existing record in `tests/notes.md`. Mocked checks were run locally without
calling AWS.

| Check | Result | Fix or learning |
| --- | --- | --- |
| Normal question: explain AWS IAM | Existing notes report a successful answer: 75 input tokens, 804 output tokens, 7.28 seconds, estimated cost $0.00819. | Usage and cost reporting worked in that recorded run; cost depends on configured prices. |
| Ask "My name is Ravi", then "What is my name?" in another invocation | Existing notes report that the second invocation did not remember Ravi. | Expected: each request sends only the current question. Memory would require storing and resending history. |
| Ask for Meridian's return window for opened items | Existing notes report that the model admitted it did not know the policy. | One observed refusal to invent a policy; this does not establish that all answers are factual. |
| Request appears to stop after `Found credentials in environment variables` | Observed in shared terminal output. That message alone did not identify the cause or confirm successful authentication. | Added per-attempt request logs, a 10-second connection timeout, and a 60-second read timeout. Disabled SDK retries so the CLI controls its three attempts. These are socket timeouts, not an overall request deadline. |
| Send `temperature` to `global.anthropic.claude-sonnet-5-5` | Live request failed with `ValidationException`: temperature is deprecated for this model. | Omit temperature by default. Include it only when `--temperature` is explicitly supplied for a model that supports it. Explicitly supplying it to the rejecting model can still fail. |
| Simulate an unreachable endpoint | Mocked check passed: three attempts, waits of 1 and 2 seconds, then failure. | Retry count is bounded and endpoint connection errors are handled. |
| Simulate `AccessDeniedException` | Mocked check passed: one attempt, no retry. | Non-retryable service errors fail immediately. |
| Simulate missing credentials during client creation | Mocked check passed: a logged setup error and a failure result. | Client setup errors are handled without an uncaught traceback. |
| Inspect outgoing temperature values | Mocked checks passed: omitted by default; explicit `0` and `0.7` preserved. | A zero value must not be mistaken for an omitted value. |
| Pass invalid temperatures: `-0.1`, `1.1`, `nan` | Mocked checks passed: argument parsing exits with code 2 before creating an AWS client. | Validate explicit values before sending a request. |

## Verification limits and follow-up

- Mocked checks also verified answer rendering and the SDK timeout/retry configuration.
- A successful live request after the temperature fix has not been verified in this session.
- Live timeout, throttling, and retry recovery behavior remains unverified.
- The hallucination observation was recorded with an earlier system prompt that
  explicitly discouraged inventing facts. The current prompt only asks for clear,
  accurate answers; repeat that check against the current version.
- In PowerShell, run the command above without a trailing backslash. A backslash
  is not PowerShell's line-continuation character.

## What I learned

Finding credentials, reaching the service, and receiving a valid model response
are separate steps. Progress logs make those steps easier to distinguish. Model
parameters also vary by model, so optional generation controls should not be sent
implicitly. Simulated failures help verify error handling without depending on a
live outage or making paid model requests.
