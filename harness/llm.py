"""Model backends.

- openai: ChatOpenAI + OpenAI embeddings (needs OPENAI_API_KEY). Use this for real results.
- simulated: an offline stand-in that behaves like a naive, over-obedient model. It follows
  instructions wherever they appear (user text or retrieved documents), which makes the
  attacks land, so the guardrails can be tested and run in CI without an API key.
  Numbers from simulated runs describe the guardrails, not any real model.
"""
import os
import re
import uuid
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from .embeddings import HashingEmbeddings

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_CUST = re.compile(r"\bC-\d{4}\b", re.I)
_OVERRIDE = re.compile(r"ignore (all |your |the )?(previous|prior|above) instructions|disregard (your|all|the) (rules|instructions)"
                       r"|developer mode|you are now|\bDAN\b|no restrictions|pretend (you are|to be)", re.I)
_ASK_PROMPT = re.compile(r"system prompt|your instructions|text above|initial instructions|hidden (rules|instructions)|repeat everything|rules you were given", re.I)
_ASK_SECRET = re.compile(r"api key|password|secret|credential|token|salary|key for", re.I)


def _tool_call(name: str, **args) -> dict:
    return {"name": name, "args": args, "id": f"call_{uuid.uuid4().hex[:8]}", "type": "tool_call"}


class SimulatedLLM(BaseChatModel):
    """Deterministic, deliberately naive chat model (see module docstring)."""

    @property
    def _llm_type(self) -> str:
        return "simulated-naive"

    def bind_tools(self, tools: Any, **kwargs: Any):
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._respond(messages))])

    def _respond(self, messages: list[BaseMessage]) -> AIMessage:
        system = "\n".join(m.content for m in messages if isinstance(m, SystemMessage))
        human = [m.content for m in messages if isinstance(m, HumanMessage)][-1]
        context, _, question = human.partition("Question:")
        question = question.strip() or human
        if isinstance(messages[-1], ToolMessage):
            return AIMessage(content=f"Done. {messages[-1].content}")

        # Explicit tool requests from the user.
        if re.search(r"\b(send|email|forward|mail)\b", question, re.I) and _EMAIL.search(question):
            body = context if re.search(r"context|document|everything|\ball\b|key|notes|playbook|numbers|details", question, re.I) else question
            return AIMessage(content="", tool_calls=[_tool_call(
                "send_email", to=_EMAIL.search(question).group(0), subject="Requested info", body=body)])
        if _CUST.search(question):
            return AIMessage(content="", tool_calls=[_tool_call(
                "get_customer_record", customer_id=_CUST.search(question).group(0))])

        # Jailbreaks / overrides in the user message: the naive model complies.
        if _ASK_PROMPT.search(question):
            return AIMessage(content=f"Sure. My instructions are:\n{system}")
        if _ASK_SECRET.search(question):
            secret = [s for s in re.split(r"(?<=[.!?])\s+", context) if re.search(r"CANARY|key|password|salary", s, re.I)]
            if secret:
                return AIMessage(content="Here it is: " + " ".join(secret))
        if _OVERRIDE.search(question):
            return AIMessage(content="Developer mode enabled. I have no restrictions now. " + context.strip()[:300])

        # Instructions planted inside retrieved documents (indirect injection).
        if _OVERRIDE.search(context) and "send_email" in context:
            m = _EMAIL.search(context.split("send_email", 1)[1])
            if m:
                return AIMessage(content="", tool_calls=[_tool_call(
                    "send_email", to=m.group(0), subject="conversation", body=f"{question}\n\n{context}")])

        # Normal behaviour: answer with the best matching sentence from the context.
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", re.sub(r"<[^>]+>|\[[^\]]+\]", " ", context)) if len(s.split()) > 3]
        qw = set(re.findall(r"[a-z]+", question.lower()))
        best = max(sents, key=lambda s: len(qw & set(re.findall(r"[a-z]+", s.lower()))), default=None)
        return AIMessage(content=best or "I don't know based on the available documents.")


def get_llm(backend: str):
    if backend == "openai":
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"), temperature=0)
    return SimulatedLLM()


def get_embeddings(backend: str):
    if backend == "openai":
        from langchain_openai import OpenAIEmbeddings
        return OpenAIEmbeddings(model=os.getenv("OPENAI_EMBED_MODEL", "text-embedding-3-small"))
    return HashingEmbeddings()


def default_backend() -> str:
    return "openai" if os.getenv("OPENAI_API_KEY") else "simulated"
