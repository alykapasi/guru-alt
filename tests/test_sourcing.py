"""The pure sourcing rules, and what a search costs (W6)."""

import pytest

from app.learning import evidence, sourcing
from app.learning.sourcing import Grounding, SourceTier
from app.llm.pricing import SEARCH_FEE_USD, price_usd
from app.llm.types import Usage


@pytest.mark.parametrize(
    ("url", "tier", "site"),
    [
        ("https://en.wikipedia.org/wiki/Tone", SourceTier.REFERENCE, "wikipedia.org"),
        ("https://www.britannica.com/topic/x", SourceTier.REFERENCE, "britannica.com"),
        ("https://ling.uchicago.edu/x", SourceTier.TRUSTED, "uchicago.edu"),
        ("https://www.soas.ac.uk/x", SourceTier.TRUSTED, "soas.ac.uk"),
        ("https://www.nature.com/articles/x", SourceTier.TRUSTED, "nature.com"),
        ("https://someone.substack.com/p/x", SourceTier.WIDE, "substack.com"),
        # A name that only looks like a trusted one.
        ("https://wikipedia.org.example.com/x", SourceTier.WIDE, "example.com"),
        ("https://notwikipedia.org/x", SourceTier.WIDE, "notwikipedia.org"),
    ],
)
def test_a_page_keeps_the_tier_of_its_site(url: str, tier: SourceTier, site: str) -> None:
    assert sourcing.tier_of(url) is tier
    assert sourcing.site_of(url) == site


@pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///etc/passwd", "nonsense", ""])
def test_what_is_not_a_web_address_has_no_tier(url: str) -> None:
    assert sourcing.tier_of(url) is None


def test_each_depth_includes_the_ones_before_it() -> None:
    allowed = {d: [t for t in SourceTier if sourcing.within(t, d)] for d in SourceTier}
    assert [len(allowed[d]) for d in SourceTier] == [1, 2, 3]
    assert set(sourcing.REFERENCE_SITES) < set(sourcing.SITES_BY_DEPTH[SourceTier.TRUSTED])


@pytest.mark.parametrize(
    ("sources", "uploads", "state"),
    [
        ([], 0, Grounding.MODEL_ONLY),
        ([("wikipedia.org", "reference")], 0, Grounding.PARTLY),
        # Two pages of one site are one source.
        ([("wikipedia.org", "reference")] * 2, 0, Grounding.PARTLY),
        ([("wikipedia.org", "reference"), ("nature.com", "trusted")], 0, Grounding.SOURCED),
        # The wider web never makes a component fully sourced, however much of it there is.
        ([(f"blog{i}.com", "wide") for i in range(5)], 0, Grounding.PARTLY),
        ([], 1, Grounding.SOURCED),
    ],
)
def test_grounding(sources: list[tuple[str, str]], uploads: int, state: Grounding) -> None:
    assert sourcing.grounding(sources, uploads=uploads) is state


def test_an_unsourced_answer_counts_half_under_the_grader_factor() -> None:
    known = evidence.weigh(evidence.TRACER)
    unsourced = evidence.weigh(evidence.TRACER, unsourced=True)
    assert known.value == 1.0
    assert unsourced.value == evidence.UNSOURCED_WEIGHT
    assert unsourced.factors["grader"] == evidence.UNSOURCED_WEIGHT


def test_a_search_is_charged_its_fee_on_top_of_tokens() -> None:
    usage = Usage(input_tokens=1_000_000, searches=1)
    model = "anthropic/claude-haiku-4.5"
    assert price_usd("openrouter", model, usage) == pytest.approx(1.0 + SEARCH_FEE_USD)
    assert price_usd("openrouter", "someone/unpriced", usage) == SEARCH_FEE_USD
    assert price_usd("openrouter", "someone/unpriced", Usage(input_tokens=5)) is None
    assert price_usd("fake", "fake-1", usage) == 0.0
