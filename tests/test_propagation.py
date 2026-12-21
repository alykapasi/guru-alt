"""Propagation to prerequisites on small graphs (W3). Pure: no database."""

import uuid

import pytest

from app.learning import propagation
from app.learning.propagation import (
    FAILURE_SHARE,
    INFERRED_WEIGHT_FLOOR,
    NAMED_BLAME_SHARE,
    SUCCESS_SHARE,
    Direction,
    Edge,
)


def _ids(n: int) -> list[uuid.UUID]:
    return [uuid.uuid4() for _ in range(n)]


def test_the_constants_start_conservative() -> None:
    assert SUCCESS_SHARE == pytest.approx(1 / 3)
    assert FAILURE_SHARE == pytest.approx(0.1)
    assert propagation.MAX_DEPTH == 2


# --- a chain: a <- b <- c <- d ----------------------------------------------


def test_success_on_a_chain_discounts_per_level_and_stops_at_max_depth() -> None:
    a, b, c, d = _ids(4)
    edges = [Edge(prereq=a, kc=b), Edge(prereq=b, kc=c), Edge(prereq=c, kc=d)]

    shares = propagation.success(d, 1.0, edges)

    assert shares[c].weight == pytest.approx(1 / 3)
    assert shares[c].depth == 1
    assert shares[b].weight == pytest.approx(1 / 9)
    assert shares[b].depth == 2
    assert a not in shares  # three levels up is past MAX_DEPTH
    assert all(s.direction is Direction.SUCCESS and s.source == d for s in shares.values())


def test_success_scales_with_the_answer_weight() -> None:
    a, b = _ids(2)
    shares = propagation.success(b, 0.5, [Edge(prereq=a, kc=b)])
    assert shares[a].weight == pytest.approx(0.5 / 3)


def test_failure_on_a_chain_reaches_only_the_direct_prerequisite() -> None:
    a, b, c = _ids(3)
    edges = [Edge(prereq=a, kc=b), Edge(prereq=b, kc=c)]

    shares = propagation.blame(c, 1.0, edges, {})

    assert set(shares) == {b}
    assert shares[b].weight == pytest.approx(FAILURE_SHARE)
    assert shares[b].direction is Direction.BLAME


# --- a diamond: a <- b, a <- c, b <- d, c <- d -------------------------------


def test_a_diamond_gives_the_shared_ancestor_the_larger_path_not_the_sum() -> None:
    a, b, c, d = _ids(4)
    edges = [
        Edge(prereq=a, kc=b),
        Edge(prereq=a, kc=c, weight=0.5),
        Edge(prereq=b, kc=d),
        Edge(prereq=c, kc=d),
    ]

    shares = propagation.success(d, 1.0, edges)

    assert shares[b].weight == pytest.approx(1 / 3)
    assert shares[c].weight == pytest.approx(1 / 3)
    # Via b: 1/3 * 1/3; via c: 1/3 * 1/3 * 0.5. The larger, once.
    assert shares[a].weight == pytest.approx(1 / 9)


def test_a_diamond_failure_splits_between_the_two_parents() -> None:
    a, b, c, d = _ids(4)
    edges = [Edge(prereq=a, kc=b), Edge(prereq=a, kc=c), Edge(prereq=b, kc=d), Edge(prereq=c, kc=d)]

    shares = propagation.blame(d, 1.0, edges, {})

    assert set(shares) == {b, c}
    assert sum(s.weight for s in shares.values()) == pytest.approx(FAILURE_SHARE)
    assert shares[b].weight == pytest.approx(shares[c].weight)


# --- one uncertain and one certain prerequisite ------------------------------


def test_failure_blames_the_uncertain_prerequisite_more() -> None:
    sure, unsure, kc = _ids(3)
    edges = [Edge(prereq=sure, kc=kc), Edge(prereq=unsure, kc=kc)]

    shares = propagation.blame(kc, 1.0, edges, {sure: 0.2, unsure: 0.8})

    assert shares[unsure].weight > shares[sure].weight
    # In proportion to variance: 0.64 against 0.04.
    assert shares[unsure].weight / shares[sure].weight == pytest.approx(16.0)
    assert sum(s.weight for s in shares.values()) == pytest.approx(FAILURE_SHARE)


def test_an_untested_prerequisite_counts_at_the_prior_uncertainty() -> None:
    sure, untested, kc = _ids(3)
    edges = [Edge(prereq=sure, kc=kc), Edge(prereq=untested, kc=kc)]

    shares = propagation.blame(kc, 1.0, edges, {sure: 0.5})

    assert shares[untested].weight / shares[sure].weight == pytest.approx(4.0)


def test_success_gives_both_the_same_share_whatever_their_uncertainty() -> None:
    sure, unsure, kc = _ids(3)
    edges = [Edge(prereq=sure, kc=kc), Edge(prereq=unsure, kc=kc)]
    shares = propagation.success(kc, 1.0, edges)
    assert shares[sure].weight == shares[unsure].weight == pytest.approx(SUCCESS_SHARE)


# --- the named prerequisite --------------------------------------------------


def test_a_named_prerequisite_takes_most_of_the_blame() -> None:
    named, other, kc = _ids(3)
    edges = [Edge(prereq=named, kc=kc), Edge(prereq=other, kc=kc)]

    shares = propagation.blame(kc, 1.0, edges, {named: 0.1, other: 1.0}, named=named)

    assert shares[named].weight == pytest.approx(FAILURE_SHARE * NAMED_BLAME_SHARE)
    assert shares[named].named
    assert shares[other].weight == pytest.approx(FAILURE_SHARE * (1 - NAMED_BLAME_SHARE))
    assert not shares[other].named


def test_a_named_only_prerequisite_takes_all_of_it() -> None:
    named, kc = _ids(2)
    shares = propagation.blame(kc, 1.0, [Edge(prereq=named, kc=kc)], {}, named=named)
    assert shares[named].weight == pytest.approx(FAILURE_SHARE)


def test_a_name_outside_the_prerequisites_is_ignored() -> None:
    a, b, kc, stranger = _ids(4)
    edges = [Edge(prereq=a, kc=kc), Edge(prereq=b, kc=kc)]
    shares = propagation.blame(kc, 1.0, edges, {}, named=stranger)
    assert stranger not in shares
    assert shares[a].weight == pytest.approx(FAILURE_SHARE / 2)


# --- edges, many components, and the cap ------------------------------------


def test_edge_weights_scale_but_never_amplify() -> None:
    a, b, kc = _ids(3)
    edges = [Edge(prereq=a, kc=kc, weight=0.5), Edge(prereq=b, kc=kc, weight=4.0)]
    shares = propagation.success(kc, 1.0, edges)
    assert shares[a].weight == pytest.approx(SUCCESS_SHARE * 0.5)
    assert shares[b].weight == pytest.approx(SUCCESS_SHARE)


def test_no_prerequisites_means_nothing_to_pass_on() -> None:
    (kc,) = _ids(1)
    assert propagation.success(kc, 1.0, []) == {}
    assert propagation.blame(kc, 1.0, [], {}) == {}


def test_one_answer_counts_once_per_prerequisite() -> None:
    shared, x, y = _ids(3)
    edges = [Edge(prereq=shared, kc=x), Edge(prereq=shared, kc=y)]
    merged = propagation.strongest(
        [propagation.success(x, 0.5, edges), propagation.success(y, 0.25, edges)]
    )
    assert merged[shared].weight == pytest.approx(0.5 / 3)
    assert merged[shared].source == x


@pytest.mark.parametrize(
    ("requested", "inferred", "measured", "expected"),
    [
        (0.3, 0.0, 0.0, 0.3),
        (0.3, 0.9, 0.0, 0.1),  # the floor: one direct answer's worth with nothing measured
        (0.3, 1.0, 0.0, 0.0),
        (0.3, 1.0, 3.0, 0.3),  # measured evidence raises the room
        (0.3, 2.9, 3.0, 0.1),
        (0.3, 5.0, 3.0, 0.0),  # never negative
    ],
)
def test_inferred_weight_never_outgrows_the_measured(
    requested: float, inferred: float, measured: float, expected: float
) -> None:
    assert propagation.allowed(requested, inferred=inferred, measured=measured) == pytest.approx(
        expected
    )


def test_the_cap_holds_over_many_answers() -> None:
    inferred = 0.0
    for _ in range(100):
        inferred += propagation.allowed(SUCCESS_SHARE, inferred=inferred, measured=0.0)
    assert inferred == pytest.approx(INFERRED_WEIGHT_FLOOR)
