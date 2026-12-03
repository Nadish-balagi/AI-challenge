"""Permissions, interceptors, lazy skills and verification around the MCP loop."""
from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator
from . import context, sandbox
from .agent import PROJECT
from .session import digest

POLICY = PROJECT / "harness_policy.json"
SKILLS = PROJECT / "skills"


def failure(code, message):
    return {"ok": False, "error": {"code": code, "message": str(message)}}


def unwrap(result):
    while isinstance(result, dict) and result.get("ok") is True and "data" in result:
        result = result["data"]
    return result


class Policy:
    def __init__(self, path=POLICY, mode="ask-on-write"):
        if mode not in {"read-only", "ask-on-write", "auto"}:
            raise ValueError("Unknown permission mode")
        self.data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.mode = mode
        self.hash = digest([mode, self.data])

    def spec(self, name):
        if name in self.data.get("read_tools", []):
            return {"action": "allow"}
        return self.data["tools"].get(name, self.data["default"])

    def decide(self, name, args):
        spec = self.spec(name)
        if self.mode == "read-only" and spec.get("write"):
            return "deny", "Read-only mode blocks writes"
        decisions = [(spec["action"], "Tool policy")]
        for rule in spec.get("rules", []):
            value = args.get(rule["argument"])
            if "above" in rule:
                number = Decimal(str(value))
                if not number.is_finite():
                    return "deny", "Amount must be finite"
                match = number > Decimal(str(rule["above"]))
            else:
                match = value != rule["not_equals"]
            if match:
                decisions.append((rule["action"], rule["reason"]))
        if self.mode == "ask-on-write" and spec.get("write"):
            decisions.append(("ask", "Ask-on-write mode"))
        return max(decisions, key=lambda item: {"allow": 0, "ask": 1, "deny": 2}[item[0]])


def skills(root=SKILLS):
    result = {}
    for path in sorted(Path(root).glob("*/SKILL.md")):
        if path.is_symlink() or path.parent.is_symlink():
            continue
        text = path.read_text(encoding="utf-8")
        description = next((line.removeprefix("description:").strip() for line in text.splitlines()
                            if line.startswith("description:")), "")
        if description:
            result[path.parent.name] = {"description": description[:240], "path": path}
    return result


LOCAL = [
    {"name": "load_skill", "description": "Load a named skill's instructions and copy its scripts into the sandbox work directory.",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"], "additionalProperties": False}},
    {"name": "execute_code", "description": "Execute Python in an isolated local Docker container. Network disabled. Only /work is mounted. Read evidence/*.json there; save outputs there. Never executes on the host. An unavailable Docker engine is an error.",
     "input_schema": {"type": "object", "properties": {"code": {"type": "string", "minLength": 1, "maxLength": 20000}}, "required": ["code"], "additionalProperties": False}},
    {"name": "verify_task", "description": "Run host validators before finishing: check execution evidence, container exit codes and that every email draft references real orders. Also run loaded skill validators. Call after the last substantive action; report failures.",
     "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}},
]


class Runtime:
    def __init__(self, backend, session, policy=POLICY, mode="ask-on-write", skill_root=SKILLS, approve=None):
        self.backend, self.session = backend, session
        self.policy = Policy(policy, mode)
        self.skill_root = Path(skill_root)
        self.work = session.folder / "work"
        (self.work / "evidence").mkdir(parents=True, exist_ok=True)
        self.approve = approve or self.terminal_approval
        self.pre_tool, self.post_tool, self.on_stop = [self.audit_pre], [self.audit_post], [self.audit_stop]
        self.state = {"revision": 0, "verified": -1, "evidence": [], "loaded_skills": {}}

    def audit_pre(self, call):
        self.session.event("hook_pre_tool", call=call)
        return call

    def audit_post(self, call, result):
        self.session.event("hook_post_tool", tool=call["name"], ok=result["ok"],
                           result_bytes=len(json.dumps(result).encode()))
        return result

    def audit_stop(self, report):
        self.session.event("hook_on_stop", report=report)
        return report

    @staticmethod
    def terminal_approval(name, args, reason):
        print(f"\nPERMISSION: {reason}\n{name} {json.dumps(args, ensure_ascii=False)}", flush=True)
        try:
            return input("Approve this exact action? Type approve, otherwise deny: ").strip() == "approve"
        except EOFError:
            return False

    def gate(self, name, args, decision=None):
        action, reason = decision or self.policy.decide(name, args)
        key = digest([self.policy.hash, name, args, action, reason])
        self.session.event("permission_check", key=key, tool=name, arguments=args, action=action, reason=reason)
        if action == "deny":
            raise PermissionError(reason)
        if action == "ask":
            previous = self.session.find("permission_decision", key)
            if previous:
                allowed = previous["approved"]
            else:
                self.session.event("permission_waiting", key=key, tool=name, arguments=args, reason=reason)
                allowed = bool(self.approve(name, args, reason))
                self.session.event("permission_decision", key=key, tool=name, arguments=args, approved=allowed)
            if not allowed:
                raise PermissionError("Approval was not granted: " + reason)

    def preflight(self, question):
        for rule in self.policy.data.get("task_rules", []):
            if re.search(rule["pattern"], question):
                action = "deny" if self.policy.mode == "read-only" else rule["action"]
                self.gate("task", {"question": question}, (action, rule["reason"]))

    def system(self):
        instruction = (PROJECT / "AGENTS.md").read_text(encoding="utf-8")
        catalog = "\n".join(f"- {name}: {row['description']}" for name, row in skills(self.skill_root).items())
        return ("\nProject instructions:\n" + instruction + "\nAvailable skills (load_skill to read):\n" + catalog +
                f"\nPermission mode: {self.policy.mode}. Never bypass denied actions. Tool successes include an evidence_file in /work.")

    def definitions(self):
        return self.backend.tool_definitions() + LOCAL

    def load(self, name):
        available = skills(self.skill_root)
        if name not in available:
            raise ValueError("Skill is unavailable")
        source = available[name]["path"]
        scripts = []
        for script in source.parent.glob("scripts/*.py"):
            if script.is_symlink():
                raise ValueError("Skill scripts cannot be symlinks")
            target = self.work_path("skills/" + name + "/" + script.name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(script.read_text(encoding="utf-8"), encoding="utf-8")
            scripts.append(target.relative_to(self.work).as_posix())
        self.state["loaded_skills"][name] = digest(source.read_text(encoding="utf-8"))
        return {"instructions": source.read_text(encoding="utf-8"), "scripts": scripts}

    def work_path(self, relative):
        path = self.work / relative
        if not path.resolve().is_relative_to(self.work.resolve()):
            raise ValueError("Sandbox path escaped its working directory")
        for parent in (path, *path.parents):
            if parent.exists() or parent.is_symlink():
                if parent.is_symlink() or getattr(parent.lstat(), "st_file_attributes", 0) & 0x400:
                    raise ValueError("Sandbox path contains a link or reparse point")
            if parent == self.work:
                break
        return path

    def execute(self, original):
        call = deepcopy(original)
        try:
            for hook in self.pre_tool:
                call = hook(deepcopy(call))
                if call is None:
                    raise PermissionError("Pre-tool hook blocked the action")
            name, args = call["name"], call.get("input", {})
            definition = next((row for row in self.definitions() if row["name"] == name), None)
            if not definition:
                raise ValueError("Unknown or unloaded tool")
            # Hooks may modify arguments; validate and authorize the final arguments.
            if self.policy.spec(name).get("idempotent"):
                args["request_id"] = digest([self.session.folder.name, call["id"], name])
            Draft202012Validator(definition["input_schema"]).validate(args)
            self.gate(name, args)
            if hasattr(self, "guard"):
                self.guard()
            key = call["id"]
            previous = self.session.find("action_finished", key)
            if previous:
                if previous["call"] != call:
                    raise ValueError("Resumed tool call differs from its recorded action")
                self.restore(previous["runtime"])
                if hasattr(self.backend, "import_state"):
                    self.backend.import_state(previous["context"])
                return previous["result"], previous.get("extra_usage", [])
            started = self.session.find("action_started", key)
            if started and self.policy.spec(name).get("write") and not self.policy.spec(name).get("idempotent"):
                raise RuntimeError("UNCERTAIN_WRITE: reconcile the server log/artifact before retrying this action")
            self.session.event("action_started", key=key, call=call, original=original)
            if name == "load_skill":
                result = {"ok": True, "data": self.load(**args)}
            elif name == "execute_code":
                # Removing an already-loaded skill also revokes its copied scripts.
                for loaded in self.state["loaded_skills"]:
                    if loaded not in skills(self.skill_root):
                        raise PermissionError("A loaded skill was removed; start a new run without that capability")
                result = {"ok": True, "data": sandbox.execute(args["code"], self.work)}
            elif name == "verify_task":
                report = self.verify()
                result = {"ok": report["passed"], "data": report}
                if report["passed"]:
                    self.state["verified"] = self.state["revision"]
                else:
                    result["error"] = {"code": "VERIFICATION_FAILED", "message": "; ".join(report["errors"])}
            else:
                result = self.backend.execute(call)
            extras = list(self.backend.extra_usage)
            self.backend.extra_usage.clear()
            raw = result
            handle = result.get("data", {}).get("handle") if isinstance(result.get("data"), dict) else None
            if handle and hasattr(self.backend, "artifacts") and handle in self.backend.artifacts:
                raw = json.loads((self.backend.folder / "artifacts" / self.backend.artifacts[handle]["file"]).read_text(encoding="utf-8"))
            if name not in {"verify_task", "search_tools", "load_skill", "scratchpad", "read_result"}:
                self.state["revision"] += 1
                file = "evidence/" + digest([key, call]) + ".json"
                from .session import atomic_json
                atomic_json(self.work_path(file), raw)
                self.state["evidence"].append({"tool": name, "file": file, "hash": digest(raw), "ok": result["ok"]})
                result = deepcopy(result)
                result["evidence_file"] = file
            for hook in self.post_tool:
                result = hook(deepcopy(call), result)
            self.session.event("action_finished", key=key, call=call, result=result, runtime=self.state,
                               context=self.backend.export_state() if hasattr(self.backend, "export_state") else {}, extra_usage=extras)
            return result, extras
        except Exception as error:
            code = "PERMISSION_DENIED" if isinstance(error, PermissionError) else "HARNESS_ERROR"
            result = failure(code, error)
            self.session.event("action_blocked", key=original.get("id"), call=call, result=result)
            return result, []

    def restore(self, state):
        self.state = deepcopy(state)

    def verify(self):
        errors, checked = [], []
        for entry in self.state["evidence"]:
            try:
                path = self.work_path(entry["file"])
                raw = json.loads(path.read_text(encoding="utf-8"))
                if digest(raw) != entry["hash"]:
                    raise ValueError("Evidence integrity mismatch")
                value = unwrap(raw)
                if not entry["ok"]:
                    errors.append("Failed action: " + entry["tool"])
                elif entry["tool"] == "execute_code" and value["exit_code"] != 0:
                    errors.append("Container code failed")
                elif entry["tool"].endswith("__draft_email"):
                    draft = json.loads(Path(value["path"]).read_text(encoding="utf-8"))
                    ids = set(re.findall(r"\bMS-\d{5}\b", draft["subject"] + "\n" + draft["body"]))
                    if not ids or draft.get("sent") is not False:
                        raise ValueError("Draft needs a real order reference and sent=false")
                    for order_id in sorted(ids):
                        lookup = self.policy.data["order_lookup"]
                        self.gate(lookup, {"order_id": order_id})
                        if hasattr(self, "guard"):
                            self.guard()
                        # The same policy gate applies to internal validation reads.
                        backend = getattr(self.backend, "backend", self.backend)
                        result = backend.execute({"id": "verify-" + order_id, "name": lookup, "input": {"order_id": order_id}})
                        self.session.event("verification_lookup", order_id=order_id, result=result)
                        record = unwrap(result)
                        if not result["ok"] or "order" not in record or record["order"]["id"] != order_id:
                            raise ValueError("Draft references an unknown order: " + order_id)
                checked.append(entry["file"])
            except Exception as error:
                errors.append(str(error))
        for name, expected in self.state["loaded_skills"].items():
            available = skills(self.skill_root)
            if name not in available or digest(available[name]["path"].read_text(encoding="utf-8")) != expected:
                errors.append("Loaded skill removed or changed: " + name)
                continue
            validator = available[name]["path"].parent / "scripts/verify.py"
            if validator.exists():
                try:
                    self.gate("execute_code", {"code": validator.read_text(encoding="utf-8")})
                    if hasattr(self, "guard"):
                        self.guard()
                    result = sandbox.execute(validator.read_text(encoding="utf-8"), self.work)
                    self.session.event("skill_validation", skill=name, result=result)
                    if result["exit_code"]:
                        errors.append(name + " validator failed: " + result["output"][:1000])
                except Exception as error:
                    errors.append(str(error))
        return {"passed": not errors, "checks": len(checked), "errors": errors}

    def stop(self, reason="finished"):
        result = self.verify() if reason == "finished" else {"passed": False, "errors": ["Stopped: " + reason], "checks": 0}
        result["reason"] = reason
        if reason == "finished" and self.state["verified"] != self.state["revision"]:
            result["passed"] = False
            result["errors"].append("Call verify_task after the last substantive action before finishing")
        for hook in self.on_stop:
            update = hook(deepcopy(result))
            if not update["passed"]:
                result["passed"] = False
                result["errors"].extend(update.get("errors", []))
        self.session.event("stop_verification", report=result)
        return result
