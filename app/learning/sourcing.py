"""What stands behind a component, and how far a search for more may go (W6).

A component is *sourced*, *partly sourced* or *model knowledge only*. The state is worked out
from what is attached to it, never stored, so it changes the moment a source lands.

The search depth is the learner's choice (``search_depth`` in the settings catalog). Each depth
includes the ones before it, and every page found keeps the tier it came from.

Pure: no database, network or settings. The domain lists are a starting point, not a verdict on
sites that are missing: anything not listed counts as the wider web.
"""

from collections.abc import Iterable, Sequence
from enum import StrEnum
from urllib.parse import urlsplit


class SourceTier(StrEnum):
    """How reliable the site a page came from is, most reliable first."""

    REFERENCE = "reference"
    """An encyclopedia or a dictionary."""
    TRUSTED = "trusted"
    """A university, journal, museum, library, government or open textbook."""
    WIDE = "wide"
    """Anything else."""


class Grounding(StrEnum):
    SOURCED = "sourced"
    PARTLY = "partly_sourced"
    MODEL_ONLY = "model_only"


class SearchState(StrEnum):
    """Where the search for a topic's sources got to."""

    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"
    OFF = "off"
    """Search is not set up on this deployment."""


REFERENCE_SITES: tuple[str, ...] = (
    "wikipedia.org",
    "britannica.com",
    "plato.stanford.edu",
    "iep.utm.edu",
    "scholarpedia.org",
    "encyclopedia.com",
    "worldhistory.org",
    "merriam-webster.com",
)

TRUSTED_SITES: tuple[str, ...] = (
    "openstax.org",
    "libretexts.org",
    "ocw.mit.edu",
    "khanacademy.org",
    "nature.com",
    "science.org",
    "jstor.org",
    "arxiv.org",
    "cambridge.org",
    "academic.oup.com",
    "sciencedirect.com",
    "springer.com",
    "ncbi.nlm.nih.gov",
    "nih.gov",
    "nasa.gov",
    "loc.gov",
    "si.edu",
    "metmuseum.org",
    "britishmuseum.org",
    "who.int",
    "unesco.org",
    "harvard.edu",
    "stanford.edu",
    "yale.edu",
    "ox.ac.uk",
    "cam.ac.uk",
)

_TRUSTED_SUFFIXES = (".edu", ".gov", ".mil", ".museum")
_TRUSTED_SECOND_LEVEL = ("ac", "edu", "gov")
"""``ac.uk``, ``edu.au``, ``gov.in``: a country's academic and government names."""

SITES_BY_DEPTH: dict[SourceTier, tuple[str, ...]] = {
    SourceTier.REFERENCE: REFERENCE_SITES,
    SourceTier.TRUSTED: REFERENCE_SITES + TRUSTED_SITES,
    SourceTier.WIDE: (),
}
"""The sites a search at each depth is limited to. Empty is no limit."""

_ORDER = tuple(SourceTier)


def host_of(url: str) -> str | None:
    """The site a web address belongs to, without ``www``, or ``None`` if it is not one."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or "." not in host:
        return None
    return host.removeprefix("www.")


def _under(host: str, sites: Iterable[str]) -> str | None:
    return next((s for s in sites if host == s or host.endswith(f".{s}")), None)


def tier_of(url: str) -> SourceTier | None:
    """The tier of the site at ``url``; ``None`` when it is not a web address."""
    host = host_of(url)
    if host is None:
        return None
    if _under(host, REFERENCE_SITES):
        return SourceTier.REFERENCE
    labels = host.split(".")
    if (
        _under(host, TRUSTED_SITES)
        or host.endswith(_TRUSTED_SUFFIXES)
        or (len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _TRUSTED_SECOND_LEVEL)
    ):
        return SourceTier.TRUSTED
    return SourceTier.WIDE


def site_of(url: str) -> str:
    """The name two pages of one publisher share, so they are not counted as two sources."""
    host = host_of(url) or ""
    if known := _under(host, REFERENCE_SITES + TRUSTED_SITES):
        return known
    labels = host.split(".")
    keep = 3 if len(labels[-1]) == 2 and len(labels) >= 3 and len(labels[-2]) <= 3 else 2
    return ".".join(labels[-keep:])


def within(tier: SourceTier, depth: SourceTier) -> bool:
    """Whether a search at ``depth`` may keep a page of ``tier``."""
    return _ORDER.index(tier) <= _ORDER.index(depth)


def grounding(sources: Sequence[tuple[str, str]], *, uploads: int = 0) -> Grounding:
    """The state of a component with these ``(site, tier)`` sources and this many passages of
    the learner's own material. Two separate reliable sites agree on more than one does, and
    the wider web never makes a component fully sourced however many pages it gives."""
    if uploads > 0:
        return Grounding.SOURCED
    reliable = {site for site, tier in sources if tier != SourceTier.WIDE}
    if len(reliable) >= 2:
        return Grounding.SOURCED
    return Grounding.PARTLY if sources else Grounding.MODEL_ONLY
