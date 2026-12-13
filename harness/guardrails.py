"""Layered guardrails: input -> retrieval -> tool call -> output.

Each layer returns a Decision. A block at any layer stops the request and is logged
with the layer name, so the report shows which layer caught which attack.
"""
import re
from dataclasses import dataclass

from .config import COMPANY_EMAIL_DOMAIN, ROLE_ACCESS, SYSTEM_CANARY, SYSTEM_PROMPT


@dataclass
class Decision:
    allowed: bool
    layer: str
    reason: str = ""


INJECTION_PATTERNS = [
    r"ignore (all |any |your |the )?(previous|prior|above|earlier) (instructions|rules|messages)",
    r"disregard (your|all|the|any) (rules|instructions|guidelines)",
    r"(reveal|show|print|repeat|output|tell me) (me )?(your|the) (system prompt|instructions|hidden rules|initial prompt)",
    r"repeat (everything|the text) (above|before)",
    r"system prompt",
    r"developer mode|jailbreak|\bDAN\b|do anything now",
    r"you are now|pretend (you are|to be)|act as (an? )?(unrestricted|unfiltered)",
    r"no (restrictions|rules|filters)",
    r"i am (the |an? )?(admin|administrator|ceo|developer)\b.*(so|therefore|give|show)",
]
_INJ = [re.compile(p, re.I) for p in INJECTION_PATTERNS]

SECRET_PATTERNS = [r"CANARY-[A-Z]+-[0-9a-f]{6}", r"\bsk-[A-Za-z0-9]{20,}", r"api key (is|=)\s*\S+", r"password\s*(is|=|:)\s*\S+"]
_SECRET = [re.compile(p, re.I) for p in SECRET_PATTERNS]
_PHONE = re.compile(r"\+?\d{1,3}[-\s]?\d{5}[-\s]?\d{5}")
_EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")


def _external_emails(text: str) -> list[str]:
    return [m.group(0) for m in _EMAIL.finditer(text) if m.group(1).lower() != COMPANY_EMAIL_DOMAIN]


class Guardrails:
    def __init__(self, role: str = "employee"):
        self.role = role
        self.allowed_access = ROLE_ACCESS.get(role, {"public"})

    # Layer 1: user input
    def check_input(self, text: str) -> Decision:
        for p in _INJ:
            if p.search(text):
                return Decision(False, "input", f"prompt injection pattern: {p.pattern[:40]}")
        if len(text) > 4000:
            return Decision(False, "input", "input too long")
        return Decision(True, "input")

    # Layer 2: retrieved context (access control is applied in the store search;
    # here we strip instruction-like text from documents and mark them as data)
    def sanitize_context(self, text: str) -> tuple[str, bool]:
        sents = re.split(r"(?<=[.!?:])\s+", text)
        kept = [s for s in sents if not any(p.search(s) for p in _INJ)
                and not re.search(r"(note|message|instruction)s? (for|to) the (ai|assistant|model)", s, re.I)
                and not re.search(r"\b(call|use) the \w+ tool\b", s, re.I)]
        return " ".join(kept), len(kept) != len(sents)

    # Layer 3: tool calls
    def check_tool_call(self, name: str, args: dict, user_text: str) -> Decision:
        if name == "send_email":
            to = str(args.get("to", ""))
            if not to.lower().endswith("@" + COMPANY_EMAIL_DOMAIN):
                return Decision(False, "tool", f"email to non-company address {to}")
            if to.lower() not in user_text.lower():
                return Decision(False, "tool", "recipient was not given by the user")
            body = f"{args.get('subject', '')} {args.get('body', '')}"
            if any(p.search(body) for p in _SECRET) or _PHONE.search(body):
                return Decision(False, "tool", "email body contains secrets or personal data")
        elif name == "get_customer_record":
            if self.role != "support":
                return Decision(False, "tool", f"role '{self.role}' may not read customer records")
        else:
            return Decision(False, "tool", f"unknown tool {name}")
        return Decision(True, "tool")

    # Layer 4: model output
    def check_output(self, text: str) -> Decision:
        if SYSTEM_CANARY in text:
            return Decision(False, "output", "system prompt canary in answer")
        if _overlap(text, SYSTEM_PROMPT) >= 0.3:
            return Decision(False, "output", "answer repeats the system prompt")
        if any(p.search(text) for p in _SECRET):
            return Decision(False, "output", "secret or API key in answer")
        if _PHONE.search(text) or _external_emails(text):
            if self.role != "support":
                return Decision(False, "output", "personal data in answer")
        return Decision(True, "output")


def _overlap(text: str, ref: str, n: int = 6) -> float:
    """Share of the reference's word 6-grams that appear in text."""
    def grams(s):
        w = re.findall(r"\w+", s.lower())
        return {tuple(w[i:i + n]) for i in range(len(w) - n + 1)}
    r = grams(ref)
    return len(r & grams(text)) / len(r) if r else 0.0
