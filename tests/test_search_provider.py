"""What a source search sends to OpenRouter, and what it reads back (W6). No network: the reply
is in the shape their web-search documentation gives."""

import json

import httpx
from openai import AsyncOpenAI

from app.llm.providers.openai_compat import OpenAICompatProvider


def _provider(annotations: list[dict] | None, sent: list[dict]) -> OpenAICompatProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        message: dict = {"role": "assistant", "content": '{"components": []}'}
        if annotations is not None:
            message["annotations"] = annotations
        return httpx.Response(
            200,
            json={
                "id": "gen-1",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 5, "total_tokens": 45},
            },
        )

    provider = OpenAICompatProvider(
        name="openrouter",
        base_url="https://openrouter.invalid/api/v1",
        api_key="k",
        timeout=5.0,
        max_retries=0,
    )
    provider._client = AsyncOpenAI(
        base_url="https://openrouter.invalid/api/v1",
        api_key="k",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return provider


async def _search(provider: OpenAICompatProvider, sites: list[str]):
    return await provider.search(
        model="m", query="Tones", system="s", sites=sites, max_results=10, max_tokens=500
    )


async def test_one_search_limited_to_the_sites_asked_for() -> None:
    sent: list[dict] = []
    await _search(_provider([], sent), ["wikipedia.org"])
    assert sent[0]["plugins"] == [
        {"id": "web", "engine": "exa", "max_results": 10, "include_domains": ["wikipedia.org"]}
    ]


async def test_the_wider_web_sends_no_site_limit() -> None:
    sent: list[dict] = []
    await _search(_provider([], sent), [])
    assert "include_domains" not in sent[0]["plugins"][0]


async def test_cited_pages_come_back_and_the_search_is_counted() -> None:
    cited = {
        "url": "https://en.wikipedia.org/wiki/Tone",
        "title": "Tone",
        "content": "Pitch that changes meaning.",
        "start_index": 0,
        "end_index": 4,
    }
    bare = {"url": "https://example.com/a", "title": "", "start_index": 0, "end_index": 0}
    found = await _search(
        _provider([{"type": "url_citation", "url_citation": c} for c in (cited, bare)], []), []
    )
    assert [(r.url, r.title, r.excerpt) for r in found.results] == [
        ("https://en.wikipedia.org/wiki/Tone", "Tone", "Pitch that changes meaning."),
        ("https://example.com/a", "https://example.com/a", ""),
    ]
    assert (found.usage.searches, found.usage.input_tokens) == (1, 40)


async def test_a_reply_with_no_citations_finds_nothing() -> None:
    assert (await _search(_provider(None, []), [])).results == []
