# AI-challenge

- [Challenge notes and Break it results](NOTES.md)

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
