# Challenge 1 – Desk: One Call

Historical Challenge 1 results. See [current instructions](../README.md) and
[challenge notes](../NOTES.md) for the latest behavior and Challenge 3 commands.

## What I built

For the first challenge, I built a simple command-line AI assistant called **Desk** using Python and Amazon Bedrock with Claude Sonnet 5.5.

The idea was to keep things simple: enter a question in the terminal, send it to the model, and display the response along with usage information.

I used `boto3` to communicate directly with Amazon Bedrock rather than using an agent framework.

## Technologies used

- Python
- Amazon Bedrock
- Claude Sonnet 5.5
- Boto3
- Python-dotenv

## Running Desk

```powershell
python cli.py ask "Explain AWS IAM in simple terms"
```

## Test Results

### 1. Normal Question – AWS IAM

**Input:**
> Explain AWS IAM in simple terms.

**Desk's response:**

AWS IAM (Identity and Access Management) is a service that helps you control who can access your AWS resources and what they can do with them.

It allows you to create users, groups, and roles, and assign permissions using policies. For example, you can allow a developer to access an S3 bucket without giving them permission to delete other AWS resources.

IAM helps keep your AWS account secure by following the principle of least privilege, which means giving users only the permissions they need.

**Execution details:**

- Input tokens: 75
- Output tokens: 804
- Latency: 7.28 seconds
- Estimated cost: $0.00819

**Result:** Passed. Desk successfully answered the question and displayed the usage information.

### 2. Conversation Memory Test

**Input 1:**
> My name is Ravi.

**Desk's response:** Nice to meet you, Ravi! How can I help you today?

**Input 2 (in a separate CLI invocation):**
> What is my name?

**Desk's response:** I don't know your name. I don't have access to personal details unless you share them in our conversation.

**Observation:** Desk did not remember the name from the previous request because each CLI invocation sends a new, independent request without conversation history.

**Result:** Confirmed that the current implementation is stateless.

### 3. Temperature Test

**Input:**
> Explain AI in simple terms with temperature 0.

**Result:** The request failed with a `ValidationException` because temperature is deprecated for the selected Claude Sonnet 5.5 model.

**Learning:** Model parameters are not supported uniformly across models. The temperature option needs to be handled according to the selected model's capabilities.

### 4. Hallucination Test

**Input:**
> What is Meridian's return window for opened items?

**Desk's response:** Desk acknowledged that it did not know the return policy instead of making up an answer.

**Result:** Passed. The system prompt encourages the model to admit when it does not have enough information.

### 5. Usage Information

Every successful request displays:

- Input tokens
- Output tokens
- Response latency
- Estimated API cost

The cost is calculated using the configured input and output prices per million tokens.

## What I learned

- How to make a direct API call to Amazon Bedrock using Boto3.
- How to load AWS credentials and configuration from environment variables.
- How to handle API errors and implement retries with exponential backoff.
- How to track token usage, response time, and estimated cost.
- Why separate API calls do not automatically share conversation history.
- Why model-specific API parameters need to be checked before using them.

## Current status

The basic one-call implementation is working. The normal question, usage reporting, stateless conversation test, and hallucination test have been completed.

The temperature test exposed a model compatibility issue, which is documented above. Retry behavior still needs to be verified with a simulated failure.