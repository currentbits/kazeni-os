"use strict";

const byId = (id) => document.getElementById(id);
const pairForm = byId("pair-form");
const pairCode = byId("pair-code");
const pairing = byId("pairing");
const dashboard = byId("dashboard");
const dialog = byId("confirmation");
const frame = byId("frame");
const frameStatus = byId("frame-status");
const typeText = byId("type-text");
let access = null;
let snapshot = null;
let selectedId = null;
let selectedOnce = false;
let frameVersion = 0;
let approvalId = null;
let renderKey = null;

async function api(body, session = access) {
  const headers = {"Content-Type": "application/json"};
  if (session) headers.Authorization = "Bearer " + session.token;
  let response;
  try {
    response = await fetch("/api", {
      method: "POST",
      headers,
      body: JSON.stringify(body),
      cache: "no-store",
      credentials: "omit",
      signal: AbortSignal.timeout(12000),
    });
  } catch {
    throw new Error("Cannot reach the Kazeni worker.");
  }
  if (response.status === 401 && session && session === access) {
    disconnect("Pairing ended. Enter a new code to reconnect.");
    throw new Error("Pairing ended.");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data || data.error) {
    throw new Error(data?.error || "The worker could not complete the request.");
  }
  return data;
}

function disconnect(message = "") {
  access = null;
  snapshot = null;
  selectedId = null;
  selectedOnce = false;
  approvalId = null;
  renderKey = null;
  clearFrame();
  if (dialog.open) dialog.close("cancel");
  byId("worker").textContent = "";
  byId("repo").textContent = "Mission Control";
  byId("summary").textContent = "";
  byId("desktop-meta").textContent = "";
  byId("kitsu-status").textContent = "";
  byId("dashboard-error").textContent = "";
  for (const id of ["tasks", "runs", "approval-actions", "control-actions"]) byId(id).replaceChildren();
  byId("connection").hidden = true;
  dashboard.hidden = true;
  pairing.hidden = false;
  pairCode.value = "";
  byId("pair-error").textContent = message;
  pairCode.focus();
}

function clearFrame() {
  frameVersion += 1;
  frame.hidden = true;
  frame.removeAttribute("src");
  frameStatus.hidden = false;
  typeText.value = "";
}

const allowed = (scope) => access?.scopes.includes(scope);
const tasks = () => Array.isArray(snapshot?.tasks) ? snapshot.tasks.filter(task => task?.id) : [];
const selected = () => tasks().find(task => task.id === selectedId);
const label = (task) => task.mode === "coding" ? "Coding session" : "Git report";

function choose(id) {
  if (selectedId !== id) {
    selectedId = id;
    clearFrame();
  }
  render();
}

function element(tag, text, className = "") {
  const item = document.createElement(tag);
  item.textContent = text;
  if (className) item.className = className;
  return item;
}

function action(text, handler, className = "") {
  const button = element("button", text, className);
  button.type = "button";
  button.addEventListener("click", handler);
  return button;
}

function confirmAction(title, detail, actionLabel) {
  if (dialog.open) return Promise.resolve(false);
  byId("confirm-title").textContent = title;
  byId("confirm-detail").textContent = detail;
  byId("confirm-action").textContent = actionLabel;
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise(resolve => dialog.addEventListener("close", () => {
    resolve(dialog.returnValue === "confirm");
  }, {once: true}));
}

async function mutate(body) {
  const session = access;
  if (!session || !snapshot || session.working) return;
  session.working = true;
  byId("dashboard-error").textContent = "";
  render();
  try {
    const result = await api(body, session);
    if (access === session) {
      if (body.op === "launch" && result.id) {
        selectedOnce = true;
        choose(result.id);
      }
      if (!["click", "type", "key"].includes(body.op)) await updateStatus(session);
    }
  } catch (error) {
    if (access === session) byId("dashboard-error").textContent = error.message;
  } finally {
    session.working = false;
    if (access === session) render();
  }
}

function render() {
  if (!access) return;
  const key = JSON.stringify([snapshot, selectedId, approvalId, access.working]);
  if (renderKey === key) return;
  renderKey = key;
  const task = selected();
  const running = task?.mode === "coding" && task.state === "running";
  const canControl = running && allowed("control") && (!task.paused || task.control !== "free");
  const mine = canControl && task.control === "mine";
  const state = byId("link-state");
  state.textContent = snapshot ? "Connected" : "Waiting for worker";
  state.dataset.state = snapshot ? "online" : "offline";
  if (snapshot) byId("repo").textContent = snapshot.repo || "Mission Control";
  const resources = snapshot?.resources;
  const usage = [resources?.active != null && resources?.limit != null ?
    resources.active + " / " + resources.limit + " VMs active" : "",
    snapshot?.commit ? snapshot.commit.slice(0, 8) : ""].filter(Boolean);
  byId("summary").textContent = usage.join(" · ");
  byId("desktop-meta").textContent = task ? [label(task), task.id.slice(0, 8), task.state].filter(Boolean).join(" · ") : "";
  frameStatus.textContent = !snapshot ? "Waiting for the worker."
    : !allowed("view") ? "This pairing has no desktop viewing permission."
    : task?.state === "running" ? "Waiting for a desktop frame." : "Select a running session to see its desktop.";
  frame.dataset.control = mine ? "mine" : "";
  byId("desktop-controls").hidden = !mine;
  byId("desktop-controls").querySelectorAll("button, input").forEach(item => {
    item.disabled = access.working;
  });
  const controlActions = byId("control-actions");
  controlActions.replaceChildren();
  if (canControl) {
    const toggle = action(mine ? "Release control" : task.control === "busy" ? "Control in use" : "Take control",
      () => mutate({op: mine ? "release" : "take", task: task.id}), mine ? "" : "primary");
    toggle.disabled = task.control === "busy" || access.working;
    controlActions.append(toggle);
    if (mine) byId("desktop-meta").textContent += " · Releases after 60s idle";
  }

  const pending = tasks().filter(item => item.state === "running" && item.pending_package);
  const approval = pending.find(item => item.id === approvalId) || pending.find(item => item.id === selectedId) || pending[0];
  const approvalActions = byId("approval-actions");
  approvalActions.replaceChildren();
  let kitsuText = "No package approvals waiting.";
  if (!snapshot) kitsuText = "Waiting for the worker.";
  if (approval) {
    const remaining = pending.length - 1;
    kitsuText = "Package requested: " + approval.pending_package + (remaining ? " · +" + remaining + " more" : "");
    if (remaining) {
      approvalActions.append(action("Next request", () => {
        approvalId = pending[(pending.indexOf(approval) + 1) % pending.length].id;
        render();
      }));
    }
    if (allowed("approve") && approval.request_id) {
      for (const op of ["approve", "deny"]) {
        const name = op === "approve" ? "Approve" : "Deny";
        const button = action(name, async () => {
          const session = access;
          const confirmed = await confirmAction(name + " package request?",
            approval.pending_package + " · Session " + approval.id.slice(0, 8), name);
          if (!confirmed || access !== session) return;
          const current = tasks().find(item => item.id === approval.id);
          if (current?.request_id === approval.request_id && current.pending_package === approval.pending_package) {
            mutate({op, task: approval.id, package: approval.pending_package, request_id: approval.request_id});
          }
        }, op === "approve" ? "primary" : "");
        button.disabled = access.working;
        approvalActions.append(button);
      }
    }
  }
  byId("kitsu-status").textContent = kitsuText;

  const launcher = byId("launch-actions");
  launcher.hidden = !allowed("manage") || Boolean(access.task);
  launcher.querySelectorAll("button").forEach(button => {
    button.disabled = !snapshot?.commit || access.working;
  });

  const previousTask = document.activeElement?.dataset.task;
  const taskList = byId("tasks");
  taskList.replaceChildren();
  for (const entry of tasks()) {
    const item = document.createElement("li");
    const button = action([label(entry), entry.id.slice(0, 8), entry.outcome || entry.state].filter(Boolean).join(" · "),
      () => {
        selectedOnce = true;
        approvalId = entry.id;
        choose(entry.id);
      }, "task-button");
    button.dataset.task = entry.id;
    button.setAttribute("aria-pressed", String(entry.id === selectedId));
    item.append(button);
    if (allowed("manage") && ["queued", "provisioning", "running", "exporting"].includes(entry.state)) {
      const cancel = action("Cancel", async () => {
        const session = access;
        const confirmed = await confirmAction("Cancel this session?", label(entry) + " · " + entry.id.slice(0, 8), "Cancel session");
        if (confirmed && access === session) mutate({op: "cancel", task: entry.id});
      });
      cancel.disabled = access.working;
      item.append(cancel);
    }
    taskList.append(item);
    if (previousTask === entry.id) button.focus({preventScroll: true});
  }
  if (!taskList.children.length) taskList.append(element("li", "No sessions available.", "empty"));

  const runList = byId("runs");
  runList.replaceChildren();
  for (const run of Array.isArray(snapshot?.runs) ? snapshot.runs.filter(Boolean) : []) {
    const item = document.createElement("li");
    const title = [run.name || "Workflow", run.commit?.slice(0, 8)].filter(Boolean).join(" · ");
    const outcome = element("span", run.state || "Unknown", "run-state");
    outcome.dataset.state = run.state || "";
    item.append(element("span", title), outcome);
    runList.append(item);
  }
  if (!runList.children.length) runList.append(element("li", "No CI builds available.", "empty"));
}

async function updateStatus(session) {
  if (access !== session) return;
  if (session.statusRequest) return session.statusRequest;
  session.statusRequest = (async () => {
    try {
      const status = await api({op: "status"}, session);
      if (access !== session) return;
      const previous = selected();
      snapshot = status;
      if (!selectedOnce && !selected()) {
        const preferred = tasks().find(task => task.mode === "coding" && task.state === "running") || tasks()[0];
        if (preferred) choose(preferred.id);
      } else if (previous?.state === "running" && selected()?.state !== "running") {
        clearFrame();
      }
      if (previous?.control === "mine" && selected()?.control !== "mine") typeText.value = "";
    } catch (error) {
      if (access !== session) return;
      snapshot = null;
      clearFrame();
      byId("dashboard-error").textContent = error.message;
      session.offline = true;
    }
    if (snapshot && session.offline) {
      byId("dashboard-error").textContent = "";
      session.offline = false;
    }
    render();
  })();
  try {
    await session.statusRequest;
  } finally {
    session.statusRequest = null;
  }
}

async function pollStatus(session) {
  await updateStatus(session);
  if (access === session) setTimeout(() => pollStatus(session), 3000);
}

async function pollFrame(session) {
  if (access !== session) return;
  const task = selected();
  const version = frameVersion;
  if (allowed("view") && task?.state === "running") {
    try {
      const result = await api({op: "frame", task: task.id}, session);
      if (access === session && version === frameVersion && selected()?.id === task.id) {
        if (typeof result.png !== "string" || !result.png) {
          frame.hidden = true;
          frame.removeAttribute("src");
          frameStatus.hidden = false;
          frameStatus.textContent = "No desktop frame available yet.";
        } else {
          frame.src = "data:image/png;base64," + result.png;
          frame.hidden = false;
          frameStatus.hidden = true;
        }
      }
    } catch {
      if (access === session && version === frameVersion) {
        frame.hidden = true;
        frame.removeAttribute("src");
        frameStatus.hidden = false;
        frameStatus.textContent = "Desktop unavailable. Reconnecting…";
      }
    }
  }
  if (access === session) setTimeout(() => pollFrame(session), 1000);
}

pairForm.addEventListener("submit", async event => {
  event.preventDefault();
  const submit = pairForm.querySelector("button");
  if (submit.disabled) return;
  const code = pairCode.value.trim();
  if (!code) return;
  submit.disabled = true;
  byId("pair-error").textContent = "";
  try {
    const result = await api({op: "pair", code, client: "mission"}, null);
    if (typeof result.token !== "string" || !result.token) throw new Error("The worker returned no session.");
    const session = {token: result.token, task: result.task, scopes: Array.isArray(result.scopes) ? result.scopes : []};
    access = session;
    pairCode.value = "";
    pairing.hidden = true;
    dashboard.hidden = false;
    byId("worker").textContent = result.worker || "Kazeni worker";
    byId("connection").hidden = false;
    render();
    pollStatus(session);
    pollFrame(session);
    byId("logout").focus();
    if (Number.isFinite(result.expires)) {
      const expire = () => {
        if (access !== session) return;
        const remaining = result.expires * 1000 - Date.now();
        if (remaining <= 0) disconnect("Pairing expired. Enter a new code to reconnect.");
        else setTimeout(expire, Math.min(remaining, 2147483647));
      };
      expire();
    }
  } catch (error) {
    byId("pair-error").textContent = error.message;
    pairCode.focus();
  } finally {
    submit.disabled = false;
  }
});

byId("logout").addEventListener("click", async () => {
  const session = access;
  if (!session) return;
  const button = byId("logout");
  button.disabled = true;
  try {
    await api({op: "logout"}, session);
    if (access === session) disconnect();
  } catch (error) {
    if (access === session) byId("dashboard-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

byId("launch-actions").addEventListener("click", event => {
  const mode = event.target.dataset.mode;
  if (allowed("manage") && mode && snapshot?.commit) mutate({op: "launch", mode, commit: snapshot.commit});
});

function sendInput(op, params) {
  const task = selected();
  if (allowed("control") && task?.control === "mine" && task.state === "running") {
    mutate({op, task: task.id, ...params});
  }
}

frame.addEventListener("click", event => {
  if (frame.hidden || !frame.naturalWidth || !frame.naturalHeight) return;
  const rect = frame.getBoundingClientRect();
  const x = Math.min(frame.naturalWidth - 1, Math.max(0, Math.floor((event.clientX - rect.left) * frame.naturalWidth / rect.width)));
  const y = Math.min(frame.naturalHeight - 1, Math.max(0, Math.floor((event.clientY - rect.top) * frame.naturalHeight / rect.height)));
  sendInput("click", {x, y});
});

byId("desktop-controls").addEventListener("click", event => {
  const key = event.target.dataset.key;
  if (key) sendInput("key", {key});
});

byId("type-form").addEventListener("submit", event => {
  event.preventDefault();
  const text = typeText.value;
  typeText.value = "";
  if (/^[ -~]{1,256}$/.test(text)) sendInput("type", {text});
});
