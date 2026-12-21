"""The provider interface every backend implements."""

from collections.abc import AsyncIterator, Sequence
from typing import Protocol, runtime_checkable

from app.llm.types import ChatChunk, ChatMessage, ChatResponse, EmbedResult, SearchResponse, ToolDef


@runtime_checkable
class LLMProvider(Protocol):
    """A chat + embeddings backend. Implementations translate to/from their SDK.

    ``supports_embeddings`` is declared rather than discovered: not every chat backend has an
    embeddings API (Anthropic does not), and routing the EMBED role at one is a configuration
    mistake that should fail at startup, not on the first document a learner uploads.
    """

    name: str
    supports_embeddings: bool

    async def complete(
        self,
        *,
        model: str,
        messages: Sequence[ChatMessage],
        system: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[ToolDef] | None = None,
    ) -> ChatResponse: ...

    def stream(
        self,
        *,
        model: str,
        messages: Sequence[ChatMessage],
        system: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[ToolDef] | None = None,
    ) -> AsyncIterator[ChatChunk]: ...

    async def embed(self, *, model: str, texts: Sequence[str]) -> EmbedResult: ...


class SearchProvider(Protocol):
    """A provider that can also search the web (``supports_search``)."""

    async def search(
        self,
        *,
        model: str,
        query: str,
        system: str,
        sites: Sequence[str],
        max_results: int,
        max_tokens: int,
    ) -> SearchResponse: ...
