"""Deterministic, offline provider for tests."""

import hashlib
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

from app.core.config import get_settings
from app.llm.meter import ProviderUnavailable
from app.llm.types import (
    ChatChunk,
    ChatMessage,
    ChatResponse,
    EmbedResult,
    SearchResponse,
    ToolCall,
    ToolDef,
    Usage,
    WebResult,
    text_of,
)


@dataclass(frozen=True)
class FakeTurn:
    """One scripted response: text and/or tool calls, for a scripted FakeProvider."""

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


class FakeProvider:
    """Echoes a canned reply, word by word, or plays back a scripted sequence of turns.

    No network, fully deterministic. Accepts multimodal messages (images) and still
    returns its canned reply — this is what lets vision-OCR paths be exercised offline.
    """

    name = "fake"
    supports_embeddings = True
    supports_search = True
    deterministic = True
    """Answers without a model. `app.core.release` refuses to start production with any role
    routed to a provider marked this way — see `DETERMINISTIC_PROVIDERS`."""

    def __init__(
        self,
        reply: str = "Hello from the fake tutor.",
        *,
        script: Sequence[FakeTurn] | None = None,
        refuse: ProviderUnavailable | None = None,
        refuse_calls: frozenset[str] = frozenset({"complete", "stream", "embed", "search"}),
        refuse_after_words: int = 0,
    ) -> None:
        self._reply = reply
        # Test-only: behave like a provider that is busy or down (S49), on the calls named — a
        # stream after refuse_after_words words.
        self._refuse = refuse
        self._refuse_calls = refuse_calls
        self._refuse_after_words = refuse_after_words
        # What a web search returns, and what the model says about it: a test sets both.
        self.web_results: list[WebResult] = []
        self.search_reply = "{}"
        self.searches_sent: list[tuple[str, tuple[str, ...]]] = []
        self._script = list(script) if script is not None else None
        self._call_index = 0
        # Test-only affordance: lets a test assert what a caller actually sent (e.g. that a
        # privacy boundary held) without a real provider to inspect. Populated by `complete`
        # only — nothing here is exercised outside tests, and `stream` has no test that needs
        # it. Named unlike the `calls`/`complete_calls` counters several subclasses in tests/
        # already define, so subclassing doesn't collide with this one's type.
        self.prompts_sent: list[tuple[str | None, Sequence[ChatMessage]]] = []

    def _refusal(self, call: str) -> ProviderUnavailable | None:
        return self._refuse if call in self._refuse_calls else None

    def _next_turn(self) -> FakeTurn:
        turn = (
            self._script[self._call_index]
            if self._script and self._call_index < len(self._script)
            else FakeTurn(text=self._reply)
        )
        self._call_index += 1
        return turn

    def _usage(self, messages: Sequence[ChatMessage], turn: FakeTurn) -> Usage:
        return Usage(
            input_tokens=sum(len(text_of(m.content).split()) for m in messages),
            output_tokens=len(turn.text.split()),
        )

    async def complete(
        self,
        *,
        model: str,
        messages: Sequence[ChatMessage],
        system: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[ToolDef] | None = None,
    ) -> ChatResponse:
        if (refusal := self._refusal("complete")) is not None:
            raise refusal
        self.prompts_sent.append((system, messages))
        turn = self._next_turn()
        return ChatResponse(
            content=turn.text,
            usage=self._usage(messages, turn),
            model=model,
            tool_calls=turn.tool_calls,
        )

    async def stream(
        self,
        *,
        model: str,
        messages: Sequence[ChatMessage],
        system: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[ToolDef] | None = None,
    ) -> AsyncIterator[ChatChunk]:
        turn = self._next_turn()
        refusal = self._refusal("stream")
        # Word by word, each word with the whitespace before it, so the streamed text joins
        # back into exactly the reply (line breaks included: a lesson's headings are lines).
        for i, word in enumerate(re.findall(r"\s*\S+", turn.text)):
            if refusal is not None and i == self._refuse_after_words:
                raise refusal
            yield ChatChunk(text=word)
        if refusal is not None:
            raise refusal
        yield ChatChunk(usage=self._usage(messages, turn), tool_calls=turn.tool_calls)

    async def search(
        self,
        *,
        model: str,
        query: str,
        system: str,
        sites: Sequence[str],
        max_results: int,
        max_tokens: int,
    ) -> SearchResponse:
        if (refusal := self._refusal("search")) is not None:
            raise refusal
        self.searches_sent.append((query, tuple(sites)))
        return SearchResponse(
            content=self.search_reply,
            results=self.web_results[:max_results],
            usage=Usage(input_tokens=len(query.split()), searches=1),
        )

    async def embed(self, *, model: str, texts: Sequence[str]) -> EmbedResult:
        if (refusal := self._refusal("embed")) is not None:
            raise refusal
        # Match the configured embedding dim so fake vectors fit the pgvector column.
        dim = get_settings().embed_dim
        return EmbedResult(
            vectors=[self._vec(t, dim) for t in texts],
            # One "token" per word, as the fake's chat usage counts — enough for a test to assert
            # that embedding usage reached accounting at all.
            usage=Usage(input_tokens=sum(len(t.split()) for t in texts)),
        )

    @staticmethod
    def _vec(text: str, dim: int) -> list[float]:
        digest = hashlib.sha256(text.encode()).digest()
        return [digest[i % len(digest)] / 255.0 for i in range(dim)]
