"""The starting probe's search, and the choice of next component (W7). Pure: no database."""

import itertools
import uuid

import pytest

from app.learning.lesson_plan import (
    Edge,
    StepDict,
    build_initial_steps,
    horizon_extension,
    next_component,
    revise_steps,
)
from app.learning.lesson_plan import ScaffoldingHints as Hints
from app.learning.starting_point import (
    MAX_QUESTIONS,
    MISSES_TO_SETTLE,
    Answer,
    Graph,
    frontier,
    next_question,
)


def _ids(n: int) -> list[uuid.UUID]:
    return [uuid.UUID(int=i + 1) for i in range(n)]


def _chain(n: int) -> tuple[list[uuid.UUID], Graph]:
    ids = _ids(n)
    return ids, Graph(ids, list(itertools.pairwise(ids)))


def _run(graph: Graph, knows: set[uuid.UUID], **kw: list[uuid.UUID]) -> list[Answer]:
    """Probe a learner who can do exactly ``knows``."""
    answers: list[Answer] = []
    while (kc_id := next_question(graph, answers, **kw)) is not None:
        answers.append(Answer(kc_id, kc_id in knows))
    return answers


def _start(graph: Graph, answers: list[Answer]) -> uuid.UUID:
    known = frontier(graph, answers).known
    return next(k for k in graph.order if k not in known)


def test_the_first_question_is_midway_to_the_goal() -> None:
    ids, graph = _chain(10)  # nine prerequisites, then the goal
    assert next_question(graph, []) == ids[4]


def test_a_pass_moves_toward_the_goal_and_a_miss_moves_down() -> None:
    ids, graph = _chain(10)
    up = next_question(graph, [Answer(ids[4], True)])
    down = next_question(graph, [Answer(ids[4], False)])
    assert up is not None and down is not None
    assert ids.index(up) > 4 > ids.index(down)


def test_what_the_learner_said_they_know_raises_the_first_question() -> None:
    ids, graph = _chain(10)
    first = next_question(graph, [], likely=[ids[4]])
    assert first is not None and ids.index(first) > 4
    # Missing all of that, the search comes back below what they said.
    missed = [Answer(ids[5], False)]
    again = next_question(graph, missed, likely=[ids[4]])
    assert again is not None and ids.index(again) <= 4


@pytest.mark.parametrize("n", [1, 2, 3, 6, 10, 30, 80])
def test_the_probe_is_bounded_and_starts_sensibly_at_both_extremes(n: int) -> None:
    ids, graph = _chain(n)
    nothing = _run(graph, set())
    assert len(nothing) <= MISSES_TO_SETTLE
    assert _start(graph, nothing) == ids[0]

    everything = _run(graph, set(ids))
    assert len(everything) <= MAX_QUESTIONS
    if n <= 32:
        assert _start(graph, everything) == ids[-1]  # the goal itself, which is never skipped
    assert ids[-1] not in {a.kc_id for a in everything}


@pytest.mark.parametrize("knows", range(20))
def test_nothing_the_learner_lacks_is_passed_over(knows: int) -> None:
    ids, graph = _chain(20)
    answers = _run(graph, set(ids[:knows]))
    assert len(answers) <= MAX_QUESTIONS
    assert frontier(graph, answers).known <= set(ids[:knows])


def test_an_undecided_component_is_taught_rather_than_skipped() -> None:
    a, b, c, d, goal = _ids(5)  # four separate prerequisites of one goal
    graph = Graph([a, b, c, d, goal], [(k, goal) for k in (a, b, c, d)])
    found = frontier(graph, [Answer(a, True), Answer(b, False)])
    assert found.known == {a}
    assert found.undecided == (c, d)


def test_a_subject_with_no_prerequisites_is_not_probed() -> None:
    assert next_question(Graph(_ids(4), []), []) is None


# --- next component ---------------------------------------------------------------


def test_next_component_skips_the_known_and_the_not_ready() -> None:
    known, ready, not_ready = _ids(3)
    edges = [Edge(known, ready), Edge(ready, not_ready)]
    assert next_component([known, ready, not_ready], edges, known=[known]) == ready


def test_next_component_prefers_one_that_builds_on_something() -> None:
    known, fresh_root, dependent = _ids(3)
    order = [known, fresh_root, dependent]
    assert next_component(order, [Edge(known, dependent)], known=[known]) == dependent


def test_next_component_leaves_the_probably_known_for_later() -> None:
    base, likely, uncertain = _ids(3)
    edges = [Edge(base, likely), Edge(base, uncertain)]
    order = [base, likely, uncertain]
    assert next_component(order, edges, known=[base], likely=[likely]) == uncertain


def test_next_component_is_none_when_everything_is_known() -> None:
    ids = _ids(2)
    assert next_component(ids, [], known=ids) is None


# --- in the plan ------------------------------------------------------------------


def _active(steps: list[StepDict]) -> str:
    return next(s["kc_id"] for s in steps if s["status"] == "active")


def _revise(steps: list[StepDict], **kw: object) -> list[StepDict]:
    args: dict = {
        "mastered_kc_ids": [],
        "due_review_kc_ids": [],
        "scaffolding": Hints(),
        "edges": [],
        **kw,
    }
    return revise_steps(steps, **args)


def test_a_placed_step_is_skipped_never_done_and_can_be_reopened() -> None:
    a, b = _ids(2)
    placed = _revise(build_initial_steps([a, b]), passed_over={a: "placed"}, edges=[Edge(a, b)])
    by_kc = {s["kc_id"]: s for s in placed}
    assert (by_kc[str(a)]["status"], by_kc[str(a)].get("passed_over")) == ("skipped", "placed")
    assert _active(placed) == str(b)
    again = _revise(placed, edges=[Edge(a, b)], choose_next=True)
    assert _active(again) == str(a)


def test_the_plan_does_not_switch_components_midway() -> None:
    root, known, dependent = _ids(3)
    edges = [Edge(known, dependent)]
    steps = _revise(build_initial_steps([root, known, dependent]), edges=edges)
    assert _active(steps) == str(root)
    # `known` finishing elsewhere makes `dependent` the better pick, but `root` is under way.
    assert _active(_revise(steps, mastered_kc_ids=[known], edges=edges)) == str(root)
    done = _revise(steps, mastered_kc_ids=[known, root], edges=edges)
    assert _active(done) == str(dependent)


def test_an_easy_component_is_jumped_unless_it_is_the_last_one() -> None:
    a, b = _ids(2)
    steps = _revise(build_initial_steps([a, b]))
    jumped = _revise(steps, passed_over={a: "easy"}, test_out_kc_ids=[a])
    first = next(s for s in jumped if s["kc_id"] == str(a))
    assert (first["status"], first.get("passed_over")) == ("skipped", "easy")
    assert first.get("offer_test_out") is True
    assert _active(jumped) == str(b)
    last = _revise(jumped, passed_over={a: "easy", b: "easy"}, test_out_kc_ids=[a, b])
    assert _active(last) == str(b)
    assert next(s for s in last if s["kc_id"] == str(a))["status"] == "skipped"


def test_mastering_a_passed_over_component_closes_it_as_done() -> None:
    a, b = _ids(2)
    steps = _revise(build_initial_steps([a, b]), passed_over={a: "placed"})
    done = _revise(steps, passed_over={a: "placed"}, mastered_kc_ids=[a])
    assert next(s for s in done if s["kc_id"] == str(a))["status"] == "done"


def test_skipped_steps_leave_room_for_the_rest_of_the_goal() -> None:
    a, b, c = _ids(3)
    steps = _revise(build_initial_steps([a, b]), passed_over={a: "placed"})
    assert horizon_extension([str(k) for k in (a, b, c)], steps, max_open_steps=2) == [str(c)]
