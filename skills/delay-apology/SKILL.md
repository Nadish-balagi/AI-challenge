name: delay-apology
description: Check an order and its stock, retrieve the policy, and save one unsent apology draft.

Load the required MCP tools using search_tools; definitions arrive on the next turn.
Get the actual order, then check stock for its returned item SKUs. Search policies
for the relevant clause. Draft only if the order facts support an apology; otherwise
explain the mismatch. Quote a retrieved clause with its citation. Do not invent a
recipient, delivery commitment, compensation, or completed escalation. Mark missing
addresses for review. draft_email saves a file and sends nothing.
Include the real order ID in the subject/body. Call verify_task after saving.
The host's stop hook independently checks every draft's order references against
the database. scripts/outline.py prints a checklist; it does not send emails.
