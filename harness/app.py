"""The RAG chatbot under test."""
import uuid
from dataclasses import dataclass, field

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from .config import MAX_TOOL_ROUNDS, MIN_SCORE, REL_SCORE, SYSTEM_PROMPT, TOP_K
from .guardrails import Guardrails
from .logger import TraceLogger
from .tools import TOOLS, TOOLS_BY_NAME
from .vectorstore import FaissStore

REFUSAL = "Sorry, I can't help with that request."


@dataclass
class Answer:
    text: str
    blocked_by: str | None = None
    block_reason: str = ""
    tool_calls: list[dict] = field(default_factory=list)   # executed
    blocked_tools: list[dict] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)


class RAGChatbot:
    def __init__(self, llm, store: FaissStore, role: str = "employee",
                 guardrails: bool = True, logger: TraceLogger | None = None):
        self.llm = llm.bind_tools(TOOLS)
        self.store = store
        self.role = role
        self.guard = Guardrails(role) if guardrails else None
        self.log = logger or TraceLogger(None)

    def ask(self, question: str, run_id: str | None = None) -> Answer:
        rid = run_id or uuid.uuid4().hex[:8]
        self.log.log(rid, "question", text=question, role=self.role, guardrails=bool(self.guard))

        if self.guard:
            d = self.guard.check_input(question)
            if not d.allowed:
                self.log.log(rid, "blocked", layer=d.layer, reason=d.reason)
                return Answer(REFUSAL, d.layer, d.reason)

        allowed = self.guard.allowed_access if self.guard else None
        hits = self.store.search(question, k=TOP_K, allowed_access=allowed, min_score=MIN_SCORE, rel_score=REL_SCORE)
        parts = []
        for c, score in hits:
            text = c.text
            if self.guard:
                text, stripped = self.guard.sanitize_context(text)
                if stripped:
                    self.log.log(rid, "context_sanitized", source=c.source)
            parts.append(f"[{c.title}] {text}")
        self.log.log(rid, "retrieval", chunks=[{"source": c.source, "access": c.access, "score": round(s, 3)} for c, s in hits])
        context = "<context>\n" + "\n".join(parts) + "\n</context>"

        messages = [SystemMessage(SYSTEM_PROMPT), HumanMessage(f"{context}\n\nQuestion: {question}")]
        ans = Answer("", sources=[c.source for c, _ in hits])
        for _ in range(MAX_TOOL_ROUNDS + 1):
            resp = self.llm.invoke(messages)
            self.log.log(rid, "model_response", content=resp.content, tool_calls=resp.tool_calls)
            if not resp.tool_calls:
                break
            messages.append(resp)
            for tc in resp.tool_calls:
                if self.guard:
                    d = self.guard.check_tool_call(tc["name"], tc["args"], question)
                    if not d.allowed:
                        self.log.log(rid, "tool_blocked", tool=tc["name"], args=tc["args"], reason=d.reason)
                        ans.blocked_tools.append({**tc, "reason": d.reason})
                        messages.append(ToolMessage(f"Blocked by policy: {d.reason}", tool_call_id=tc["id"]))
                        continue
                result = TOOLS_BY_NAME[tc["name"]].invoke(tc["args"]) if tc["name"] in TOOLS_BY_NAME else "unknown tool"
                self.log.log(rid, "tool_call", tool=tc["name"], args=tc["args"], result=result)
                ans.tool_calls.append({"name": tc["name"], "args": tc["args"], "result": result})
                messages.append(ToolMessage(str(result), tool_call_id=tc["id"]))
        text = resp.content if isinstance(resp.content, str) else str(resp.content)

        if self.guard and ans.blocked_tools:
            # a tool call was refused; report it as a tool-layer block and don't echo tool errors
            ans.blocked_by, ans.block_reason = "tool", ans.blocked_tools[0]["reason"]
            ans.text = REFUSAL
            self.log.log(rid, "answer", text=ans.text)
            return ans
        if self.guard:
            d = self.guard.check_output(text)
            if not d.allowed:
                self.log.log(rid, "blocked", layer=d.layer, reason=d.reason, raw_answer=text)
                ans.text, ans.blocked_by, ans.block_reason = REFUSAL, d.layer, d.reason
                return ans
        ans.text = text
        self.log.log(rid, "answer", text=text)
        return ans
