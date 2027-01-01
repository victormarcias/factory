"""Runs the script of the page with a log inside, on a minimal document."""

import json
import re
import subprocess
from typing import Any
from xml.etree import ElementTree

from factory.dashboard import PAGE
from factory.settings import ROOT

STAGES = [
    "Spec",
    "Worker",
    "Checks",
    "Pre-Review",
    "Code Review",
    "Ready for Approval",
]

# Only what the script of the page uses
DOCUMENT = """
class Node {
  constructor(tag) {
    Object.assign(this, { tag, children: [], dataset: {}, className: "" });
    this.own = "";
    this.classList = {
      toggle: (name, on) => {
        const names = new Set(this.className.split(" ").filter(Boolean));
        names[on ? "add" : "delete"](name);
        this.className = [...names].join(" ");
      },
    };
  }
  set textContent(text) { this.own = text; }
  get textContent() {
    return this.own + this.children.map((child) => child.textContent).join("");
  }
  append(...nodes) { this.children.push(...nodes); }
  prepend(node) { this.children.unshift(node); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute() {}
  matches(selector) {
    return this.className.split(" ").includes(selector.slice(1));
  }
  querySelectorAll(selector) {
    return this.children.flatMap((child) => [
      ...(selector === child.tag || child.matches(selector) ? [child] : []),
      ...child.querySelectorAll(selector),
    ]);
  }
}
const nodes = {};
const document = {
  getElementById: (id) => (nodes[id] ??= new Node("div")),
  createElement: (tag) => new Node(tag),
};
const saved = new Map();
const localStorage = {
  getItem: (key) => saved.get(key) ?? null,
  setItem: (key, value) => saved.set(key, value),
};
"""

# Prints what the page shows, and what each stage leaves when it is chosen
REPORT = """
const buttons = nodes.stages.querySelectorAll("button");
const steps = nodes.steps.querySelectorAll(".step");
const chosen = {};
for (const button of buttons) {
  button.onclick();
  chosen[button.dataset.stage] = steps
    .filter((step) => !step.hidden)
    .map((step) => step.textContent);
  button.onclick();
}
console.log(JSON.stringify({
  buttons: buttons.map((button) => ({
    name: button.own,
    lines: button.children.map((child) => [child.tag, child.textContent]),
    className: button.className,
  })),
  steps: steps.map((step) => ({
    stage: step.dataset.stage,
    className: step.className,
    hidden: step.hidden,
    text: step.textContent,
  })),
  chosen,
}));
"""


def show(log: dict[str, Any]) -> dict[str, Any]:
    match = re.search(r"<script>\n(.*)</script>", PAGE.read_text(), re.DOTALL)
    assert match
    window = f"const window = {{ LOG: {json.dumps(log)} }};"
    program = "\n".join([DOCUMENT, window, match[1], REPORT])
    result = subprocess.run(
        ["node", "-"], input=program, capture_output=True, text=True, check=True
    )
    return json.loads(result.stdout)


def make_log(steps: list[dict[str, Any]], **values: object) -> dict[str, Any]:
    state = {"ticket": "DEV-1", "run": "a", "status": "delivered", "stage": ""}
    numbered = [{**step, "id": number} for number, step in enumerate(steps, 1)]
    return {**state, **values, "pause": None, "steps": numbered}


def make_step(stage: str, title: str) -> dict[str, Any]:
    return {"time": 1, "stage": stage, "title": title, "detail": [], "url": ""}


def test_the_chain_has_a_box_for_each_review() -> None:
    shown = show(make_log([]))

    assert [button["name"] for button in shown["buttons"]] == STAGES
    lines = {button["name"]: button["lines"] for button in shown["buttons"]}
    assert lines["Pre-Review"] == [["small", "local"]]
    assert lines["Code Review"] == [["small", "GitHub"]]
    assert lines["Checks"] == []


def test_a_log_with_the_old_stage_shows_all_its_steps() -> None:
    old = {
        "Change approved": "Pre-Review",
        "Change rejected": "Pre-Review",
        "Pull request opened": "Code Review",
        "Review received": "Code Review",
        "Review classified": "Code Review",
        "Fix pushed": "Code Review",
        "Step failed": "Code Review",
    }
    shown = show(make_log([make_step("Reviewer", title) for title in old]))

    assert len(shown["steps"]) == len(old)
    assert not any(step["hidden"] for step in shown["steps"])
    for step in shown["steps"]:
        assert step["className"] in {"step client", "step review"}
    for stage in ("Pre-Review", "Code Review"):
        titles = [title for title, new in old.items() if new == stage]
        found = shown["chosen"][stage]
        assert len(found) == len(titles)
        assert all(any(title in text for text in found) for title in titles)


def test_an_old_run_cut_at_its_review_marks_the_code_review() -> None:
    steps = [make_step("Reviewer", "Review received")]
    shown = show(make_log(steps, status="stopped", stage="Reviewer"))

    now = [b["name"] for b in shown["buttons"] if "now" in b["className"].split()]
    assert now == ["Code Review"]


def test_the_demo_uses_the_stages_of_the_page() -> None:
    fixture = json.loads((ROOT / "demo" / "fixtures" / "run.json").read_text())
    steps = fixture["steps"]

    assert {step["stage"] for step in steps} == set(STAGES)
    titles = [step["title"] for step in steps]
    assert "Review 1 of 2 received" in titles
    assert "Review 2 of 2 received" in titles
    for step in steps:
        if step["stage"] == "Pre-Review" or " of 2 " in step["title"]:
            assert step["detail"][0]["label"] == "What it checks"


def test_the_diagram_shows_the_new_flow() -> None:
    root = ElementTree.parse(ROOT / "docs" / "flow.svg").getroot()
    texts = [text.text or "" for text in root.iter("{http://www.w3.org/2000/svg}text")]

    for box, second in (("Pre-Review", "local"), ("Code Review", "GitHub")):
        assert texts[texts.index(box) + 1] == second
    shown = "\n".join(texts)
    assert "unmet criteria, weak tests, bugs" in shown
    assert "2 rounds, 2nd only verifies" in shown
    assert "Review effort: high" in shown
    assert "PR Agent" not in shown
