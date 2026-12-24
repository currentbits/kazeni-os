"use strict";

// The overview of every shared project and the local Git view for Agent Studio.
// studio.js owns the connection and decides which view is open. It calls sync()
// after every update. Everything received from the worker is rendered as text.
window.createStudioHub = host => {
  const $ = id => document.getElementById(id);
  const {send, poller, write, node, setText, show, short, words} = host;
  const encoder = new TextEncoder();
  const {draw, literal} = window.createStudioDiff(node);
  let now = null;
  let shown = "session";

  const allowed = scope => Boolean(now?.session.scopes.includes(scope));

  // The gateway answers most refusals with one generic sentence. Say what it means here.
  function reason(error, refused) {
    if (error.uncertain) return "The connection to the worker was interrupted.";
    return [400, 403].includes(error.status) ? refused : error.message;
  }

  // Replaces a list only when it changed, and keeps keyboard focus on the same row.
  const stamps = new Map();
  function fill(id, stamp, build) {
    const text = JSON.stringify(stamp);
    if (stamps.get(id) === text) return;
    stamps.set(id, text);
    const list = $(id);
    const focused = list.contains(document.activeElement) ? document.activeElement.dataset.key : null;
    list.replaceChildren(...build());
    if (focused) [...list.querySelectorAll("[data-key]")].find(item => item.dataset.key === focused)?.focus({preventScroll: true});
  }

  function spelled(tag, text, className) {
    const item = node(tag, "", className);
    literal(item, text);
    return item;
  }

  // ---- Overview ----------------------------------------------------------

  const FINISHED = 20;
  let board = null;

  function openBoard() {
    const context = board ??= {session: now.session, projects: null, error: "", at: 0, busy: false, filter: "", all: false, poller: null};
    let failures = 0;
    context.poller = poller(async signal => {
      context.busy = true;
      renderBoard();
      try {
        const result = await send(context.session, {op: "studio_dashboard"}, {signal, timeout: 30000});
        if (board !== context) return 0;
        if (!Array.isArray(result.projects)) throw new Error("The worker returned an invalid overview.");
        const list = value => Array.isArray(value) ? value.filter(item => item && typeof item === "object") : [];
        context.projects = list(result.projects).filter(item => typeof item.id === "string" && item.id).map(item => ({
          id: item.id, name: String(item.name || "Untitled project"), available: item.available === true,
          commit: typeof item.commit === "string" ? item.commit : "",
          tasks: list(item.tasks).filter(row => typeof row.id === "string" && row.id), runs: list(item.runs),
          resources: item.resources && typeof item.resources === "object" ? item.resources : {},
        }));
        if (!context.projects.some(item => item.id === context.filter)) context.filter = "";
        context.error = "";
        context.at = Date.now();
        failures = 0;
      } catch (error) {
        if (board !== context) return 0;
        // Leaving the overview cancels its read.
        if (signal.aborted) return 0;
        failures += 1;
        context.error = (context.projects ? "The overview could not be refreshed, so this is an earlier update. " : "The overview could not be loaded. ")
          + reason(error, "The worker refused the request.");
      } finally {
        context.busy = false;
      }
      renderBoard();
      return failures ? Math.min(60000, 5000 * 2 ** failures) : document.hidden ? 60000 : 10000;
    });
    context.poller.kick();
  }

  function closeBoard() {
    board?.poller?.stop();
    if (board) {
      board.poller = null;
      board.busy = false;
    }
  }

  function sessionRow({project, row}) {
    const [label, tone] = host.describe(row);
    const item = node("li");
    const button = node("button", "", "overview-row");
    const dot = node("span", "", "dot");
    const text = node("span", "", "overview-text");
    const state = node("span", label, "overview-state");
    button.type = "button";
    button.dataset.project = project.id;
    button.dataset.task = button.dataset.key = row.id;
    dot.dataset.tone = tone;
    state.dataset.tone = tone;
    text.append(node("strong", host.titleOf(row)),
      node("span", [project.name, row.title || row.conversation ? host.modeName(row) : "", row.model, short(row.id)].filter(Boolean).join(" · "), "muted"));
    button.append(dot, text, state, node("time", host.age(row.created_at)));
    button.addEventListener("click", () => void host.open(project.id, row.id));
    item.append(button);
    return item;
  }

  function projectRow(project) {
    const item = node("li");
    const button = node("button", "", "overview-project");
    const run = project.runs[0];
    const failed = project.runs.filter(entry => entry.state === "failed").length;
    button.type = "button";
    button.dataset.project = button.dataset.key = project.id;
    button.disabled = !project.available;
    button.append(node("strong", project.name));
    if (!project.available) {
      button.append(node("span", "Unavailable. The checkout may have moved or changed on the worker.", "overview-unavailable"));
    } else {
      const active = project.tasks.filter(row => row.state !== "closed").length;
      button.append(node("span", [short(project.commit), active === 1 ? "1 open session" : active + " open sessions"].filter(Boolean).join(" · "), "muted"));
      if (run) {
        const line = node("span", "", "overview-build muted");
        const dot = node("span", "", "dot");
        dot.dataset.tone = run.state === "success" ? "mint" : run.state === "failed" ? "red" : ["running", "queued"].includes(run.state) ? "peach" : "";
        line.append(dot, node("span", "CI: " + String(run.name || "Workflow") + " " + (words(run.state) || "Unknown").toLowerCase()
          + (failed > 1 ? ", " + failed + " recent failures" : "")));
        button.append(line);
      }
    }
    button.addEventListener("click", () => void host.open(project.id, null));
    item.append(button);
    return item;
  }

  function renderBoard() {
    const context = board;
    if (!context || shown !== "overview") return;
    const {projects} = context;
    $("overview").setAttribute("aria-busy", String(context.busy && !projects));
    $("overview-refresh").disabled = context.busy;
    show("overview-error", context.error);
    $("overview-body").hidden = !projects;
    $("overview-filter-label").hidden = !projects || projects.length < 2;
    if (!projects) return setText("overview-status", context.error ? "" : "Loading your projects…");
    const away = projects.filter(item => !item.available).length;
    const {active, limit} = projects.find(item => item.available)?.resources || {};
    setText("overview-status", [projects.length === 1 ? "1 project" : projects.length + " projects", away ? away + " unavailable" : "",
      Number.isFinite(active) && Number.isFinite(limit) ? active + " of " + limit + " guests running" : ""].filter(Boolean).join(" · "));
    fill("overview-filter", projects.map(item => [item.id, item.name]), () => [["", "All projects"], ...projects.map(item => [item.id, item.name])]
      .map(([value, name]) => {
        const option = node("option", name);
        option.value = value;
        return option;
      }));
    $("overview-filter").value = context.filter;

    const rows = projects.filter(item => item.available && (!context.filter || item.id === context.filter))
      .flatMap(project => project.tasks.map(row => ({project, row})))
      .sort((a, b) => (Number(b.row.created_at) || 0) - (Number(a.row.created_at) || 0));
    const stamp = items => items.map(({project, row}) => [project.id, project.name, row.id, host.titleOf(row), host.modeName(row), row.model,
      host.describe(row), host.age(row.created_at)]);
    const fillRows = (id, items) => fill(id, stamp(items), () => items.map(sessionRow));
    const attention = rows.filter(({row}) => host.needsOwner(row));
    const running = rows.filter(({row}) => row.state !== "closed" && !host.needsOwner(row));
    const finished = rows.filter(({row}) => row.state === "closed");
    fillRows("overview-attention", attention);
    fillRows("overview-active", running);
    fillRows("overview-finished", context.all ? finished : finished.slice(0, FINISHED));
    $("overview-calm").hidden = attention.length > 0;
    $("overview-idle").hidden = running.length > 0;
    $("overview-finished-section").hidden = !finished.length;
    $("overview-more").hidden = context.all || finished.length <= FINISHED;
    setText("overview-more", "Show " + (finished.length - FINISHED) + " more");
    fill("overview-projects", projects.map(item => [item.id, item.name, item.available, item.commit, item.runs,
      item.tasks.filter(row => row.state !== "closed").length]), () => projects.map(projectRow));
  }

  // ---- Host resources ----------------------------------------------------

  const CATEGORIES = [["vm", "Leftover VM files"], ["partial", "Partial files"], ["cache", "Caches"], ["ci", "CI output"],
    ["screenshots", "Screenshots"], ["patches", "Patches"], ["containers", "Container images"], ["active", "Open sessions"], ["worktrees", "Worktrees"], ["records", "Records"]];
  let machine = null;

  const amount = mib => mib >= 1024 ? (mib / 1024).toFixed(1) + " GiB" : Math.round(mib) + " MiB";

  const size = bytes => bytes < 1048576 ? Math.ceil(bytes / 1024) + " KiB" : amount(bytes / 1048576);

  function openMachine() {
    const context = machine = {session: now.session, data: null, error: "", poller: null};
    context.poller = poller(async signal => {
      const project = board?.projects?.find(item => item.available)?.id;
      if (!project) return 1000;
      try {
        const data = await send(context.session, {op: "studio_resources", project}, {signal, timeout: 30000});
        if (machine !== context) return 0;
        if (![data.memory, data.disk, data.vms, data.pressure, data.storage].every(item => item && typeof item === "object")) {
          throw new Error("The worker returned invalid host readings.");
        }
        context.data = data;
        context.error = "";
      } catch (error) {
        if (machine !== context || signal.aborted) return 0;
        context.error = (context.data ? "These are earlier readings. " : "") + reason(error, "The worker refused the request.");
      }
      renderMachine();
      return context.error || document.hidden ? 60000 : 20000;
    });
    context.poller.kick();
  }

  function closeMachine() {
    machine?.poller.stop();
    machine = null;
  }

  function meter(id, free, total) {
    const known = Number.isFinite(free) && Number.isFinite(total) && total > 0;
    const share = known ? Math.min(1, Math.max(0, free / total)) : 0;
    setText(id, known ? amount(free) + " free of " + amount(total) : "Unknown");
    $(id + "-bar").hidden = !known;
    $(id + "-bar").firstElementChild.style.width = (1 - share) * 100 + "%";
    $(id + "-bar").dataset.tone = share < .1 ? "red" : "";
  }

  function renderMachine() {
    $("host").hidden = !machine;
    if (!machine) return;
    const {data, error} = machine;
    show("host-note", error || (data ? "" : "Loading…"));
    $("host-body").hidden = !data;
    if (!data) return;
    const {memory, disk, vms, pressure} = data;
    meter("host-memory", memory.available_mib, memory.total_mib);
    meter("host-disk", disk.free_mib, disk.total_mib);
    setText("host-vms", vms.active + " of " + vms.limit + " in use" + (vms.queued ? ", " + vms.queued + " queued" : ""));
    const stalls = [["memory", pressure.memory], ["disk", pressure.io]].filter(([, value]) => Number.isFinite(value));
    setText("host-pressure", typeof pressure.reason === "string" ? pressure.reason
      : !pressure.reported ? "Pressure readings are unavailable."
        : "No pressure hold" + (stalls.length ? ". Stalled in the last minute: " + stalls.map(([name, value]) => name + " " + value + "%").join(", ") : "") + ".");
    $("host-pressure").dataset.tone = pressure.reason ? "peach" : "";
    const rows = CATEGORIES.map(([key, name]) => [name, Number(data.storage[key]) || 0]);
    setText("host-storage", size(rows.reduce((sum, [, bytes]) => sum + bytes, 0)));
    fill("host-categories", rows, () => rows.filter(([, bytes]) => bytes).map(([name, bytes]) => {
      const item = node("li", "", "host-head");
      item.append(node("span", name), node("span", size(bytes), "muted"));
      return item;
    }));
  }

  $("overview-refresh").addEventListener("click", () => {
    board?.poller?.kick();
    machine?.poller.kick();
  });
  $("overview-filter").addEventListener("change", () => {
    if (!board) return;
    board.filter = $("overview-filter").value;
    board.all = false;
    renderBoard();
  });
  $("overview-more").addEventListener("click", () => {
    if (!board) return;
    board.all = true;
    renderBoard();
    $("overview-finished").children[FINISHED]?.firstChild.focus();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    board?.poller?.kick();
    machine?.poller.kick();
  });

  // ---- Git ---------------------------------------------------------------

  const MESSAGE_LIMIT = 16 * 1024;
  const CODES = {A: ["added", "Added"], M: ["modified", "Modified"], D: ["deleted", "Deleted"], T: ["modified", "Type changed"]};
  // Commit messages survive a project switch. They leave with the connection.
  const messages = new Map();
  let git = null;
  let drawn = null;

  // A review token matches the patch on screen. Drop both when either could be out of date.
  function forget(context) {
    context.diff = null;
    context.review = null;
    context.reading = null;
  }

  const moved = context => Boolean(context.loaded && now.commit && now.commit !== context.commit && now.commit !== context.seen);
  const ready = context => context && git === context && !context.busy && !context.loading && !context.blocked && !moved(context)
    && now.live && !now.session.writing;

  async function loadGit(context, more = false) {
    if (context.busy) return;
    context.abort?.abort();
    const abort = context.abort = new AbortController();
    const offset = more ? context.offset : 0;
    const seen = now.commit;
    context.loading = true;
    context.error = "";
    if (!more) forget(context);
    renderGit();
    try {
      const result = await send(context.session, {op: "studio_git_status", project: context.project.id, offset},
        {signal: abort.signal, timeout: 30000});
      if (git !== context || context.abort !== abort) return;
      if (!Array.isArray(result.items) || !Number.isInteger(result.total)) throw new Error("The worker returned an invalid Git status.");
      const commit = typeof result.commit === "string" ? result.commit : "";
      if (more && (commit !== context.commit || result.total !== context.total)) return void loadGit(context);
      const items = result.items.filter(item => typeof item?.path === "string" && item.path).map(item => (
        {path: item.path, code: String(item.code || "  "), staged: item.staged === true, unstaged: item.unstaged === true}));
      const known = new Set(more ? context.items.map(item => item.path) : []);
      context.items = more ? [...context.items, ...items.filter(item => !known.has(item.path))] : items;
      Object.assign(context, {commit, seen, loaded: true, total: result.total, offset: offset + result.items.length,
        branch: String(result.branch || "Detached HEAD"), blocked: typeof result.blocked === "string" ? result.blocked : "",
        history: Array.isArray(result.history) ? result.history.filter(row => row && typeof row === "object") : []});
      context.more = result.items.length > 0 && context.offset < context.total;
    } catch (error) {
      if (git !== context || context.abort !== abort) return;
      context.error = "Git changes could not be loaded. " + reason(error, "The checkout may be busy or use an unsupported Git setup.");
    }
    context.loading = false;
    if (more) return renderGit();
    const {selected} = context;
    if (selected && !context.error && context.items.some(item => item.path === selected.path && (selected.staged ? item.staged : item.unstaged))) {
      void openDiff(context, selected.path, selected.staged);
    } else {
      if (!context.error) deselect(context);
      renderGit();
    }
  }

  function deselect(context) {
    context.selected = null;
    context.browsing = true;
    forget(context);
  }

  async function openDiff(context, path, staged) {
    if (git !== context || context.busy) return;
    const reading = {};
    forget(context);
    Object.assign(context, {selected: {path, staged}, reading, detail: "", browsing: false});
    renderGit();
    try {
      const result = await send(context.session, {op: "studio_git_diff", project: context.project.id, path, staged}, {timeout: 30000});
      if (git !== context || context.reading !== reading) return;
      if (typeof result.patch !== "string" || typeof result.token !== "string" || !result.token
          || result.path !== path || result.staged !== staged) throw new Error("The worker returned an invalid diff.");
      context.diff = {path, staged, patch: result.patch, token: result.token, commit: String(result.commit || "")};
    } catch (error) {
      if (git !== context || context.reading !== reading) return;
      context.detail = "This diff could not be loaded. " + reason(error, "The file may have changed. Refresh and choose it again.");
    }
    context.reading = null;
    renderGit();
    $("git-scroller").scrollTop = 0;
  }

  async function updateIndex() {
    const context = git;
    const diff = context?.diff;
    if (!diff || !allowed("index") || !ready(context)) return;
    const verb = diff.staged ? ["unstaged", "Unstaged "] : ["staged", "Staged "];
    const buttons = [...$(diff.staged ? "git-staged-list" : "git-unstaged-list").querySelectorAll("button")];
    const at = buttons.findIndex(button => button.dataset.path === diff.path);
    const next = (buttons[at + 1] || buttons[at - 1])?.dataset.key;
    context.busy = "index";
    context.note = "";
    renderGit();
    let done = false;
    try {
      const result = await write({op: "studio_git_update_index", project: context.project.id, path: diff.path, staged: diff.staged,
        reviewed: diff.token}, context.project, 45000);
      if (result.path !== diff.path || result.staged !== !diff.staged) throw new Error("The worker did not confirm the change. Check the lists below.");
      done = true;
      context.note = verb[1] + diff.path;
      context.tone = "mint";
      deselect(context);
    } catch (error) {
      context.note = error.uncertain ? "The worker did not confirm that " + diff.path + " was " + verb[0] + ". Check the lists below before trying again."
        : diff.path + " was not " + verb[0] + ". " + reason(error, "It changed after you opened it. Read the current diff first.");
      context.tone = "red";
      forget(context);
    }
    context.busy = "";
    if (git !== context) return;
    await loadGit(context);
    if (!done || git !== context || shown !== "git" || document.querySelector("dialog[open]")) return;
    // Move to the next file in the list without opening it, so a second press cannot act on an unread diff.
    const focus = document.activeElement;
    if (focus && focus !== document.body && !$("git-view").contains(focus)) return;
    ([...$("git-view").querySelectorAll(".git-file")].find(button => button.dataset.key === next) || $("git-refresh")).focus();
  }

  async function reviewCommit() {
    const context = git;
    const message = $("git-message").value;
    if (!allowed("commit") || !ready(context) || problem(message)) return;
    forget(context);
    const reading = {};
    Object.assign(context, {selected: null, reading, detail: "", note: "", browsing: false, reviewing: true});
    renderGit();
    try {
      const result = await send(context.session, {op: "studio_git_review_commit", project: context.project.id, message}, {timeout: 45000});
      if (git !== context || context.reading !== reading) return;
      if (["branch", "patch", "message", "token", "author"].some(key => typeof result[key] !== "string") || !result.token || !result.message) {
        throw new Error("The worker returned an invalid commit review.");
      }
      context.review = {branch: result.branch, commit: String(result.commit || ""), patch: result.patch, message: result.message,
        token: result.token, author: result.author, draft: message};
    } catch (error) {
      if (git !== context || context.reading !== reading) return;
      context.detail = "This commit cannot be made now. " + reason(error, "Check that something is staged and that Git has an author name and email.");
    }
    context.reading = null;
    context.reviewing = Boolean(context.review || context.detail);
    renderGit();
    $("git-scroller").scrollTop = 0;
    if (context.review && shown === "git") $("git-review-title").focus();
  }

  async function commit() {
    const context = git;
    const review = context?.review;
    if (!review || !allowed("commit") || !ready(context)) return;
    context.busy = "commit";
    context.note = "";
    renderGit();
    try {
      const result = await write({op: "studio_git_commit", project: context.project.id, message: review.message, reviewed: review.token},
        context.project, 60000);
      if (typeof result.commit !== "string" || !result.commit) throw new Error("The worker did not return the new commit. Check recent commits.");
      context.note = "Committed " + short(result.commit) + " to " + review.branch + ". Nothing was pushed.";
      context.tone = "mint";
      if (messages.get(context.project.id) === review.draft) messages.delete(context.project.id);
      if (git === context && $("git-message").value === review.draft) $("git-message").value = "";
      host.moved();
    } catch (error) {
      context.note = error.uncertain ? "The worker did not confirm the commit. Check recent commits before trying again. Your message is kept."
        : "Nothing was committed. " + reason(error, "The staged changes or the branch moved. Review the commit again.");
      context.tone = "red";
      if (error.uncertain) $("git-history").open = true;
    }
    context.busy = "";
    if (git !== context) return;
    closeReview(context);
    await loadGit(context);
    if (git === context && shown === "git" && [document.body, null].includes(document.activeElement)) $("git-refresh").focus();
  }

  function closeReview(context) {
    context.reviewing = false;
    context.detail = "";
    deselect(context);
  }

  // Says why a message cannot be reviewed, or "" when it can.
  function problem(message) {
    const context = git;
    if (!context?.loaded) return "Loading changes…";
    if (!context.items.some(item => item.staged) && !context.more) return "Stage a file first.";
    if (!message.trim()) return "Describe the staged changes.";
    if (encoder.encode(message.trim()).length > MESSAGE_LIMIT) return "Shorten the message to 16 KiB or less.";
    return "";
  }

  function fileRows(context, staged) {
    const items = context.items.filter(item => staged ? item.staged : item.unstaged);
    const side = staged ? "staged" : "unstaged";
    $("git-" + side).hidden = !items.length;
    fill("git-" + side + "-list", items.map(item => [item.path, item.code]), () => items.map(item => {
      const [kind, label] = CODES[item.code[staged ? 0 : 1]] || ["modified", "Changed"];
      const row = node("li");
      const button = node("button", "", "git-file patch-file");
      const badge = node("span", label[0], "badge");
      badge.dataset.kind = kind;
      badge.setAttribute("aria-label", label);
      badge.setAttribute("role", "img");
      button.type = "button";
      button.title = item.path;
      button.dataset.path = item.path;
      button.dataset.staged = String(staged);
      button.dataset.key = side + "\n" + item.path;
      button.append(badge, spelled("span", item.path, "patch-name"));
      button.addEventListener("click", () => {
        if (git !== context || context.busy) return;
        context.note = "";
        context.reviewing = false;
        void openDiff(context, item.path, staged);
      });
      row.append(button);
      return row;
    }));
    for (const button of $("git-" + side + "-list").querySelectorAll("button")) {
      const open = context.selected?.path === button.dataset.path && context.selected.staged === staged;
      if (open) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
      button.disabled = Boolean(context.busy);
    }
  }

  function renderGit() {
    const context = git;
    if (!context || shown !== "git") return;
    const {diff, review, selected, reviewing} = context;
    const stale = moved(context);
    const usable = ready(context);
    const detail = Boolean(selected || reviewing);
    $("git-view").dataset.pane = context.browsing || !detail ? "list" : "detail";
    $("git-view").setAttribute("aria-busy", String(Boolean(context.loading || context.busy || context.reading)));
    show("git-note", stale ? "The project moved to " + now.commit.slice(0, 12) + ". Refresh to review the current changes." : context.note);
    $("git-note").dataset.tone = stale ? "peach" : context.tone;

    setText("git-branch", context.loaded ? context.branch : "Git");
    setText("git-head", context.loading ? "Checking for changes…" : !context.loaded ? "" : [context.commit ? short(context.commit) : "No commits yet",
      context.total === 1 ? "1 changed file" : context.total + " changed files"].join(" · "));
    $("git-refresh").disabled = context.loading || Boolean(context.busy);
    show("git-blocked", context.blocked);
    show("git-error", context.error);
    fileRows(context, true);
    fileRows(context, false);
    show("git-none", context.loaded && !context.items.length && !context.loading ? "No tracked files have changed." : "");
    $("git-more").hidden = !context.more;
    $("git-more").disabled = context.loading || Boolean(context.busy);
    $("git-history").hidden = !context.history.length;
    fill("git-log", context.history, () => context.history.map(row => {
      const item = node("li");
      const meta = node("span", "", "muted");
      meta.append(node("code", short(row.commit)), " " + String(row.date || ""));
      item.append(spelled("span", String(row.subject || "No subject"), "git-subject"), meta);
      return item;
    }));

    const message = $("git-message");
    const why = problem(message.value);
    $("git-commit-form").hidden = !allowed("commit");
    message.disabled = context.busy === "commit";
    setText("git-message-note", why);
    $("git-review-commit").disabled = Boolean(why) || !usable || Boolean(context.reading) || Boolean(review);

    $("git-empty").hidden = detail;
    $("git-review").hidden = !detail;
    if (!detail) {
      const clean = context.loaded && !context.items.length;
      $("git-fox").className = "fox fox-" + (clean ? "asleep" : "curious");
      setText("git-empty-title", !context.loaded ? "" : clean ? "Nothing to review" : "Choose a file to review");
      setText("git-empty-text", !context.loaded ? "" : clean ? "Tracked files match the last commit."
        : allowed("index") ? "Read its exact diff before you stage or unstage it." : "This connection can read changes but not stage them.");
    }
    const patch = review || diff;
    const key = patch ? patch.token + "\0" + patch.patch : null;
    if (key !== drawn) {
      drawn = key;
      if (patch) context.count = draw({patch: patch.patch, target: $("git-diff"), prefix: "git-diff-"});
      else $("git-diff").replaceChildren();
    }
    $("git-facts").hidden = !review;
    for (const [id, value] of [["git-fact-branch", review?.branch], ["git-fact-parent", review && (review.commit || "None. This is the first commit.")],
      ["git-fact-author", review?.author], ["git-fact-message", review?.message]]) {
      if ($(id).dataset.value === (value || "")) continue;
      $(id).dataset.value = value || "";
      $(id).replaceChildren();
      if (value) value.split("\n").forEach((line, index) => {
        if (index) $(id).append("\n");
        literal($(id), line);
      });
    }
    if (!detail) return;
    const title = reviewing ? "Review this commit" : selected.path;
    if ($("git-review-title").dataset.value !== title) {
      $("git-review-title").dataset.value = title;
      $("git-review-title").replaceChildren();
      literal($("git-review-title"), title);
    }
    $("git-review-title").title = title;
    $("git-review-title").dataset.path = String(!reviewing);
    setText("git-review-meta", reviewing ? (review ? (context.count === 1 ? "1 staged file" : context.count + " staged files") : "")
      : selected.staged ? "Staged for the next commit" : "Changed in the working tree, not staged");
    show("git-review-state", context.reading ? (reviewing ? "Preparing the exact commit…" : "Loading the exact diff…") : context.detail
      || (patch && !patch.patch.trim() ? "Git reported no text to show for this change." : ""));
    const index = $("git-update-index");
    index.hidden = reviewing || !allowed("index") || !diff;
    index.disabled = !usable;
    setText("git-update-index", context.busy === "index" ? (selected?.staged ? "Unstaging…" : "Staging…") : selected?.staged ? "Unstage file" : "Stage file");
    const button = $("git-commit");
    button.hidden = !review;
    button.disabled = !usable;
    setText("git-commit", context.busy === "commit" ? "Committing…" : "Commit");
    $("git-back").disabled = Boolean(context.busy);
  }

  function openGit() {
    git = {session: now.session, project: now.project, items: [], total: 0, offset: 0, more: false, branch: "", commit: "", seen: "",
      blocked: "", history: [], loaded: false, loading: false, error: "", note: "", tone: "", busy: "", selected: null, reading: null,
      diff: null, review: null, reviewing: false, detail: "", browsing: true, count: 0, abort: null};
    $("git-message").value = messages.get(now.project.id) || "";
    void loadGit(git);
  }

  function reload() {
    if (!git || git.busy || git.loading) return;
    git.reviewing = false;
    git.detail = "";
    void loadGit(git);
  }

  $("git-refresh").addEventListener("click", () => {
    if (git) git.note = "";
    reload();
  });
  $("git-more").addEventListener("click", () => { if (git && !git.loading) void loadGit(git, true); });
  $("git-update-index").addEventListener("click", updateIndex);
  $("git-commit").addEventListener("click", commit);
  $("git-commit-form").addEventListener("submit", event => {
    event.preventDefault();
    if (!$("git-review-commit").disabled) void reviewCommit();
  });
  $("git-message").addEventListener("keydown", event => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && !event.isComposing && !event.repeat) {
      event.preventDefault();
      if (!$("git-review-commit").disabled) void reviewCommit();
    }
  });
  $("git-message").addEventListener("input", () => {
    if (!git) return;
    const text = $("git-message").value;
    if (text) messages.set(git.project.id, text);
    else messages.delete(git.project.id);
    // The review covers the message too, so an edit ends it.
    if (git.reviewing) closeReview(git);
    renderGit();
  });
  $("git-back").addEventListener("click", () => {
    const context = git;
    if (!context || context.busy) return;
    const key = context.selected && (context.selected.staged ? "staged" : "unstaged") + "\n" + context.selected.path;
    const reviewing = context.reviewing;
    closeReview(context);
    renderGit();
    (reviewing ? $("git-message") : [...$("git-view").querySelectorAll(".git-file")].find(button => button.dataset.key === key) || $("git-refresh")).focus();
  });
  for (const id of ["git-staged-list", "git-unstaged-list"]) {
    $(id).addEventListener("keydown", event => {
      if (!["ArrowDown", "ArrowUp"].includes(event.key)) return;
      const files = [...$("git-view").querySelectorAll(".git-file")];
      const next = files[files.indexOf(event.target.closest("button")) + (event.key === "ArrowDown" ? 1 : -1)];
      event.preventDefault();
      next?.focus();
    });
  }

  function clearGit() {
    git?.abort?.abort();
    git = null;
    drawn = null;
    $("git-message").value = "";
    $("git-history").open = false;
    $("git-diff").replaceChildren();
    for (const id of ["git-staged-list", "git-unstaged-list", "git-log"]) {
      stamps.delete(id);
      $(id).replaceChildren();
    }
    for (const id of ["git-branch", "git-head", "git-review-title", "git-review-meta", "git-fact-branch", "git-fact-parent",
      "git-fact-author", "git-fact-message"]) {
      setText(id, "");
      delete $(id).dataset.value;
    }
    $("git-review-title").title = "";
    for (const id of ["git-note", "git-blocked", "git-error", "git-none", "git-review-state"]) show(id, "");
  }

  return {
    // state: {session, project, row, view, live, commit}
    sync(state) {
      const entered = state.view !== shown;
      now = state;
      shown = state.view;
      if (shown === "overview") {
        if (!board?.poller) openBoard();
        renderBoard();
        if (!allowed("resources")) closeMachine();
        else if (!machine) openMachine();
        renderMachine();
      } else {
        closeBoard();
        closeMachine();
      }
      if (shown !== "git") return;
      if (git?.project !== now.project) {
        clearGit();
        openGit();
      } else if (entered) {
        reload();
      }
      renderGit();
    },
    drafts: () => [...messages.values()].filter(text => text.trim()).length,
    leaveProject: clearGit,
    // Forget everything held for a connection that has ended.
    clear() {
      closeBoard();
      closeMachine();
      renderMachine();
      board = null;
      clearGit();
      messages.clear();
      now = null;
      shown = "session";
      for (const id of ["overview-attention", "overview-active", "overview-finished", "overview-projects", "overview-filter", "host-categories"]) $(id).replaceChildren();
      stamps.clear();
      show("overview-error", "");
      setText("overview-status", "");
      $("overview-body").hidden = true;
    },
  };
};
