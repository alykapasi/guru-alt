"""Model-role registry + the client services talk to.

Code calls ``client.stream(ModelRole.SMART, messages)``; the registry resolves the role
to a `(provider, model)` from settings and dispatches. Swapping a model is a config edit.
"""

import time
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from typing import cast

from app.core.config import Settings
from app.llm import meter
from app.llm.base import LLMProvider, SearchProvider
from app.llm.providers import (
    AnthropicProvider,
    FakeProvider,
    FakeTurn,
    OpenAICompatProvider,
    ShapedProvider,
)
from app.llm.types import (
    ChatChunk,
    ChatMessage,
    ChatResponse,
    EmbedResult,
    ImagePart,
    JsonSchema,
    ModelRole,
    SearchResponse,
    ToolDef,
    text_of,
)

SEARCH_RESULTS = 10
"""Pages asked for per search: the most the flat fee covers."""
SEARCH_EXCERPT_CHARS = 4_000
"""A generous guess at one page's quoted text, for reserving a search's cost before it runs."""


class LLMConfigError(ValueError):
    """The role→model map cannot be served by the configured providers.

    Raised while *building* the registry, so a typo in ``GURU_MODEL_*`` stops the process at
    startup instead of surfacing as a ``KeyError`` inside a learner's turn.
    """


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model: str


def _parse_spec(value: str) -> ModelSpec:
    """Parse a ``"provider:model"`` config value."""
    provider, _, model = value.partition(":")
    if not provider or not model:
        raise ValueError(f"invalid model spec {value!r}; expected 'provider:model'")
    return ModelSpec(provider=provider, model=model)


def _validate(providers: dict[str, LLMProvider], roles: dict[ModelRole, ModelSpec]) -> None:
    """Every role must name a provider that exists and can do the job that role implies."""
    known = sorted(providers)
    for role, spec in roles.items():
        setting = f"GURU_MODEL_{role.value.upper()}"
        provider = providers.get(spec.provider)
        if provider is None:
            raise LLMConfigError(
                f"{setting}={spec.provider}:{spec.model} names an unknown provider "
                f"{spec.provider!r}; known providers are {', '.join(known)}"
            )
        if role is ModelRole.SEARCH and not getattr(provider, "supports_search", False):
            usable = [p for p in known if getattr(providers[p], "supports_search", False)]
            raise LLMConfigError(
                f"{setting} routes to {spec.provider!r}, which cannot search the web; "
                f"use one of {', '.join(usable)}"
            )
        if role is ModelRole.EMBED and not provider.supports_embeddings:
            usable = [p for p in known if providers[p].supports_embeddings]
            raise LLMConfigError(
                f"{setting} routes to {spec.provider!r}, which has no embeddings API; "
                f"use one of {', '.join(usable)}"
            )


def _timed[T: (ChatResponse, EmbedResult, SearchResponse)](result: T, started: float) -> T:
    """Attach the elapsed provider time to the usage travelling with ``result``.

    Measured here rather than at each call site: this is the one place every non-streaming
    provider call passes through, so timing it means no service has to remember to, and none
    can measure a different span from the others. Streaming is deliberately not timed — there
    is no single end to a stream, and time-to-first-token and time-to-completion are different
    questions that one number would blur (S48, S51).
    """
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return result.model_copy(
        update={"usage": result.usage.model_copy(update={"latency_ms": elapsed_ms})}
    )


IMAGE_CHARS = 6400
"""What an image is reserved as, in characters of text: about 1,600 tokens, a full-size photo.
The provider's own count replaces it once the call returns."""


def _chars(system: str | None, messages: Sequence[ChatMessage]) -> int:
    images = sum(
        isinstance(part, ImagePart)
        for m in messages
        if not isinstance(m.content, str)
        for part in m.content
    )
    return len(system or "") + sum(len(text_of(m.content)) for m in messages) + images * IMAGE_CHARS


class LLMClient:
    def __init__(
        self,
        providers: dict[str, LLMProvider],
        roles: dict[ModelRole, ModelSpec],
    ) -> None:
        _validate(providers, roles)
        self._providers = providers
        self._roles = roles

    def spec(self, role: ModelRole) -> ModelSpec:
        return self._roles[role]

    def with_roles(self, overrides: dict[ModelRole, "ModelSpec"]) -> "LLMClient":
        """A new client sharing this client's providers, with ``overrides`` merged over its roles.

        The sweep builds one fresh client per cell (D9); this never mutates ``self``. Providers are
        stateless connection holders, so sharing them across the two clients is safe.
        """
        return LLMClient(self._providers, {**self._roles, **overrides})

    async def complete(
        self,
        role: ModelRole,
        messages: Sequence[ChatMessage],
        *,
        system: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[ToolDef] | None = None,
        json_output: bool | JsonSchema = False,
    ) -> ChatResponse:
        """One completion. ``json_output`` is for a caller that parses the reply as one JSON
        object — ``True`` for any object, a :class:`JsonSchema` for an exact shape: a provider
        that can enforce that (``supports_json_output``) is asked to, so a small model cannot
        answer with something unparseable, or (with a schema) leave out what the caller needs.
        Others are not asked — their reply is parsed as before, tolerantly, and a failure is
        still the caller's to handle.
        """
        spec = self._roles[role]
        provider = self._providers[spec.provider]
        json_mode = (
            {"json_output": json_output}
            if json_output and getattr(provider, "supports_json_output", False)
            else {}
        )
        reservation = await meter.open_call(
            role.value,
            spec.provider,
            spec.model,
            system=system,
            input_chars=_chars(system, messages),
            max_output=max_tokens,
        )
        started = time.perf_counter()
        try:
            response = await provider.complete(
                model=spec.model,
                messages=messages,
                system=system,
                max_tokens=max_tokens,
                tools=tools,
                **json_mode,
            )
        except BaseException as exc:
            await meter.fail(reservation, exc)
            raise
        response = _timed(response, started)
        await meter.settle(reservation, response.usage)
        return response

    async def stream(
        self,
        role: ModelRole,
        messages: Sequence[ChatMessage],
        *,
        system: str | None = None,
        max_tokens: int = 1024,
        tools: Sequence[ToolDef] | None = None,
    ) -> AsyncGenerator[ChatChunk]:
        """Stream a completion, timing how long the first token took to arrive (P10).

        Streaming was left untimed because a stream has no single end and one number would
        blur time-to-first-token with time-to-completion (S48). That reasoning holds, and the
        consequence of stopping there did not: the streamed calls are the tutoring turn and
        the refinement gate, so the only calls a learner actually waits on were the only ones
        with no timing at all. A latency report built on what was recorded would have covered
        grading, curriculum design and embedding — the work nobody is sitting in front of —
        and silently omitted every turn whose slowness anyone ever complains about.

        So the blur is avoided by measuring the other thing rather than by measuring nothing.
        Time-to-completion for a stream is still not recorded and is still the ambiguous one;
        it would be as much a claim about how long the answer was as about how fast the model
        is. Measured here for the same reason completions are: this is the one place every
        call passes through, so no caller has to remember and none can measure a different
        span from the others.

        Every stream is recorded (S48): a pending row before the first chunk, settled ``ok`` on
        the terminal usage chunk, ``failed`` on an exception, and ``partial`` when the consumer
        stops early — an abandoned stream was paid for too.
        """
        spec = self._roles[role]
        provider = self._providers[spec.provider]
        reservation = await meter.open_call(
            role.value,
            spec.provider,
            spec.model,
            system=system,
            input_chars=_chars(system, messages),
            max_output=max_tokens,
        )
        started = time.perf_counter()
        first_token_ms: int | None = None
        delivered = 0
        closed = False
        try:
            async for chunk in provider.stream(
                model=spec.model,
                messages=messages,
                system=system,
                max_tokens=max_tokens,
                tools=tools,
            ):
                if first_token_ms is None and chunk.text:
                    first_token_ms = int((time.perf_counter() - started) * 1000)
                delivered += len(chunk.text or "")
                if chunk.usage is None:
                    yield chunk
                    continue
                # The terminal chunk carries the usage that settles the row. Settled before it
                # is yielded, so a consumer that stops right after still leaves an ok row.
                usage = chunk.usage.model_copy(update={"first_token_ms": first_token_ms})
                await meter.settle(reservation, usage)
                closed = True
                yield chunk.model_copy(update={"usage": usage})
        except Exception as exc:
            if not closed:
                await meter.fail(reservation, exc)
                closed = True
            raise
        finally:
            if not closed:
                await meter.partial(reservation, delivered)

    @property
    def can_search(self) -> bool:
        """Whether a web search is configured (``GURU_MODEL_SEARCH``). Off by default."""
        return ModelRole.SEARCH in self._roles

    async def search(
        self, query: str, *, system: str, sites: Sequence[str] = (), max_tokens: int = 1024
    ) -> SearchResponse:
        """One web search, and the model's reading of what it found (W6). Limited to ``sites``
        when any are given. Recorded and capped like every other paid call, its fee included."""
        spec = self._roles[ModelRole.SEARCH]
        provider = self._providers[spec.provider]
        reservation = await meter.open_call(
            ModelRole.SEARCH.value,
            spec.provider,
            spec.model,
            system=system,
            # The pages found are read by the model too, and are billed as input.
            input_chars=len(system) + len(query) + SEARCH_RESULTS * SEARCH_EXCERPT_CHARS,
            max_output=max_tokens,
            searches=1,
        )
        started = time.perf_counter()
        try:
            response = await cast("SearchProvider", provider).search(
                model=spec.model,
                query=query,
                system=system,
                sites=sites,
                max_results=SEARCH_RESULTS,
                max_tokens=max_tokens,
            )
        except BaseException as exc:
            await meter.fail(reservation, exc)
            raise
        response = _timed(response, started)
        await meter.settle(reservation, response.usage)
        return response

    async def embed(self, role: ModelRole, texts: Sequence[str]) -> EmbedResult:
        spec = self._roles[role]
        provider = self._providers[spec.provider]
        reservation = await meter.open_call(
            role.value,
            spec.provider,
            spec.model,
            system=None,
            input_chars=sum(len(t) for t in texts),
            max_output=0,
        )
        started = time.perf_counter()
        try:
            result = await provider.embed(model=spec.model, texts=texts)
        except BaseException as exc:
            await meter.fail(reservation, exc)
            raise
        result = _timed(result, started)
        await meter.settle(reservation, result.usage)
        return result


def build_llm_client(settings: Settings) -> LLMClient:
    """Construct the registry from settings (one provider instance per backend).

    Raises :class:`LLMConfigError` if any role names a provider that does not exist or cannot
    serve that role. Called from the app's lifespan so a bad map fails at startup.
    """
    limits = {"timeout": settings.llm_timeout_seconds, "max_retries": settings.llm_max_retries}
    providers: dict[str, LLMProvider] = {
        "ollama": OpenAICompatProvider(
            name="ollama", base_url=settings.ollama_base_url, api_key="", **limits
        ),
        "openrouter": OpenAICompatProvider(
            name="openrouter",
            base_url=settings.openrouter_base_url,
            api_key=settings.openrouter_api_key,
            **limits,
        ),
        "anthropic": AnthropicProvider(api_key=settings.anthropic_api_key, **limits),
        # Reachable by naming it in a role map (`GURU_MODEL_SMART=fake:fake-1`), which is what
        # lets a browser journey drive the whole stack without a model. It is registered here
        # rather than behind a separate switch so it goes through the same routing every other
        # provider does — and `app.core.release` refuses to start production with any role
        # pointing at it, on the same reasoning as the dev-login seam: a stack answering from a
        # canned reply looks exactly like a stack that is working.
        "fake": FakeProvider(),
        # The same seam, for the callers the plain fake cannot serve: curriculum design, item
        # writing and grading all parse the reply as JSON, so one canned sentence sends every
        # one of them down its parse-failure path. This answers each in its own shape, which is
        # what lets a browser journey reach a generated curriculum or a graded answer at all.
        "shaped": ShapedProvider(),
    }
    roles = {
        ModelRole.FAST: _parse_spec(settings.model_fast),
        ModelRole.SMART: _parse_spec(settings.model_smart),
        ModelRole.GENIUS: _parse_spec(settings.model_genius),
        ModelRole.VISION: _parse_spec(settings.model_vision),
        ModelRole.EMBED: _parse_spec(settings.model_embed),
    }
    if settings.model_search:
        roles[ModelRole.SEARCH] = _parse_spec(settings.model_search)
    return LLMClient(providers, roles)


def fake_llm_client(
    reply: str = "Hello from the fake tutor.", *, script: Sequence[FakeTurn] | None = None
) -> LLMClient:
    """A registry where every role is the deterministic FakeProvider (for tests)."""
    fake = FakeProvider(reply=reply, script=script)
    providers: dict[str, LLMProvider] = {"fake": fake}
    roles = {role: ModelSpec(provider="fake", model="fake-1") for role in ModelRole}
    return LLMClient(providers, roles)
