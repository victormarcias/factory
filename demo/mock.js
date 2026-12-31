// @ts-check
// Stands in for the server of the dashboard: it plays the run of the fixture
// and takes the answer of its pause. Nothing leaves the page.

/**
 * @typedef {{ label: string, text: string }} Section
 * @typedef {{
 *   time: number, stage: string, title: string, detail: Section[],
 *   url: string, iteration: number
 * }} Step
 * @typedef {{ id: number, note: boolean, actions: object[] }} Pause
 * @typedef {{
 *   state: { pr_link: string }, pauseAfter: number,
 *   pause: Pause, steps: Step[]
 * }} Demo
 */

(() => {
  const STEP_MS = 1500;
  const fixture = document.getElementById("demo-run")?.textContent ?? "";
  /** @type {Demo} */
  const demo = JSON.parse(fixture);
  /** @type {Step[]} */
  const shown = [];
  let coming = demo.steps;
  let status = "running";
  let answered = false;
  /** @type {(() => void) | null} */
  let notify = null;

  function state() {
    const last = shown[shown.length - 1];
    const waiting = status === "waiting";
    const next = waiting ? last : coming[0];
    return {
      ...demo.state,
      status,
      stage: next?.stage ?? "",
      ended: !["running", "waiting"].includes(status),
      reason: "",
      iteration: last?.iteration ?? 0,
      pr_link: shown.some((step) => step.url) ? demo.state.pr_link : "",
      steps: shown.map((step, index) => ({ ...step, id: index + 1 })),
      pause: waiting ? demo.pause : null,
    };
  }

  function advance() {
    const [step, ...rest] = coming;
    if (step) shown.push(step);
    coming = rest;
    if (!answered && shown.length === demo.pauseAfter) status = "waiting";
    else if (!coming.length && status === "running") status = "delivered";
    notify?.();
    if (status === "running") setTimeout(advance, STEP_MS);
  }

  /** @param {{ action: string, note: string }} reply */
  function answer({ action, note }) {
    const last = shown[shown.length - 1];
    if (!last || status !== "waiting") return;
    answered = true;
    const text = note.trim();
    const detail = text ? [{ label: "Note", text }] : [];
    shown.push({ ...last, title: `Decision: ${action}`, detail });
    status = "running";
    if (action === "abandon") {
      shown.push({ ...last, title: "Run abandoned", detail: [] });
      coming = [];
      status = "abandoned";
    }
    notify?.();
    if (status === "running") setTimeout(advance, STEP_MS);
  }

  class DemoSource {
    /** @type {((event: { data: string }) => void) | null} */
    onmessage = null;

    constructor() {
      notify = () => this.send();
      setTimeout(advance, 0);
    }

    send() {
      this.onmessage?.({ data: JSON.stringify(state()) });
    }

    close() {
      notify = null;
    }
  }

  Object.assign(window, {
    EventSource: DemoSource,
    /** @type {(url: string, options: { body: string }) => Promise<Response>} */
    fetch: async (_url, options) => {
      answer(JSON.parse(options.body));
      return new Response("{}");
    },
  });
})();
