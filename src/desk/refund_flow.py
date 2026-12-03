"""Refund workflow: classify, read, parallel checks, draft/critique, approval, effect."""

from collections import Counter
from decimal import Decimal, InvalidOperation
import json
import math
import os
from pathlib import Path
import re
import sqlite3

if __package__:
    from . import harness_ops
    from .session import digest
    from .workflow import Engine, Interrupt, PermanentError, Store, Workflow
else:
    import harness_ops
    from session import digest
    from workflow import Engine, Interrupt, PermanentError, Store, Workflow

PROJECT = Path(__file__).resolve().parents[2]
DEFAULT_DB = PROJECT / ".harness/ch11/workflows.sqlite3"
DEFAULT_DATA = PROJECT / ".harness/data"
DEFAULT_OUTBOX = PROJECT / ".harness/ch11/outbox"
DEFAULT_POLICY = PROJECT / "harness_policy.json"


def money(amount, currency):
    return f"{currency} {Decimal(str(amount)):.2f}"


def parse_request(request):
    if isinstance(request, dict):
        data = dict(request)
        data.setdefault("reason", "")
        return data
    text = str(request)
    match = re.search(r"\bMS-\d{5}\b", text, re.I)
    order_id = match.group(0).upper() if match else None
    body = text.replace(order_id, " ") if order_id else text
    currency = next((code for code in ("INR", "USD", "EUR", "GBP") if re.search(rf"\b{code}\b", body, re.I)), None)
    amount_match = re.search(r"(?<![\w.])(\d[\d,]*(?:\.\d{1,2})?)(?![\w.])", body)
    amount = amount_match.group(1).replace(",", "") if amount_match else None
    if amount:
        try:
            amount = str(Decimal(amount))
        except InvalidOperation:
            amount = None
    reason_match = re.search(r"(?:because|reason[:\s])\s*(.+)$", text, re.I | re.S)
    reason = reason_match.group(1).strip() if reason_match else text.strip()
    return {"order_id": order_id, "amount": amount, "currency": currency, "reason": reason, "text": text}


class RuleLLM:
    name = "rule"

    def classify(self, request):
        text = request.get("text") or json.dumps(request)
        lowered = text.casefold()
        if "refund" in lowered or "money back" in lowered:
            return "refund"
        if "cancel" in lowered:
            return "cancel"
        return "unsupported"

    def draft(self, state):
        order = state.get("order") or {}
        order_id = state.get("order_id") or "the order"
        customer = order.get("customer") or "customer"
        reason = state.get("reason") or "your request"
        return (
            f"Dear {customer},\n\n"
            f"Thank you for contacting Meridian about order {order_id}. "
            f"You told us: {reason}.\n\n"
            f"We are reviewing your request and will follow up.\n\n"
            f"Meridian Support"
        )

    def critique(self, draft, state):
        return critique_draft(draft, state)

    def revise(self, draft, issues, state):
        verdict = verdict_sentence(state)
        order_id = state.get("order_id") or "the order"
        amount = state.get("requested_amount")
        currency = state.get("currency") or ""
        line = f"\n\nRefund amount: {money(amount, currency)} for order {order_id}. {verdict}"
        return draft + line


def replace_amount(text, requested, approved, currency):
    try:
        old = Decimal(str(requested))
        new = Decimal(str(approved))
    except InvalidOperation:
        return text
    if old == new:
        return text
    replacements = [
        (money(old, currency), money(new, currency)),
        (f"{old:.2f}", f"{new:.2f}"),
        (format(old, "f"), format(new, "f")),
        (str(old), str(new)),
    ]
    for before, after in replacements:
        pattern = rf"(?<![\d.]){re.escape(before)}(?![\d.])"
        text = re.sub(pattern, after, text)
    return text


def verdict_sentence(state):
    outcome = state.get("outcome")
    if outcome == "deny":
        return "We cannot approve this refund under the current policy."
    if outcome == "unsupported":
        return "We cannot process this request with the current workflow."
    if outcome == "rejected":
        return "A manager reviewed the request and declined the refund."
    if outcome == "human":
        return "A manager has approved this refund."
    return "This refund is approved."


def critique_draft(draft, state):
    issues = []
    lowered = draft.casefold()
    order_id = state.get("order_id")
    if order_id and order_id.casefold() not in lowered:
        issues.append("missing order reference")
    amount = state.get("requested_amount")
    if amount:
        try:
            normalized = format(Decimal(str(amount)).normalize(), "f")
        except InvalidOperation:
            normalized = str(amount)
        if normalized not in draft and str(amount) not in draft:
            issues.append("missing refund amount")
    currency = state.get("currency")
    if currency and currency.casefold() not in lowered:
        issues.append("missing currency")
    outcome = state.get("outcome")
    verdict_terms = {
        "deny": ("declin", "cannot", "not eligible"),
        "unsupported": ("unable", "cannot"),
        "rejected": ("declin", "cannot"),
        "human": ("approval", "approved", "manager"),
        "auto": ("approved", "refund"),
    }.get(outcome, ())
    if verdict_terms and not any(term in lowered for term in verdict_terms):
        issues.append("missing decision statement")
    reason_words = [word for word in re.findall(r"[A-Za-z]{5,}", state.get("reason") or "")]
    if reason_words and not any(word.casefold() in lowered for word in reason_words):
        issues.append("missing customer reason")
    score = round(1 - len(issues) / 5, 2)
    return {"score": score, "issues": issues, "needs_revision": bool(issues),
            "version": state.get("draft_version"), "evaluator": "rule"}


class BedrockLLM(RuleLLM):
    name = "bedrock"

    def __init__(self, model=None):
        try:
            from dotenv import load_dotenv
            load_dotenv(PROJECT.parent / ".env")
            import boto3
            from botocore.config import Config
        except ImportError as error:
            raise ValueError("Bedrock mode needs boto3 and python-dotenv") from error
        self.model = model or os.getenv("ANTHROPIC_MODEL")
        if not self.model:
            raise ValueError("Set ANTHROPIC_MODEL or pass --model for Bedrock mode")
        self.client = boto3.client(
            "bedrock-runtime",
            region_name=os.getenv("AWS_DEFAULT_REGION") or os.getenv("AWS_REGION") or "us-east-1",
            config=Config(retries={"max_attempts": 3, "mode": "standard"}, read_timeout=60),
        )

    def ask(self, system, prompt, max_tokens=700):
        body = json.dumps({
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}]}],
        })
        response = self.client.invoke_model(modelId=self.model, body=body,
                                             contentType="application/json", accept="application/json")
        payload = json.loads(response["body"].read())
        return "".join(block.get("text", "") for block in payload.get("content", [])).strip()

    def classify(self, request):
        text = request.get("text") or json.dumps(request)
        try:
            answer = self.ask("Classify the request as exactly one label: refund, cancel, unsupported.",
                              text, max_tokens=20).casefold()
            for label in ("refund", "cancel", "unsupported"):
                if label in answer:
                    return label
        except Exception:
            pass
        return super().classify(request)

    def draft(self, state):
        facts = {key: state.get(key) for key in
                 ("order_id", "requested_amount", "currency", "reason", "outcome", "policy",
                  "policy_evidence", "fraud", "order")}
        prompt = ("Write a short, plain-text customer email about this refund request. Include the order ID, "
                  "the exact amount and currency, the customer reason, and the policy outcome. Do not promise "
                  "that money has moved. Use only these facts:\n" + json.dumps(facts, indent=2, default=str))
        try:
            return self.ask("You are a careful Meridian support agent. Never invent facts.", prompt)
        except Exception:
            return super().draft(state)

    def critique(self, draft, state):
        base = critique_draft(draft, state)
        try:
            comment = self.ask("List any missing order ID, amount, currency, reason, or decision in this email. "
                               "Reply with a short comma-separated list or NONE.",
                               f"Email:\n{draft}\n\nFacts:\n{json.dumps(state, default=str)[:2000]}", max_tokens=80)
            if comment and comment.casefold().strip() != "none":
                base["llm_comment"] = comment
        except Exception:
            pass
        return base

    def revise(self, draft, issues, state):
        prompt = ("Revise this customer email to fix every issue. Keep it short and factual, and do not claim "
                  f"money moved.\nIssues: {', '.join(issues)}\nEmail:\n{draft}")
        try:
            return self.ask("You are a careful Meridian support agent. Never invent facts.", prompt)
        except Exception:
            return super().revise(draft, issues, state)


def _policy_terms(text):
    stop = {"the", "and", "for", "with", "that", "this", "from", "are", "was", "has", "have",
            "not", "but", "you", "your", "our", "may", "can", "into", "order", "policy"}
    return [token for token in re.findall(r"[a-z0-9]{3,}", str(text).casefold()) if token not in stop]


def retrieve_policy_evidence(data_dir, query, as_of=None, limit=3):
    """Small local retrieval step: rank current policy files, return citations and excerpts."""
    folder = Path(data_dir) / "policies"
    if not folder.is_dir():
        return []
    terms = _policy_terms(f"{query} refund return damaged defective warranty")
    if not terms:
        return []
    documents = []
    for path in sorted(folder.glob("*.md")):
        text = path.read_text(encoding="utf-8-sig")
        heading = re.search(r"^#\s+(.+)", text, re.M)
        effective = re.search(r"Effective date:\*\*\s*(\d{4}-\d{2}-\d{2})", text)
        effective_date = effective[1] if effective else ""
        if as_of and effective_date and effective_date > str(as_of):
            continue
        family = re.sub(r"^\d+_|_\d{4}$", "", path.stem)
        documents.append({
            "source": f"policies/{path.name}", "title": heading[1].strip() if heading else path.stem,
            "effective_date": effective_date, "family": family, "text": text,
        })
    if not documents:
        return []
    frequency = Counter(token for document in documents for token in set(_policy_terms(document["text"])))
    average = sum(len(set(_policy_terms(document["text"]))) for document in documents) / len(documents)
    ranked = []
    for document in documents:
        document_terms = set(_policy_terms(document["text"]))
        score = 0.0
        for term in set(terms):
            if term in document_terms:
                idf = math.log(1 + (len(documents) - frequency[term] + .5) / (frequency[term] + .5))
                score += idf * 2.5 / (1 + 1.5 * (.25 + .75 * len(document_terms) / max(average, 1)))
        if score:
            ranked.append({**document, "score": round(score, 4)})
    ranked.sort(key=lambda item: (-item["score"], item["family"], item["source"]))
    latest = {}
    for document in ranked:
        latest[document["family"]] = max(latest.get(document["family"], ""), document["effective_date"])
    ranked = [document for document in ranked if document["effective_date"] == latest[document["family"]]]
    return [{
        "citation": f"{document['source']}#1",
        "title": document["title"],
        "effective_date": document["effective_date"],
        "excerpt": " ".join(document["text"].split())[:320],
        "score": document["score"],
    } for document in ranked[:limit]]


def load_rules(policy_path=DEFAULT_POLICY):
    data = json.loads(Path(policy_path).read_text(encoding="utf-8"))
    return data.get("tools", {}).get("meridian__refund", {}).get("rules", [])


def apply_policy(amount, currency, order, remaining, policy_path=DEFAULT_POLICY):
    try:
        value = Decimal(str(amount))
    except InvalidOperation:
        return {"decision": "deny", "reason": "Refund amount is not a number", "rule": "invalid_amount"}
    if not value.is_finite() or value <= 0 or value.as_tuple().exponent < -2:
        return {"decision": "deny", "reason": "Refund must be positive with at most two decimals",
                "rule": "invalid_amount"}
    if currency != "INR" or order.get("currency") != "INR":
        return {"decision": "deny", "reason": "Only INR refunds are supported; no currency conversion",
                "rule": "currency"}
    if value > Decimal(str(remaining)):
        return {"decision": "deny", "reason": "Refund exceeds the remaining order total",
                "rule": "remaining_total"}
    decision, reasons = "allow", []
    for rule in load_rules(policy_path):
        if "above" in rule and rule.get("argument") == "amount":
            if value > Decimal(str(rule["above"])):
                reasons.append((rule["action"], rule.get("reason", rule["action"])))
        elif rule.get("argument") == "currency" and currency != rule.get("not_equals"):
            reasons.append((rule["action"], rule.get("reason", rule["action"])))
    if reasons:
        decision = max((item[0] for item in reasons), key=lambda action: {"allow": 0, "ask": 1, "deny": 2}[action])
    reason = "; ".join(text for action, text in reasons if action == decision) or "Within refund limits"
    return {"decision": decision, "reason": reason, "remaining": str(remaining), "amount": str(value)}


def fraud_signal(order, amount, remaining, prior_refunded, reason):
    score, reasons = 0, []
    try:
        value = Decimal(str(amount))
    except InvalidOperation:
        return {"risk": "high", "score": 100, "reasons": ["invalid amount"]}
    if Decimal(str(prior_refunded)) > 0:
        score += 30
        reasons.append("order already has a recorded refund")
    if value == Decimal(str(remaining)) and order.get("status") == "Delivered":
        score += 25
        reasons.append("full refund on a delivered order")
    if order.get("status") in ("Cancelled", "Canceled", "Return Requested"):
        score += 30
        reasons.append("order status needs manual review")
    if order.get("status") == "Shipped":
        score += 15
        reasons.append("order already shipped")
    if len(reason or "") < 10:
        score += 15
        reasons.append("very short reason")
    if not reasons:
        reasons.append("no elevated signal")
    return {"risk": "high" if score >= 50 else "low", "score": score, "reasons": reasons}


def read_order(data_dir, order_id):
    path = (Path(data_dir) / "orders.db").resolve()
    if not path.is_file():
        raise PermanentError(f"orders.db not found under {data_dir}")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT id, customer, status, order_date, required_date, shipped_date, carrier, total, currency "
            "FROM orders WHERE id=?", (order_id,)).fetchone()
        if row is None:
            raise PermanentError(f"Order {order_id} was not found")
        return dict(row)
    finally:
        connection.close()


def prior_refunds(data_dir, order_id):
    path = (Path(data_dir) / "orders.db").resolve()
    total = Decimal(0)
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        rows = connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='harness_requests'").fetchone()
        if rows:
            for (result,) in connection.execute("SELECT result FROM harness_requests"):
                try:
                    value = json.loads(result)
                except (TypeError, ValueError):
                    continue
                if value.get("operation") == "refund" and value.get("order_id") == order_id:
                    total += Decimal(str(value.get("amount", "0")))
    finally:
        connection.close()
    return total


class RefundWorkflow(Workflow):
    name = "refund"
    max_attempts = 3
    retry_backoff = 0.2
    max_rounds = 2

    def __init__(self, data_dir, outbox, llm, policy_path=DEFAULT_POLICY):
        self.data_dir = Path(data_dir)
        self.outbox = Path(outbox)
        self.llm = llm
        self.policy_path = Path(policy_path)

    def nodes(self):
        graph = {
            "classify_request": self.classify_request,
            "fetch_order": self.fetch_order,
            "compute_amount": self.compute_amount,
            "policy_lookup": self.policy_lookup,
            "policy_check": self.policy_check,
            "fraud_check": self.fraud_check,
            "route": self.route,
            "draft_email": self.draft_email,
            "await_approval": self.await_approval,
            "execute_refund": self.execute_refund,
            "notify_customer": self.notify_customer,
        }
        for version in range(1, self.max_rounds + 2):
            graph[f"critique_email_{version}"] = self.critique_email
        for version in range(1, self.max_rounds + 1):
            graph[f"revise_email_{version}"] = self.revise_email
        return graph

    def plan(self, state):
        done = set(state.get("_done", []))
        if "classify_request" not in done:
            return ["classify_request"]
        if state.get("intent") != "refund":
            if "draft_email" not in done:
                return ["draft_email"]
        else:
            for node in ("fetch_order", "compute_amount", "policy_lookup"):
                if node not in done:
                    return [node]
            pending = [node for node in ("policy_check", "fraud_check") if node not in done]
            if pending:
                return pending
            if "route" not in done:
                return ["route"]
            if "draft_email" not in done:
                return ["draft_email"]
        version = int(state.get("draft_version") or 1)
        critique_node = f"critique_email_{version}"
        if critique_node not in done:
            return [critique_node]
        critique = state.get("critique") or {}
        if critique.get("needs_revision") and version <= self.max_rounds:
            revise_node = f"revise_email_{version}"
            if revise_node not in done:
                return [revise_node]
        outcome = state.get("outcome")
        if outcome == "human" and not state.get("approval"):
            return ["await_approval"]
        if outcome == "human" and state.get("approval", {}).get("decision") == "reject":
            if "notify_customer" not in done:
                return ["notify_customer"]
            return []
        if outcome in ("auto", "human") and "execute_refund" not in done:
            return ["execute_refund"]
        if "notify_customer" not in done:
            return ["notify_customer"]
        return []

    def classify_request(self, context):
        request = context.state.get("request")
        parsed = parse_request(request)
        intent = self.llm.classify(parsed)
        updates = {"intent": intent, "reason": parsed.get("reason", ""), "text": parsed.get("text", str(request))}
        if intent != "refund":
            updates["outcome"] = "unsupported"
            updates["requested_amount"] = parsed.get("amount") or "0"
            updates["currency"] = parsed.get("currency") or "INR"
        else:
            if parsed.get("order_id"):
                updates["order_id"] = parsed["order_id"]
            if parsed.get("amount"):
                updates["requested_amount"] = parsed["amount"]
            if parsed.get("currency"):
                updates["currency"] = parsed["currency"]
        context.event("classified", {"intent": intent})
        return updates

    def fetch_order(self, context):
        order_id = context.state.get("order_id")
        if not order_id:
            raise PermanentError("A refund request needs an order reference such as MS-99001")
        order = read_order(self.data_dir, order_id)
        refunded = prior_refunds(self.data_dir, order_id)
        remaining = Decimal(str(order["total"])) - refunded
        updates = {
            "order": order, "order_id": order_id, "prior_refunded": str(refunded),
            "remaining": str(remaining), "currency": context.state.get("currency") or order["currency"],
        }
        context.event("order_loaded", {"order_id": order_id, "remaining": str(remaining)})
        return updates

    def compute_amount(self, context):
        state = context.state
        requested = state.get("requested_amount") or state.get("remaining")
        try:
            amount = Decimal(str(requested))
        except InvalidOperation as error:
            raise PermanentError("Refund amount is not a number") from error
        updates = {"requested_amount": str(amount), "currency": state.get("currency") or "INR"}
        context.event("amount_computed", {"amount": updates["requested_amount"],
                                          "currency": updates["currency"],
                                          "remaining": state.get("remaining")})
        return updates

    def policy_lookup(self, context):
        state = context.state
        query = f"{state.get('reason', '')} {state.get('text', '')}"
        evidence = retrieve_policy_evidence(self.data_dir, query,
                                            (state.get("order") or {}).get("order_date"))
        context.event("policy_retrieved", {"citations": [item["citation"] for item in evidence]})
        return {"policy_evidence": evidence}

    def policy_check(self, context):
        state = context.state
        result = apply_policy(state["requested_amount"], state.get("currency"), state.get("order", {}),
                              state.get("remaining"), self.policy_path)
        result["evidence"] = [item["citation"] for item in state.get("policy_evidence", [])]
        context.event("policy_checked", result)
        return {"policy": result}

    def fraud_check(self, context):
        state = context.state
        result = fraud_signal(state.get("order", {}), state["requested_amount"],
                             state.get("remaining"), state.get("prior_refunded", "0"), state.get("reason"))
        context.event("fraud_checked", result)
        return {"fraud": result}

    def route(self, context):
        policy = context.state["policy"]
        fraud = context.state["fraud"]
        if policy["decision"] == "deny":
            outcome = "deny"
        elif policy["decision"] == "ask" or fraud["risk"] == "high":
            outcome = "human"
        else:
            outcome = "auto"
        context.event("routed", {"outcome": outcome})
        return {"outcome": outcome}

    def draft_email(self, context):
        draft = self.llm.draft(context.state)
        context.event("draft_ready", {"version": 1, "chars": len(draft)})
        return {"draft": draft, "draft_version": 1, "critique": None}

    def critique_email(self, context):
        state = context.state
        critique = self.llm.critique(state["draft"], state)
        critique["version"] = state["draft_version"]
        context.event("draft_critiqued", critique)
        return {"critique": critique}

    def revise_email(self, context):
        state = context.state
        revised = self.llm.revise(state["draft"], state["critique"]["issues"], state)
        version = int(state["draft_version"]) + 1
        context.event("draft_revised", {"version": version})
        return {"draft": revised, "draft_version": version, "critique": None}

    def await_approval(self, context):
        state = context.state
        approval = context.store.approval(context.run_id, "await_approval")
        if approval is None:
            payload = {
                "kind": "refund_approval",
                "run_id": context.run_id,
                "order_id": state.get("order_id"),
                "customer": (state.get("order") or {}).get("customer"),
                "amount": state.get("requested_amount"),
                "currency": state.get("currency"),
                "reason": state.get("reason"),
                "policy": state.get("policy"),
                "fraud": state.get("fraud"),
                "draft": state.get("draft"),
                "instructions": "Approve, reject, or approve with a lower amount, then resume.",
            }
            context.event("approval_requested", {"amount": payload["amount"], "currency": payload["currency"]})
            raise Interrupt("await_approval", payload)
        context.event("approval_found", approval)
        return {"approval": approval}

    def execute_refund(self, context):
        state = context.state
        approval = state.get("approval") or {}
        if state.get("outcome") == "human" and approval.get("decision") != "approve":
            raise PermanentError("Human approval is required before the refund effect")
        amount = approval.get("amount") or state["requested_amount"]
        if Decimal(str(amount)) > Decimal(str(state["requested_amount"])):
            raise PermanentError("Approval cannot increase the requested amount")
        request_id = f"{context.run_id}:refund"
        arguments = {
            "request_id": request_id,
            "order_id": state["order_id"],
            "amount": str(amount),
            "currency": state["currency"],
            "reason": state.get("reason", ""),
        }

        def call():
            return harness_ops.mutate(self.data_dir, "refund", arguments)

        result, replayed = context.effect("refund", call)
        context.event("refund_recorded", {"request_id": request_id, "replayed": replayed})
        return {"refund": result, "refund_request_id": request_id, "refund_replayed": replayed,
                "approved_amount": str(amount)}

    def notify_customer(self, context):
        state = context.state
        outcome = state.get("outcome")
        order = state.get("order") or {}
        if state.get("approval", {}).get("decision") == "reject":
            outcome = "rejected"
        body = state.get("draft", "")
        if state.get("refund"):
            approved = state.get("approved_amount") or state.get("requested_amount")
            body = replace_amount(body, state.get("requested_amount"), approved, state.get("currency"))
            body += f"\n\nRecorded refund: {state['refund'].get('amount')} {state['refund'].get('currency')} " \
                    f"(simulated; no money moved)."
        if outcome in ("deny", "rejected", "unsupported"):
            body += f"\n\nFinal outcome: {outcome}. No refund was recorded."
        else:
            body += "\n\nFinal outcome: refund recorded in the test ledger."
        folder = self.outbox.resolve() / context.run_id
        payload = {
            "to": order.get("customer", "customer"),
            "subject": f"Meridian order {state.get('order_id')} update",
            "body": body,
            "sent": False,
            "outcome": outcome,
            "order_id": state.get("order_id"),
            "refund": state.get("refund"),
        }

        def call():
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"notification_{digest([context.run_id, outcome])[:12]}.json"
            path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            return {**payload, "path": str(path)}

        result, replayed = context.effect("notify", call)
        context.event("customer_notified", {"path": result.get("path"), "replayed": replayed,
                                            "outcome": result.get("outcome")})
        return {"notification": result}


def build_engine(db=DEFAULT_DB, data_dir=DEFAULT_DATA, outbox=DEFAULT_OUTBOX, llm="rule",
                 policy_path=DEFAULT_POLICY, model=None, **services):
    if llm == "bedrock":
        implementation = BedrockLLM(model)
    elif llm == "rule":
        implementation = RuleLLM()
    else:
        implementation = llm
    workflow = RefundWorkflow(data_dir, outbox, implementation, policy_path)
    store = Store(db)
    return Engine(store, workflow, data_dir=Path(data_dir), outbox=Path(outbox), **services)
