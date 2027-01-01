"""Runs the script of the page with a log inside, on a minimal document."""

import json
import re
import subprocess
from typing import Any
from xml.etree import ElementTree

import pytest

from factory.dashboard import PAGE
from factory.settings import ROOT

STAGES = [
    "Spec",
    "Build",
    "Checks",
    "Pre-Review",
    "Code Review",
    "Approval",
]

# Only what the script of the page uses
DOCUMENT = """
class Node {
  constructor(tag) {
    Object.assign(this, { tag, children: [], dataset: {}, className: "" });
    this.attributes = {};
    this.style = {};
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
  // The boxes of the stages, side by side
  get offsetWidth() { return this.dataset.stage ? boxWidth : 0; }
  get offsetLeft() {
    const index = NAMES.indexOf(this.dataset.stage);
    return index < 0 ? 0 : index * (boxWidth + 22);
  }
  remove() {
    const siblings = this.parentNode.children;
    siblings.splice(siblings.indexOf(this), 1);
    this.parentNode = null;
  }
  // A string is appended as a node of text
  append(...nodes) {
    for (const node of nodes) {
      const child =
        typeof node === "string"
          ? Object.assign(new Node("#text"), { own: node })
          : node;
      child.parentNode = this;
      this.children.push(child);
    }
  }
  prepend(node) { this.children.unshift(node); }
  replaceChildren(...nodes) {
    this.children = [];
    this.append(...nodes);
  }
  setAttribute(name, value) { this.attributes[name] = value; }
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
let boxWidth = 100;
let resize = () => {};
class ResizeObserver {
  constructor(callback) { resize = callback; }
  observe() {}
}
const nodes = {};
const document = {
  getElementById: (id) => (nodes[id] ??= new Node("div")),
  createElement: (tag) => new Node(tag),
  createElementNS: (_, tag) => new Node(tag),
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
// Each node as its tag and its children, and the text ones as plain text
const tree = (node) =>
  node.tag === "#text"
    ? node.own
    : [node.tag, ...(node.own ? [node.own] : []), ...node.children.map(tree)];
const find = (node, tag) => [
  ...(node.tag === tag ? [node] : []),
  ...node.children.flatMap((child) => find(child, tag)),
];
const attribute = (node, name) => node.attributes[name] ?? "";
const drawing = () => nodes.checkpoints.children[0];
const readCheckpoints = () =>
  drawing().children.map((node) => {
    const [path, head, light] = node.children;
    return {
      from: node.dataset.from,
      to: node.dataset.to,
      d: attribute(path, "d"),
      head: attribute(head, "points"),
      light: light && {
        className: attribute(light, "class"),
        paths: light.children.map((child) => ({ ...child.attributes })),
      },
    };
  });
const drawn = {
  checkpoints: readCheckpoints(),
  hidden: nodes.checkpoints.hidden,
};
// Draws again, as an update of the page and then a narrower window do
const parts = () => drawing().children.flatMap((node) => node.children);
const before = parts();
render();
const kept =
  before.length === parts().length &&
  parts().every((node, index) => node === before[index]);
boxWidth = 40;
resize();
console.log(JSON.stringify({
  ...drawn,
  kept,
  narrow: readCheckpoints(),
  buttons: buttons.map((button) => ({
    name: button.own,
    lines: button.children.map((child) => [child.tag, child.textContent]),
    className: button.className,
    led: button.children
      .filter((child) => child.tag === "svg")
      .map((svg) => ({
        className: svg.attributes.class,
        shapes: svg.children.map((child) => [child.tag, child.attributes]),
      })),
  })),
  arrows: nodes.stages
    .querySelectorAll(".arrow")
    .map((arrow) => arrow.className),
  steps: steps.map((step) => ({
    tag: step.tag,
    stage: step.dataset.stage,
    className: step.className,
    hidden: step.hidden,
    text: step.textContent,
    links: find(step, "a").map((link) => link.textContent),
    took: step.querySelectorAll(".duration").map((node) => node.textContent),
    sections: find(step, "pre").map(tree),
    tags: find(step, "b").length + find(step, "img").length,
  })),
  summary: nodes.summary && tree(nodes.summary),
  chosen,
}));
"""


def show(log: dict[str, Any]) -> dict[str, Any]:
    match = re.search(r"<script>\n(.*)</script>", PAGE.read_text(), re.DOTALL)
    assert match
    window = f"const window = {{ LOG: {json.dumps(log)} }};"
    # Its own name, as the script of the page declares STAGES
    names = f"const NAMES = {json.dumps(STAGES)};"
    program = "\n".join([names, DOCUMENT, window, match[1], REPORT])
    result = subprocess.run(
        ["node", "-"], input=program, capture_output=True, text=True, check=True
    )
    return json.loads(result.stdout)


def make_log(steps: list[dict[str, Any]], **values: object) -> dict[str, Any]:
    state = {"ticket": "DEV-1", "run": "a", "status": "delivered", "stage": ""}
    numbered = [{**step, "id": number} for number, step in enumerate(steps, 1)]
    merged = {**state, **values}
    merged["ended"] = merged["status"] not in {"running", "waiting", "stopped"}
    return {**merged, "pause": None, "steps": numbered}


def make_step(stage: str, title: str) -> dict[str, Any]:
    return {"time": 1, "stage": stage, "title": title, "detail": [], "url": ""}


def test_the_chain_has_a_box_for_each_review() -> None:
    shown = show(make_log([]))

    assert [button["name"] for button in shown["buttons"]] == STAGES
    lines = {button["name"]: button["lines"] for button in shown["buttons"]}
    assert lines["Pre-Review"] == [["small", "local"]]
    assert lines["Code Review"] == []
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


def test_an_old_log_shows_the_new_names_of_the_stages() -> None:
    steps = [
        make_step("Worker", "Change written"),
        make_step("Ready for Approval", "Ready to review"),
    ]
    links = {"pr_link": "https://example.com/pr/1", "ticket_link": ""}
    shown = show(make_log(steps, **links))

    assert [(s["stage"], s["className"]) for s in shown["steps"]] == [
        ("Approval", "step out"),
        ("Build", "step logic"),
    ]
    assert [s["tag"] for s in shown["steps"]] == ["div", "div"]
    assert shown["steps"][0]["links"] == ["PR"]
    for stage, step in (("Build", steps[0]), ("Approval", steps[1])):
        found = shown["chosen"][stage]
        assert len(found) == 1
        assert step["title"] in found[0]


@pytest.mark.parametrize(
    ("old", "new"), [("Worker", "Build"), ("Ready for Approval", "Approval")]
)
def test_an_old_run_cut_at_a_renamed_stage_marks_it(old: str, new: str) -> None:
    steps = [make_step(old, "Step failed")]
    shown = show(make_log(steps, status="stopped", stage=old))

    buttons = shown["buttons"]
    assert [b["name"] for b in buttons if "now" in b["className"].split()] == [new]
    assert [b["name"] for b in buttons if b["led"]] == [new]


def test_the_light_moves_along_the_length_of_the_border() -> None:
    page = PAGE.read_text()
    log = make_log([make_step("Build", "Change written")], status="stopped")

    (led,) = [led for button in show(log)["buttons"] for led in button["led"]]
    assert led["className"] == "led"
    assert led["shapes"]
    for tag, attributes in led["shapes"]:
        assert tag == "rect"
        assert (attributes["width"], attributes["height"]) == ("100%", "100%")
        assert attributes["pathLength"] == 100
        # A dash and a gap at least, in a pattern as long as the border
        dashes = [float(size) for size in attributes["stroke-dasharray"].split()]
        assert sum(dashes) == attributes["pathLength"]
        assert any(dashes[::2])
        assert any(dashes[1::2])
    # The animation is on those shapes, and moves them one whole border
    animated = re.findall(r"\n +([^\n{]+) \{[^{}]*\banimation: led ([^;]+);", page)
    assert animated == [
        (".led rect", "2.4s linear infinite"),
        (".checkpoint-light path", "2.4s linear infinite"),
    ]
    assert re.search(r"@keyframes led \{\s+to \{\s+stroke-dashoffset: -100;", page)
    assert "conic-gradient" not in page
    assert not any(button["led"] for button in show(make_log([]))["buttons"])


def flow(*steps: tuple[str, int]) -> list[dict[str, Any]]:
    return [{**make_step(stage, "Step"), "iteration": n} for stage, n in steps]


# The way forward of a first iteration
FORWARD = (
    ("Spec", 0),
    ("Build", 1),
    ("Checks", 1),
    ("Pre-Review", 1),
    ("Code Review", 1),
)


TO_CHECKS = [*FORWARD[:3], ("Build", 2)]
TO_PRE_REVIEW = [*FORWARD[:4], ("Build", 2)]
TO_CODE_REVIEW = [*FORWARD, ("Build", 2)]
TO_SPEC = [*FORWARD, ("Spec", 2)]
# The four routes, one in each iteration
ALL_ROUTES = [
    *TO_CHECKS,
    *(("Checks", 2), ("Pre-Review", 2), ("Build", 3)),
    *(("Checks", 3), ("Pre-Review", 3), ("Code Review", 3), ("Build", 4)),
    *(("Checks", 4), ("Pre-Review", 4), ("Code Review", 4), ("Spec", 5)),
]
FOUR = [
    ("Checks", "Build"),
    ("Pre-Review", "Build"),
    ("Code Review", "Build"),
    ("Code Review", "Spec"),
]


def routes(shown: dict[str, Any]) -> list[tuple[str, str]]:
    return [(c["from"], c["to"]) for c in shown["checkpoints"]]


def lit(shown: dict[str, Any]) -> list[tuple[str, str]]:
    return [(c["from"], c["to"]) for c in shown["checkpoints"] if c.get("light")]


def corners(checkpoint: dict[str, Any]) -> tuple[float, float, float]:
    """The x where it starts, its depth and the x where it ends."""
    match = re.fullmatch(r"M (\S+) 0 V (\S+) H (\S+) V 5", checkpoint["d"])
    assert match
    start, depth, end = (float(value) for value in match.groups())
    return start, depth, end


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        (TO_CHECKS, FOUR[:1]),
        (TO_PRE_REVIEW, FOUR[1:2]),
        (TO_CODE_REVIEW, FOUR[2:3]),
        (TO_SPEC, FOUR[3:]),
        ([*TO_CHECKS, *FORWARD[2:], ("Build", 3)], [FOUR[0], FOUR[2]]),
        ([*TO_CHECKS, ("Checks", 2), ("Build", 3)], FOUR[:1]),
        (ALL_ROUTES, FOUR),
    ],
    ids=["checks", "pre-review", "code-review", "to-spec", "two", "again", "all"],
)
def test_each_route_back_has_one_checkpoint_arrow(
    steps: list[tuple[str, int]], expected: list[tuple[str, str]]
) -> None:
    shown = show(make_log(flow(*steps)))

    assert routes(shown) == expected
    assert not shown["hidden"]
    assert shown["arrows"] == ["arrow"] * 5


@pytest.mark.parametrize(
    "steps",
    [
        [*FORWARD, ("Approval", 1)],
        # The changes of the spec before its approval
        [("Spec", 0), ("Spec", 0), ("Spec", 0), ("Build", 1)],
    ],
    ids=["forward", "spec-changes"],
)
def test_a_run_that_never_goes_back_has_no_checkpoint(
    steps: list[tuple[str, int]],
) -> None:
    shown = show(make_log(flow(*steps)))

    assert shown["checkpoints"] == []
    assert shown["hidden"]


def running(steps: list[tuple[str, int]], stage: str, iteration: int) -> dict[str, Any]:
    values = {"status": "running", "stage": stage, "iteration": iteration}
    return show(make_log(flow(*steps), **values))


def test_a_way_back_without_steps_yet_has_its_checkpoint() -> None:
    shown = running([*FORWARD], "Build", 2)

    assert routes(shown) == FOUR[2:3]
    assert lit(shown) == FOUR[2:3]


@pytest.mark.parametrize(
    ("steps", "stage", "iteration", "expected"),
    [
        (TO_CHECKS, "Build", 2, FOUR[0]),
        (TO_SPEC, "Spec", 2, FOUR[3]),
        # With other arrows, only the one of the last way back
        (ALL_ROUTES[:7], "Build", 3, FOUR[1]),
        (ALL_ROUTES, "Spec", 5, FOUR[3]),
        # A repeated route lights its arrow again
        (
            [*TO_CHECKS, *FORWARD[2:4], ("Build", 3), ("Checks", 3), ("Build", 4)],
            "Build",
            4,
            FOUR[0],
        ),
    ],
    ids=["build", "spec", "second", "fourth", "again"],
)
def test_only_the_last_checkpoint_has_the_light(
    steps: list[tuple[str, int]],
    stage: str,
    iteration: int,
    expected: tuple[str, str],
) -> None:
    shown = running(steps, stage, iteration)

    assert lit(shown) == [expected]
    (arrow,) = [c for c in shown["checkpoints"] if c.get("light")]
    light = arrow["light"]
    stage_class = {"Spec": "in", "Build": "logic"}[expected[1]]
    assert light["className"] == f"checkpoint-light {stage_class}"
    # Along the arrow, from its origin, and fading behind the head
    assert {path["d"] for path in light["paths"]} == {arrow["d"]}
    assert {path["pathLength"] for path in light["paths"]} == {100}
    assert len({path["stroke-opacity"] for path in light["paths"]}) > 1
    # An update in the same stage keeps the nodes, so their animation goes on
    assert shown["kept"]


@pytest.mark.parametrize(
    ("steps", "stage", "iteration"),
    [
        ([*TO_CHECKS, ("Checks", 2)], "Checks", 2),
        (TO_CHECKS, "Checks", 2),
        ([*TO_SPEC, ("Build", 2)], "Build", 2),
        # Failed again, before the next iteration starts
        ([*TO_CHECKS, ("Checks", 2)], "Build", 2),
    ],
    ids=["advanced", "no-step-yet", "from-spec", "next-iteration"],
)
def test_the_light_goes_off_when_the_run_moves_on(
    steps: list[tuple[str, int]], stage: str, iteration: int
) -> None:
    shown = running(steps, stage, iteration)

    assert shown["checkpoints"]
    assert lit(shown) == []


@pytest.mark.parametrize("status", ["delivered", "unresolved", "abandoned"])
def test_an_ended_run_keeps_its_checkpoints_without_light(status: str) -> None:
    shown = show(make_log(flow(*TO_CODE_REVIEW), status=status))

    assert routes(shown) == FOUR[2:3]
    assert lit(shown) == []


def test_the_checkpoints_do_not_overlap() -> None:
    shown = show(make_log(flow(*ALL_ROUTES)))

    arrows = [corners(checkpoint) for checkpoint in shown["checkpoints"]]
    assert len(arrows) == len(FOUR)
    depths = [depth for _, depth, _ in arrows]
    assert depths == sorted(set(depths))
    verticals = [x for start, _, end in arrows for x in (start, end)]
    assert len(set(verticals)) == len(verticals)
    # No vertical of a deeper arrow goes through the level run of a shallower one
    for start, depth, end in arrows:
        low, high = sorted((start, end))
        for other_start, other_depth, other_end in arrows:
            if other_depth > depth:
                assert not low < other_start < high
                assert not low < other_end < high


@pytest.mark.parametrize(("key", "width"), [("checkpoints", 100), ("narrow", 40)])
def test_the_checkpoints_follow_the_boxes(key: str, width: int) -> None:
    shown = show(make_log(flow(*ALL_ROUTES)))

    def inside(x: float, stage: str) -> bool:
        left = STAGES.index(stage) * (width + 22)
        return left < x < left + width

    assert len(shown[key]) == len(FOUR)
    for checkpoint in shown[key]:
        start, _, end = corners(checkpoint)
        assert inside(start, checkpoint["from"])
        assert inside(end, checkpoint["to"])
        # The tip is on the bottom edge of the box where it ends
        assert checkpoint["head"].startswith(f"{end:g},0 ")


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0, "0s"),
        (59, "59s"),
        (59.9, "59s"),
        (60, "1m"),
        (119, "1m"),
        (7320, "122m"),
    ],
)
def test_a_step_shows_how_long_it_took(seconds: float, text: str) -> None:
    first = make_step("Spec", "Ticket received")
    second = {**make_step("Build", "Change written"), "time": 1 + seconds}
    shown = show(make_log([first, second]))

    assert [step["took"] for step in shown["steps"]] == [[text], [""]]
    # The time since the step before, also when that one is filtered out
    assert shown["chosen"]["Build"][0].endswith(text)


@pytest.mark.parametrize(
    "title", ["Spec approved", "Decision: retry", "Decision: continue"]
)
def test_an_answer_of_the_user_has_no_duration(title: str) -> None:
    first = make_step("Spec", "Spec written")
    second = {**make_step("Spec", title), "time": 500}
    shown = show(make_log([first, second]))

    assert shown["steps"][0]["took"] == [""]


def described(label: str, text: str) -> dict[str, Any]:
    step = make_step("Build", "Change written")
    return {**step, "detail": [{"label": label, "text": text}]}


def test_text_between_backticks_shows_as_code() -> None:
    text = "Runs `npm test` and `a` but not `this"
    log = make_log([described("What happened", text)], summary="Adds `x`.")
    shown = show(log)

    parts = ["Runs ", ["code", "npm test"], " and ", ["code", "a"]]
    assert shown["steps"][0]["tag"] == "details"
    assert shown["steps"][0]["sections"] == [["pre", *parts, " but not `this"]]
    assert shown["summary"] == ["div", "Adds ", ["code", "x"], "."]


@pytest.mark.parametrize("label", ["Changes in this iteration", "Refused answer"])
def test_some_sections_keep_their_backticks(label: str) -> None:
    shown = show(make_log([described(label, "+`x`")]))

    assert shown["steps"][0]["sections"] == [["pre", "+`x`"]]


def test_the_text_of_a_run_is_never_html() -> None:
    text = "<b>out</b> `<img src=x>`"
    log = make_log([described("Reason", text)], summary=text)
    shown = show(log)

    parts = ["<b>out</b> ", ["code", "<img src=x>"], ""]
    assert shown["steps"][0]["sections"] == [["pre", *parts]]
    assert shown["summary"] == ["div", *parts]
    assert shown["steps"][0]["tags"] == 0
    assert "innerHTML" not in PAGE.read_text()
