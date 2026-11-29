// Pure trace reducer shared by Mission Control live view and Replay mode.

export function initialRunState(run, plan) {
  const tasksById = {};
  const tasks = Array.isArray(plan?.tasks) ? plan.tasks : [];
  for (const t of tasks) {
    tasksById[t.id] = { ...t };
  }
  return {
    run: run ? { ...run } : null,
    plan: plan ? { ...plan, tasks: Object.values(tasksById) } : null,
    tasksById,
    events: [],
    spans: [],
    activeWorkers: {},
    gates: {
      injection: null,
      zone: { pass: 0, fail: 0 },
      secret: { pass: 0, fail: 0 },
      tests: { pass: 0, fail: 0 },
      review: { approve: 0, changes: 0, skipped: 0 },
    },
    budget: null,
    stage: plan ? "plan" : "spec",
    released: false,
    traceValid: null,
  };
}

export function reduceTraceEvent(prevState, record) {
  if (!record || typeof record !== "object") return prevState;

  const tasksById = { ...prevState.tasksById };
  const activeWorkers = { ...prevState.activeWorkers };
  const spans = [...prevState.spans];
  const gates = {
    injection: prevState.gates.injection,
    zone: { ...prevState.gates.zone },
    secret: { ...prevState.gates.secret },
    tests: { ...prevState.gates.tests },
    review: { ...prevState.gates.review },
  };
  let stage = prevState.stage;
  let budget = prevState.budget;
  let released = prevState.released;
  const run = prevState.run ? { ...prevState.run } : {};

  const type = record.type;
  const data = record.data && typeof record.data === "object" ? record.data : {};
  const ts = record.ts || "";

  if (type === "plan_created" || type === "plan_generated" || type === "plan_extended") {
    stage = stage === "spec" ? "plan" : stage;
    if (run.status === undefined) run.status = "planned";
  } else if (type === "execution_started") {
    stage = "execute";
    run.status = "running";
  } else if (type === "task_attempt_started") {
    stage = "execute";
    const tid = data.task_id;
    const worker = data.worker || "worker";
    if (tid && tasksById[tid]) {
      tasksById[tid] = {
        ...tasksById[tid],
        agent: worker,
        attempts: data.attempt || (tasksById[tid].attempts || 0) + 1,
        status: "running",
      };
    }
    activeWorkers[tid] = worker;
    spans.push({
      taskId: tid || "?",
      agent: worker,
      attempt: data.attempt || 1,
      startTs: ts,
      endTs: null,
      status: "running",
    });
  } else if (type === "task_state_changed") {
    const tid = data.task_id;
    if (tid && tasksById[tid] && data.to) {
      tasksById[tid] = { ...tasksById[tid], status: data.to };
    }
  } else if (type === "worker_finished") {
    const tid = data.task_id;
    const wName = data.worker;
    for (let i = spans.length - 1; i >= 0; i -= 1) {
      if (spans[i].taskId === tid && spans[i].endTs === null) {
        spans[i] = {
          ...spans[i],
          agent: wName || spans[i].agent,
          endTs: ts,
          status: data.status || "ok",
        };
        break;
      }
    }
    delete activeWorkers[tid];
  } else if (type === "worker_failover") {
    const tid = data.task_id;
    if (tid && tasksById[tid] && data.to) {
      tasksById[tid] = { ...tasksById[tid], agent: data.to };
    }
  } else if (type === "injection_scan") {
    const flags = data.flags || data.matched || [];
    gates.injection = { clean: flags.length === 0, flags };
  } else if (type === "zone_check") {
    const ok = "ok" in data ? Boolean(data.ok) : Boolean(data.passed);
    gates.zone[ok ? "pass" : "fail"] += 1;
  } else if (type === "secret_scan") {
    const ok = "ok" in data ? Boolean(data.ok) : Boolean(data.passed);
    gates.secret[ok ? "pass" : "fail"] += 1;
  } else if (type === "tests_finished") {
    stage = "verify";
    if (data.passed) gates.tests.pass += 1;
    else gates.tests.fail += 1;
  } else if (type === "review_finished") {
    if (data.verdict === "approve") gates.review.approve += 1;
    else gates.review.changes += 1;
  } else if (type === "review_skipped") {
    gates.review.skipped += 1;
  } else if (type === "budget_status") {
    budget = { ...data };
  } else if (type === "execution_finished") {
    stage = "verify";
    run.status = "completed";
  } else if (type === "execution_failed") {
    stage = "verify";
    run.status = "failed";
  } else if (type === "execution_cancelled") {
    run.status = "stopped";
  } else if (type === "release_done") {
    stage = "release";
    released = true;
  }

  return {
    ...prevState,
    run,
    tasksById,
    activeWorkers,
    spans,
    gates,
    budget,
    stage,
    released,
    events: [...prevState.events, record],
  };
}

export function replayAtSeq(run, plan, records, maxSeq) {
  let state = initialRunState(run, plan);
  // Pre-seed tasks from snapshot reset to planned if replaying from seq 1
  const resetTasks = {};
  for (const [tid, t] of Object.entries(state.tasksById)) {
    resetTasks[tid] = { ...t, status: "planned", attempts: 0 };
  }
  state = { ...state, tasksById: resetTasks };
  for (const rec of records) {
    if (Number(rec.seq || 0) <= maxSeq) {
      state = reduceTraceEvent(state, rec);
    }
  }
  return state;
}
