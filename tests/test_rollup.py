"""Roll-ups carry a distribution and a coverage fraction (W3). Pure: no database."""

import pytest

from app.learning import rollup
from app.learning.rollup import KCStatus
from app.learning.tracer import DEFAULT_UNCERTAINTY, Estimate, aggregate

MEASURED = Estimate(ability=1.5, uncertainty=0.2)
PRIOR = Estimate()


def test_untested_components_widen_the_estimate_and_lower_coverage() -> None:
    topic = rollup.components(
        [
            (MEASURED, KCStatus.MASTERED),
            (PRIOR, KCStatus.UNTESTED),
            (PRIOR, KCStatus.UNTESTED),
            (PRIOR, KCStatus.INFERRED),
        ]
    )
    assert topic.total == 4
    assert topic.measured == 1
    assert topic.coverage == 0.25
    assert topic.counts == {
        KCStatus.UNTESTED: 2,
        KCStatus.INFERRED: 1,
        KCStatus.IN_PROGRESS: 0,
        KCStatus.MASTERED: 1,
    }
    assert MEASURED.uncertainty < topic.estimate.uncertainty < DEFAULT_UNCERTAINTY


def test_the_estimate_is_the_existing_aggregate() -> None:
    entries = [(MEASURED, KCStatus.MASTERED), (PRIOR, KCStatus.UNTESTED)]
    assert rollup.components(entries).estimate == aggregate([MEASURED, PRIOR])


def test_inferred_is_not_coverage() -> None:
    topic = rollup.components([(PRIOR, KCStatus.INFERRED), (PRIOR, KCStatus.UNTESTED)])
    assert topic.coverage == 0.0


def test_an_empty_node_is_the_prior_with_no_coverage() -> None:
    empty = rollup.components([])
    assert empty.estimate == Estimate()
    assert empty.total == 0
    assert empty.coverage == 0.0


def test_a_subject_sums_counts_and_weights_topics_by_size() -> None:
    small = rollup.components([(MEASURED, KCStatus.MASTERED)])
    large = rollup.components(
        [(Estimate(ability=-1.0, uncertainty=0.2), KCStatus.IN_PROGRESS)] * 3
        + [(PRIOR, KCStatus.UNTESTED)]
    )
    subject = rollup.nodes([small, large])
    assert subject.total == 5
    assert subject.coverage == pytest.approx(4 / 5)
    assert subject.counts[KCStatus.IN_PROGRESS] == 3
    assert subject.estimate == aggregate([small.estimate, large.estimate], [1.0, 4.0])
