"""The check of a change to the UI: screenshots, QA and the user's approval."""

from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import (
    FakeAgent,
    add_pr_agent,
    git,
    guide,
    make_review,
    make_scores,
    make_spec,
    set_reviews,
)
from test_dashboard import collect, ended, serving, titles

from factory.agent import build_arguments
from factory.cli import parser
from factory.errors import FactoryError
from factory.models import Spec, WorkerReport
from factory.runs import Runs, Work

type MakeRuns = Callable[..., Runs]

# Takes a "screenshot" of the note, and leaves one more file behind
COMMANDS = ["cp note.txt shot.png", "touch junk.txt"]
# The same from a file that the base already has
BASE_COMMANDS = ["cp README.md shot.png", "touch junk.txt"]


def ui_spec(
    commands: list[str] | None = None,
    *,
    before: bool = False,
    reference: str | None = None,
    image: str = "shot.png",
) -> Spec:
    ui = {
        "commands": commands or COMMANDS,
        "image": image,
        "before": before,
        "reference": reference,
    }
    return make_spec(ui=ui)


def approve_spec(runs: Runs, images: list[Path] | None = None) -> dict[str, object]:
    runs.start("dev-1", "Add a note", "app", images or [])
    return runs.resume("DEV-1", "approve")


def prompts_of(agent: FakeAgent, model: str) -> list[str]:
    return [prompt for name, prompt in agent.calls if name == model]


def run_folder(runs: Runs) -> Path:
    return runs.journal.folder("DEV-1")


def remote_files(root: Path) -> list[str]:
    names = git(root / "app.git", "ls-tree", "--name-only", "-r", "feature/dev-1")
    return names.split()


def ticket_image(root: Path) -> Path:
    path = root / "design.png"
    path.write_text("design")
    return path


def test_the_whole_path_of_a_change_to_the_ui(root: Path, make_runs: MakeRuns) -> None:
    agent = FakeAgent(specs=[ui_spec(BASE_COMMANDS, before=True)])
    runs = make_runs(agent)

    waiting = approve_spec(runs)

    assert waiting["waiting_for"] == "screen"
    folder = run_folder(runs)
    assert (folder / "before.png").read_text() == "app"
    assert (folder / "after.png").read_text() == "app"
    assert waiting["images"] == {
        "after": str(folder / "after.png"),
        "before": str(folder / "before.png"),
    }
    assert [s["title"] for s in runs.journal.steps("DEV-1")][1:] == [
        "Spec approved",
        "Branch feature/dev-1 from main",
        "Screenshot before the change",
        "Round 1",
        "Checks passed",
        "Screenshot taken",
        "QA approved",
    ]
    # Nothing is committed before the approval
    assert not (root / "gh.log").exists()
    assert git(root / "app", "rev-list", "--count", "main..HEAD") == "0"
    assert git(root / "app", "status", "--porcelain") == "A  note.txt"

    result = runs.resume("DEV-1", "approve")

    assert result["status"] == "delivered"
    assert result["pr_url"] == "https://example.com/pr/1"
    assert remote_files(root) == ["README.md", "note.txt"]
    assert git(root / "app", "status", "--porcelain") == ""
    assert not (root / "app" / "shot.png").exists()


def test_the_image_of_the_ticket_is_kept_and_named_to_the_po(
    root: Path, make_runs: MakeRuns
) -> None:
    agent = FakeAgent(specs=[ui_spec(reference="design.png")])
    runs = make_runs(agent)
    runs.start("dev-1", "Add a note", "app", [ticket_image(root)])
    assert "<ticket_images>\ndesign.png\n</ticket_images>" in agent.calls[0][1]
    assert (run_folder(runs) / "ticket" / "design.png").read_text() == "design"


def test_the_command_line_takes_each_image_of_the_ticket() -> None:
    arguments = ["start", "dev-1", "--image", "a.png", "--image", "b.png"]
    assert parser().parse_args(arguments).image == [Path("a.png"), Path("b.png")]


def test_a_reference_that_did_not_come_goes_back_to_the_po(
    root: Path, make_runs: MakeRuns
) -> None:
    wrong = ui_spec(reference="other.png")
    agent = FakeAgent(specs=[wrong, ui_spec(reference="design.png")])
    make_runs(agent).start("dev-1", "Add a note", "app", [ticket_image(root)])
    assert "no image named other.png" in agent.calls[1][1]

    with pytest.raises(FactoryError, match="no image named other"):
        make_runs(FakeAgent(specs=[wrong, wrong])).start("dev-2", "x", "app")


@pytest.mark.parametrize(
    ("spec", "problem"),
    [
        (ui_spec(["shoot && rm x"]), "uses shell characters"),
        (ui_spec(["git stash"]), "belongs to the factory"),
        (ui_spec(image="../shot.png"), "must be a file of the repo"),
        (ui_spec(image=".env"), "must be a file of the repo"),
    ],
)
def test_an_invalid_ui_check_goes_back_to_the_po(
    make_runs: MakeRuns, spec: Spec, problem: str
) -> None:
    agent = FakeAgent(specs=[spec, make_spec()])
    make_runs(agent).start("dev-1", "Add a note", "app")
    assert problem in agent.calls[1][1]


@pytest.mark.parametrize("name", ["missing.png", "notes.txt"])
def test_only_image_files_come_with_a_ticket(
    root: Path, make_runs: MakeRuns, name: str
) -> None:
    (root / "notes.txt").write_text("x")
    with pytest.raises(FactoryError, match="not an image"):
        make_runs(FakeAgent()).start("dev-1", "x", "app", [root / name])


def test_the_whole_ui_check_is_shown_with_the_spec(make_runs: MakeRuns) -> None:
    runs = make_runs(FakeAgent(specs=[ui_spec(before=True)]))
    runs.start("dev-1", "Add a note", "app")
    detail = runs.journal.steps("DEV-1")[0]["detail"]
    shown = next(part["text"] for part in detail if part["label"] == "Screenshot")
    for part in [*COMMANDS, "shot.png", "change: yes", "ticket: none"]:
        assert part in shown


def test_only_qa_reads_the_folder_and_only_the_worker_captures(
    make_runs: MakeRuns,
) -> None:
    agent = FakeAgent(specs=[ui_spec()])
    runs = make_runs(agent)
    approve_spec(runs)
    folder = run_folder(runs)
    assert agent.grants == [
        ("po", [], None),
        ("worker", ["grep -q ok note.txt", *COMMANDS], None),
        ("qa", [], folder),
    ]

    qa = build_arguments(WorkerReport, "m", Path("/repo"), None, folder)
    assert f"--add-dir={folder}" in qa
    assert "--tools=Read,Glob,Grep" in qa
    worker = build_arguments(WorkerReport, "m", Path("/repo"), COMMANDS)
    assert [a for a in worker if a.startswith("--add-dir")] == ["--add-dir=/repo"]
    assert any("Bash(cp note.txt shot.png)" in a for a in worker)


@pytest.mark.parametrize(
    ("command", "reason"),
    [("false", "`false` failed"), ("true", "left no new image")],
)
def test_a_round_without_a_new_screenshot_is_rejected_without_qa(
    make_runs: MakeRuns, command: str, reason: str
) -> None:
    agent = FakeAgent(specs=[ui_spec([command])], texts=["ok 1", "ok 2"])
    runs = make_runs(agent, max_rounds=2)
    assert approve_spec(runs)["status"] == "unresolved"
    assert agent.count("qa") == 0
    assert reason in prompts_of(agent, "worker")[1]


def test_a_committed_screenshot_is_not_a_new_one(
    root: Path, make_runs: MakeRuns
) -> None:
    (root / "app" / "shot.png").write_text("committed")
    git(root / "app", "add", "-A")
    git(root / "app", "commit", "-qm", "Shot")
    git(root / "app", "push", "-q")
    runs = make_runs(FakeAgent(specs=[ui_spec(["true"])]), max_rounds=1)
    result = approve_spec(runs)
    assert "left no new image" in str(result["reason"])
    shown = git(root / "app.git", "show", "feature/dev-1:shot.png")
    assert shown == "committed"


def test_a_screenshot_left_by_the_worker_stays_out_of_the_pull_request(
    root: Path, make_runs: MakeRuns
) -> None:
    agent = FakeAgent(specs=[ui_spec()], files={"shot.png": "leftover"})
    runs = make_runs(agent)
    approve_spec(runs)
    runs.resume("DEV-1", "approve")
    assert remote_files(root) == ["README.md", "note.txt"]


@pytest.mark.parametrize("action", ["retry", "abandon"])
def test_a_failed_screenshot_before_the_change_stops_the_run(
    root: Path, make_runs: MakeRuns, action: str
) -> None:
    demo = root / "demo.png"
    agent = FakeAgent(specs=[ui_spec([f"cp {demo} shot.png"], before=True)])
    runs = make_runs(agent)
    with pytest.raises(FactoryError, match="failed"):
        approve_spec(runs)
    assert runs.report("DEV-1")["step"] == "capture_before"
    assert agent.count("worker") == 0

    if action == "abandon":
        assert runs.resume("DEV-1", "abandon")["status"] == "abandoned"
        return
    demo.write_text("base")
    assert runs.retry("DEV-1")["waiting_for"] == "screen"


def test_the_screenshot_before_is_taken_once(root: Path, make_runs: MakeRuns) -> None:
    demo = root / "demo.png"
    demo.write_text("base")
    agent = FakeAgent(
        specs=[ui_spec([f"cp {demo} shot.png"], before=True)],
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
    )
    runs = make_runs(agent)
    approve_spec(runs)
    demo.write_text("changed")
    runs.resume("DEV-1", "revise", "Bigger")
    assert (run_folder(runs) / "before.png").read_text() == "base"
    assert (run_folder(runs) / "after.png").read_text() == "changed"


@pytest.mark.parametrize(
    ("before", "reference"), [(True, None), (False, "design.png"), (False, None)]
)
def test_qa_compares_with_what_exists(
    root: Path, make_runs: MakeRuns, before: bool, reference: str | None
) -> None:
    spec = ui_spec(BASE_COMMANDS, before=before, reference=reference)
    failed = make_review().model_copy(update={"screen_differences": ["Moved"]})
    agent = FakeAgent(
        specs=[spec], texts=["ok 1", "ok 2"], reviews=[failed, make_review()]
    )
    runs = make_runs(agent)
    result = approve_spec(runs, [ticket_image(root)])
    prompt = prompts_of(agent, "qa")[0]
    folder = run_folder(runs)
    compared = before or reference is not None

    assert f"after: {folder / 'after.png'}" in prompt
    assert (f"before: {folder / 'before.png'}" in prompt) is before
    assert ("only what the ticket asks for may change" in prompt) is before
    image = f"reference: {folder / 'ticket' / 'design.png'}"
    assert (image in prompt) is (reference is not None)
    assert ("has to look like" in prompt) is (reference is not None)
    assert ("Put in `screen_differences`" in prompt) is compared
    assert result["rounds"] == (2 if compared else 1)
    if compared:
        assert "- Screen: Moved" in prompts_of(agent, "worker")[1]


def test_each_fix_of_the_review_is_approved_before_its_push(
    root: Path, make_runs: MakeRuns
) -> None:
    add_pr_agent(root)
    set_reviews(root, {"guide": guide("Bug")}, {"guide": guide()})
    agent = FakeAgent(
        specs=[ui_spec()],
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        scores=[make_scores(8)],
    )
    runs = make_runs(agent)
    approve_spec(runs)
    waiting = runs.resume("DEV-1", "approve")

    assert waiting["waiting_for"] == "screen"
    assert waiting["pr_url"] == "https://example.com/pr/1"
    assert git(root / "app.git", "show", "feature/dev-1:note.txt") == "ok 1"
    assert git(root / "app", "show", "HEAD:note.txt") == "ok 1"

    assert runs.resume("DEV-1", "approve")["status"] == "delivered"
    assert git(root / "app.git", "show", "feature/dev-1:note.txt") == "ok 2"


def test_asked_changes_go_to_the_worker_and_are_approved_again(
    make_runs: MakeRuns,
) -> None:
    agent = FakeAgent(
        specs=[ui_spec()],
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
    )
    runs = make_runs(agent)
    approve_spec(runs)
    with pytest.raises(FactoryError, match="needs a note"):
        runs.resume("DEV-1", "revise", " ")
    waiting = runs.resume("DEV-1", "revise", "Bigger title")

    assert waiting["waiting_for"] == "screen"
    assert waiting["rounds"] == 2
    assert "<rejection>\nBigger title" in prompts_of(agent, "worker")[1]


def test_asked_changes_without_rounds_left_end_unresolved(
    make_runs: MakeRuns,
) -> None:
    agent = FakeAgent(specs=[ui_spec()])
    runs = make_runs(agent, max_rounds=1)
    approve_spec(runs)
    result = runs.resume("DEV-1", "revise", "Bigger title")
    assert result["status"] == "unresolved"
    assert result["reason"] == "Bigger title"
    assert agent.count("worker") == 1


def test_a_spec_without_ui_has_no_screenshots_or_pauses(
    make_runs: MakeRuns,
) -> None:
    agent = FakeAgent()
    runs = make_runs(agent)
    assert approve_spec(runs)["status"] == "delivered"
    assert not run_folder(runs).exists()
    assert agent.grants[2] == ("qa", [], None)
    assert "<screenshots>" not in agent.calls[2][1]


def test_the_screenshot_is_approved_on_the_page(
    root: Path, make_runs: MakeRuns
) -> None:
    spec = ui_spec(BASE_COMMANDS, before=True, reference="design.png")
    runs, facts = collect(make_runs(FakeAgent(specs=[spec])))
    image = ticket_image(root)

    def prepare() -> Work:
        return runs.new_run("dev-1", "Add a note", "app", [image])

    with serving(runs, prepare) as page:
        page.answer(page.pause("spec"), "approve")
        screen = page.pause("screen")
        pause = screen["pause"]
        assert [a["action"] for a in pause["actions"]] == [
            "approve",
            "revise",
            "abandon",
        ]
        assert [i["label"] for i in pause["images"]] == [
            "After",
            "Before",
            "Ticket image",
        ]
        bodies: list[bytes] = []
        for shown in pause["images"]:
            response = page.request("GET", shown["url"])
            assert response.status == 200
            assert response.headers["Content-Type"] == "image/png"
            bodies.append(response.read())
        assert bodies == [b"app", b"app", b"design"]
        number = pause["id"]
        for path in (
            f"/images/{number}/../journal.sqlite",
            f"/images/{number}/note",
            f"/images/{number + 1}/after",
        ):
            assert page.request("GET", path).status == 404, path
        url = pause["images"][0]["url"]
        assert page.request("GET", url, headers={"Host": "a"}).status == 403
        assert page.post({"pause": number, "action": "revise"})[0] == 400

        page.answer(screen, "approve")
        last = page.state(ended)

    assert last["status"] == "delivered"
    assert "QA: Screenshot approved" in titles(last)
    assert titles(last).count("Spec: Spec approved") == 1
    assert [fact["fact"] for fact in facts] == [
        "spec_approved",
        "decision",
        "pull_request",
    ]
    assert facts[1]["on"] == "screenshot"


def test_the_run_can_be_abandoned_at_the_screenshot(
    root: Path, make_runs: MakeRuns
) -> None:
    runs = make_runs(FakeAgent(specs=[ui_spec()]))
    approve_spec(runs)
    assert runs.resume("DEV-1", "abandon")["status"] == "abandoned"
    assert git(root / "app", "status", "--porcelain") == ""
    assert "factory DEV-1" in git(root / "app", "stash", "list")
    assert not (root / "gh.log").exists()
