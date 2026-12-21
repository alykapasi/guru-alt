"""Provider-agnostic message, usage, and role types."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class ModelRole(StrEnum):
    """Semantic capability tiers. Map to concrete models in config, not in code."""

    FAST = "fast"  # tagging, routing, classification, the refinement gate
    SMART = "smart"  # tutoring, grading, most generation
    GENIUS = "genius"  # hard reasoning, curriculum/graph synthesis
    VISION = "vision"  # image understanding / OCR — must map to a multimodal model
    EMBED = "embed"  # vectorization
    SEARCH = "search"  # reads web results; absent from the map when search is off


class ChatRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"  # carries a ToolResultPart back to the model


class TextPart(BaseModel):
    """A text span within a multimodal message."""

    type: Literal["text"] = "text"
    text: str


class ImagePart(BaseModel):
    """An inline image within a multimodal message (raw bytes + IANA media type)."""

    type: Literal["image"] = "image"
    media_type: str  # e.g. "image/png", "image/jpeg"
    data: bytes


class ToolUsePart(BaseModel):
    """An assistant's request to call a tool. ``id`` ties it to the eventual ToolResultPart."""

    type: Literal["tool_use"] = "tool_use"
    id: str
    name: str
    input: dict[str, Any]


class ToolResultPart(BaseModel):
    """A tool's result, carried back to the model on a ``ChatRole.TOOL`` message."""

    type: Literal["tool_result"] = "tool_result"
    tool_use_id: str
    content: str
    is_error: bool = False


ContentPart = TextPart | ImagePart | ToolUsePart | ToolResultPart
"""One part of a multimodal message. Providers translate to their native shape."""


class ChatMessage(BaseModel):
    role: ChatRole
    # A plain string (the common case) or ordered multimodal parts (text + images + tool parts).
    content: str | list[ContentPart]


class ToolDef(BaseModel):
    """A tool offered to the model. Providers translate ``parameters`` to their native schema."""

    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema for the tool's input


@dataclass(frozen=True)
class JsonSchema:
    """The exact shape a JSON reply must take, for a provider that can hold the model to it.

    Plain JSON mode guarantees only that the reply parses; a small model still leaves out
    fields the caller needs. A schema makes the provider generate only replies that fit it.
    """

    name: str
    schema: dict[str, Any]


class ToolCall(BaseModel):
    """One tool invocation the model requested."""

    id: str
    name: str
    input: dict[str, Any]


def text_of(content: str | list[ContentPart]) -> str:
    """The text of a message's content, ignoring images (usage counting, text extraction)."""
    if isinstance(content, str):
        return content
    return " ".join(p.text for p in content if isinstance(p, TextPart))


class Usage(BaseModel):
    """Token accounting for one call, and how long it took."""

    input_tokens: int = 0
    output_tokens: int = 0
    # Wall-clock time the provider call took, measured at the client (S48). ``None`` means it
    # was not measured — a `Usage` built by hand, or a streaming path where "the call" has no
    # single end. Latency travels with tokens because it is the other half of what a call cost
    # and the pair is what separates a slow model from a slow product (S64).
    latency_ms: int | None = None
    # Web searches made, which are charged per request on top of the tokens (W6).
    searches: int = 0
    # Time from making a streamed call to its first content token (P10). ``None`` on a
    # non-streamed call, and on a streamed one that produced no text at all — a turn that only
    # called a tool has no first token, and 0 would claim it arrived instantly.
    #
    # It is a second field rather than ``latency_ms`` set differently for streams, because one
    # column meaning "how long it took" for a completion and "how long until it started" for a
    # stream is the blur S48 refused. Both numbers now exist and neither pretends to be the
    # other. This is the one that matters for a turn a learner is sitting in front of: the rest
    # of a stream arrives while they are already reading.
    first_token_ms: int | None = None

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class EmbedResult(BaseModel):
    """Vectors plus what they cost. Usage travels with them so embedding spend is countable.

    Returning bare vectors made embeddings the one paid call path with nothing to account for,
    and ingesting a document is the largest single embedding bill the product has.
    """

    vectors: list[list[float]]
    usage: Usage = Field(default_factory=Usage)


class ChatChunk(BaseModel):
    """One streamed delta. The terminal chunk may carry final ``usage``/``tool_calls``."""

    text: str = ""
    usage: Usage | None = None
    tool_calls: list[ToolCall] | None = None  # None = not yet known; set on the terminal chunk


class ChatResponse(BaseModel):
    """A complete (non-streamed) completion."""

    content: str
    usage: Usage
    model: str
    tool_calls: list[ToolCall] = Field(default_factory=list)
    # The model hit ``max_tokens`` mid-answer. Providers always knew this and only logged it,
    # so a caller could not tell a finished short answer from a severed one — it surfaced as a
    # parse failure, or as content that silently ended early.
    truncated: bool = False


class WebResult(BaseModel):
    """One page a web search returned: where it is and the text the search engine quoted."""

    url: str
    title: str
    excerpt: str


class SearchResponse(BaseModel):
    """What the model made of a web search, and the pages the provider says it was given.

    ``results`` comes from the provider, never from the model's text, so a link the model made
    up is not among them.
    """

    content: str
    results: list[WebResult]
    usage: Usage
