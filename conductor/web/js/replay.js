import { api } from "./api.js";
import { describeEventClient, renderActivityFeed } from "./feed.js";
import { renderTaskFlow } from "./flow.js";
import { renderAgentLanes } from "./lanes.js";
import { replayAtSeq } from "./store.js";
import { clearChildren, el, showToast, statusBadge } from "./ui.js";

const replaySession = {
  runId: null,
  records: [],
  valid: null,
  cursorSeq: 0,
  playing: false,
  speed: 4,
  timerId: null,
};

function stopPlayback() {
  replaySession.playing = false;
  if (replaySession.timerId) {
    clearInterval(replaySession.timerId);
    replaySession.timerId = null;
  }
}

export async function renderReplayView(container, run, plan, onSelectTask, forceReload = false) {
  clearChildren(container);
  if (!run) {
    stopPlayback();
    container.appendChild(el("div", { className: "card muted" }, "Select a run to replay its hash-chained audit trace."));
    return;
  }

  if (replaySession.runId !== run.id || forceReload) {
    stopPlayback();
    replaySession.runId = run.id;
    try {
      const res = await api.getTrace(run.id);
      replaySession.records = Array.isArray(res.records) ? res.records : [];
      replaySession.valid = Boolean(res.valid);
      replaySession.cursorSeq = replaySession.records.length
        ? Number(replaySession.records[replaySession.records.length - 1].seq || 0)
        : 0;
    } catch (err) {
      showToast(err.message, "bad");
      replaySession.records = [];
      replaySession.valid = false;
      replaySession.cursorSeq = 0;
    }
  }

  const recs = replaySession.records;
  const maxSeq = recs.length ? Number(recs[recs.length - 1].seq || recs.length) : 0;
  if (replaySession.cursorSeq > maxSeq) replaySession.cursorSeq = maxSeq;

  const paintFrame = () => {
    clearChildren(container);
    const snapshot = replayAtSeq(run, plan, recs, replaySession.cursorSeq);
    const visibleEvents = snapshot.events;

    const slider = el("input", {
      type: "range",
      min: "0",
      max: String(maxSeq),
      value: String(replaySession.cursorSeq),
    });
    slider.addEventListener("input", () => {
      stopPlayback();
      replaySession.cursorSeq = Number(slider.value);
      paintFrame();
    });

    const playBtn = el(
      "button",
      {
        className: "btn btn-primary btn-sm",
        type: "button",
        disabled: maxSeq === 0,
        onClick: () => {
          if (replaySession.playing) {
            stopPlayback();
            paintFrame();
            return;
          }
          if (replaySession.cursorSeq >= maxSeq) replaySession.cursorSeq = 0;
          replaySession.playing = true;
          const stepMs = Math.max(60, Math.round(600 / replaySession.speed));
          replaySession.timerId = setInterval(() => {
            if (replaySession.cursorSeq >= maxSeq) {
              stopPlayback();
              paintFrame();
              return;
            }
            replaySession.cursorSeq += 1;
            paintFrame();
          }, stepMs);
          paintFrame();
        },
      },
      replaySession.playing ? "Pause" : "Play"
    );

    const nextProblemBtn = el(
      "button",
      {
        className: "btn btn-sm",
        type: "button",
        onClick: () => {
          stopPlayback();
          const next = recs.find((r) => {
            const seq = Number(r.seq || 0);
            if (seq <= replaySession.cursorSeq) return false;
            const [sev] = describeEventClient(r);
            return sev === "warn" || sev === "bad";
          });
          if (next) {
            replaySession.cursorSeq = Number(next.seq || 0);
            paintFrame();
          } else {
            showToast("No later warning or failure events in trace.", "info");
          }
        },
      },
      "Next Problem"
    );

    const controlsCard = el(
      "div",
      { className: "card stack" },
      el(
        "div",
        { className: "row" },
        playBtn,
        [1, 4, 16].map((sp) =>
          el(
            "button",
            {
              className: `btn btn-sm ${replaySession.speed === sp ? "btn-primary" : ""}`,
              type: "button",
              onClick: () => {
                replaySession.speed = sp;
                if (replaySession.playing) {
                  stopPlayback();
                }
                paintFrame();
              },
            },
            `${sp}x`
          )
        ),
        nextProblemBtn,
        el("span", { className: "badge" }, `Event ${replaySession.cursorSeq} / ${maxSeq}`),
        statusBadge(replaySession.valid ? "merged" : "failed")
      ),
      slider
    );

    const flowCard = el("div", { className: "card stack" }, el("h3", { className: "card-title" }, "DAG State at Frame"));
    const flowBody = el("div");
    renderTaskFlow(flowBody, snapshot, onSelectTask);
    flowCard.appendChild(flowBody);

    const lanesCard = el("div", { className: "card stack" }, el("h3", { className: "card-title" }, "Agent Timeline at Frame"));
    const lanesBody = el("div");
    renderAgentLanes(lanesBody, snapshot, onSelectTask);
    lanesCard.appendChild(lanesBody);

    const feedCard = el("div", { className: "card stack" }, el("h3", { className: "card-title" }, "Events up to Cursor"));
    const feedBody = el("div");
    renderActivityFeed(feedBody, visibleEvents, { onSelectTask });
    feedCard.appendChild(feedBody);

    container.appendChild(controlsCard);
    container.appendChild(el("div", { className: "mc-grid-two" }, el("div", { className: "stack" }, flowCard, lanesCard), feedCard));
  };

  paintFrame();
}
