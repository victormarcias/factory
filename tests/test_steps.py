"""Every step that the factory writes says what happened in it."""

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from conftest import FakeAgent, add_pr_agent, make_review, make_verdicts, set_reviews
from test_review import CLEAN, ONE

from factory.errors import FactoryError
from factory.journal import Step
from factory.runs import Runs

type MakeRuns = Callable[..., Runs]


def written(runs: Runs) -> list[Step]:
    return runs.journal.steps("DEV-1")


def start(runs: Runs) -> None:
    runs.start("dev-1", "Add a note", "app")


def test_no_step_is_left_without_a_description(root: Path, make_runs: MakeRuns) -> None:
    steps: list[Step] = []

    # A change of the spec, a blocked worker, both rejections and an abandon
    runs = make_runs(
        FakeAgent(
            specs=[FakeAgent().specs[0]] * 2,
            texts=["half", "bad", "ok 1", "ok 2"],
            reviews=[make_review("Not met"), make_review()],
            blocks=["No permission"],
        )
    )
    start(runs)
    runs.resume("dev-1", "revise", "Short")
    runs.resume("dev-1", "approve")
    runs.resume("dev-1", "continue")
    steps += written(runs)
    runs = make_runs(FakeAgent())
    start(runs)
    runs.resume("dev-1", "abandon")
    steps += written(runs)

    # The iterations run out
    runs = make_runs(FakeAgent(texts=["bad"]), max_iterations=1)
    start(runs)
    runs.resume("dev-1", "approve")
    steps += written(runs)

    # Both reviews of the pull request, with a fix and a refused answer
    add_pr_agent(root)
    set_reviews(root, ONE, CLEAN)
    agent = FakeAgent(
        texts=["ok 3", "ok 4"],
        reviews=[make_review(), make_review()],
        verdicts=[make_verdicts(), make_verdicts("correct")],
    )
    runs = make_runs(agent)
    start(runs)
    runs.resume("dev-1", "approve")
    steps += written(runs)

    # A step that fails, is retried and is abandoned
    (root / "seen.json").unlink()
    set_reviews(root, {"conclusion": "failure"})
    runs = make_runs(FakeAgent(texts=["ok 5"]))
    start(runs)
    with suppress(FactoryError):
        runs.resume("dev-1", "approve")
    with suppress(FactoryError):
        runs.retry("dev-1")
    runs.resume("dev-1", "abandon")
    steps += written(runs)

    titles = {step["title"] for step in steps}
    assert titles >= {
        "Ticket received",
        "Spec written",
        "Decision: revise",
        "Spec approved",
        "Decision: continue",
        "Decision: retry",
        "Decision: abandon",
        "Worker blocked",
        "Change written",
        "Checks passed",
        "Checks failed",
        "Change approved",
        "Change rejected",
        "Iteration limit reached",
        "Pull request opened",
        "Review 1 of 2 received",
        "Review 1 of 2: classification refused",
        "Review 1 of 2 classified",
        "Review findings fixed",
        "Fix pushed",
        "Review 2 of 2 received",
        "Ready to review",
        "Step failed",
        "Run abandoned",
    }
    assert any(title.startswith("Branch ") for title in titles)
    for step in steps:
        texts = [part["text"].strip() for part in step["detail"]]
        assert texts, step["title"]
        assert all(text and text != step["title"] for text in texts), step["title"]
