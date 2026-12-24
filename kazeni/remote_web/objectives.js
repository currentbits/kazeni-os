"use strict";

// Owner-approved objectives for Agent Studio: a reviewed plan, a bounded team and its export.
// studio.js owns the connection and decides which view is open. It calls sync()
// after every update. Everything received from the worker is rendered as text.
window.createStudioObjectives = host => {
  const $ = id => document.getElementById(id);
  const {send, poller, write, ask, node, setText, show, short, words} = host;
  const encoder = new TextEncoder();
  const bytes = text => encoder.encode(text).length;
  const {draw, literal} = window.createStudioDiff(node);

  const GOAL_LIMIT = 4096;
  const ASSIGNMENT_LIMIT = 1536;
  const PR_TITLE_LIMIT = 255;
  const PR_BODY_LIMIT = 32768;
  const PAGE = 20;
  const BACKLOG_PREVIEW = 5;
  const APPROVAL_SECONDS = 24 * 60 * 60;
  const OPTIONS = ["queue", "repair", "branch"];
  const REPAIR = "8 additional turns and 15 minutes";
  const OID = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
  const FORGES = {forgejo: "Forgejo", github: "GitHub", gitlab: "GitLab", gitea: "Gitea"};
  const WORKFLOW = /^[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,100}\.ya?ml$/;
  const PROVIDERS = {local: "Local model on the worker", openai: "OpenAI", anthropic: "Anthropic"};
  const STATES = {
    queued: ["Queued", ""], repairing: ["Repairing", "mint"],
    starting: ["Starting", "mint"], running: ["Running", "mint"], verifying: ["Running CI", "mint"],
    ready: ["Ready to review", "peach"], failed: ["Failed", "red"], cancelled: ["Cancelled", ""],
  };
  const CI = {
    disabled: ["Disabled", ""], pending: ["Waiting", ""], queued: ["Queued", ""], running: ["Running", "mint"],
    success: ["Passed", "mint"], failed: ["Failed", "red"], cancelled: ["Cancelled", ""],
  };
  const ACTIVE = new Set(["queued", "starting", "running", "verifying", "repairing"]);

  let now = null;
  let shown = "session";
  let board = null;
  let drawn = null;

  const allowed = scope => Boolean(now?.session.scopes.includes(scope));
  const current = context => Boolean(now && context && now.session === context.session && now.project === context.project);
  const plural = (count, one, many = one + "s") => count + " " + (count === 1 ? one : many);
  const described = (names, state) => (Object.hasOwn(names, state) ? names[state] : [words(state) || "Unknown", ""]);
  const orderName = strategy => strategy === "parallel" ? "In parallel" : strategy === "sequence" ? "In sequence" : words(strategy) || "Not reported";

  // The gateway answers most refusals with one generic sentence. Say what it means here.
  function reason(error, refused) {
    if (error.uncertain) return "The connection to the worker was interrupted.";
    return [400, 403].includes(error.status) ? refused : error.message;
  }

  // Only a plain HTTPS address becomes a link.
  function safeLink(value) {
    if (typeof value !== "string" || value.length > 2048) return "";
    try {
      const url = new URL(value);
      return url.protocol === "https:" && !url.username && !url.password ? url.href : "";
    } catch {
      return "";
    }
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

  function spell(id, text) {
    fill(id, text, () => {
      const parts = document.createDocumentFragment();
      text.split("\n").forEach((line, index) => {
        if (index) parts.append("\n");
        literal(parts, line);
      });
      return [parts];
    });
  }

  function spelled(tag, text, className) {
    const item = node(tag, "", className);
    literal(item, text);
    return item;
  }

  function icon(name) {
    const [svg, use] = ["svg", "use"].map(tag => document.createElementNS("http://www.w3.org/2000/svg", tag));
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    use.setAttribute("href", "#i-" + name);
    svg.append(use);
    return svg;
  }

  function dotted(tone) {
    const dot = node("span", "", "dot");
    dot.dataset.tone = tone;
    return dot;
  }

  // ---- List --------------------------------------------------------------

  const summary = item => ({session: item.session, title: String(item.title || "Untitled objective"),
    commit: typeof item.commit === "string" ? item.commit : "", state: String(item.state || ""), created: item.created_at});
  const listed = item => typeof item?.session === "string" && Boolean(item.session);

  function openBoard() {
    const context = board = {session: now.session, project: now.project, items: null, total: 0, pages: 1, busy: false, error: "",
      note: "", tone: "", browsing: true, open: null, poller: null,
      backlog: allowed("backlog") ? {data: null, error: "", busy: "", unsure: null, changes: 0, all: false, poller: null} : null,
      budget: allowed("budget") ? {data: null, error: "", poller: null} : null};
    watchBoard(context);
  }

  // Grants without the backlog or budget scope never ask for either.
  function watchBoard(context) {
    watchList(context);
    if (context.backlog) watchBacklog(context);
    if (context.budget) watchBudget(context);
  }

  function refresh(context) {
    for (const item of [context, context.open, context.backlog, context.budget]) item?.poller?.kick();
  }

  function watchList(context) {
    let failures = 0;
    context.poller = poller(async signal => {
      context.busy = true;
      render();
      try {
        const items = new Map();
        let total = 0;
        // Reads every page on screen, so an older objective cannot keep an outdated state.
        for (let page = 0; page < context.pages; page += 1) {
          const result = await send(context.session, {op: "studio_objectives", project: context.project.id, offset: page * PAGE}, {signal});
          if (board !== context) return 0;
          if (!Array.isArray(result.items) || !Number.isInteger(result.total)) throw new Error("The worker returned an invalid list.");
          total = result.total;
          for (const item of result.items.filter(listed)) items.set(item.session, summary(item));
          if ((page + 1) * PAGE >= total || !result.items.length) break;
        }
        context.items = [...items.values()];
        context.total = total;
        context.error = "";
        failures = 0;
        if (!context.open && context.items.length) openDetail(context, context.items[0].session);
      } catch (error) {
        if (board !== context || signal.aborted) return 0;
        failures += 1;
        context.error = (context.items ? "The list could not be refreshed, so this is an earlier update. " : "Objectives could not be loaded. ")
          + reason(error, "The worker refused the request.");
      } finally {
        context.busy = false;
      }
      render();
      if (failures) return Math.min(60000, 5000 * 2 ** failures);
      return document.hidden ? 60000 : context.items.some(item => ACTIVE.has(item.state)) ? 8000 : 30000;
    });
    context.poller.kick();
  }

  function pause() {
    if (!board) return;
    for (const item of [board, board.open, board.backlog, board.budget]) {
      item?.poller?.stop();
      if (item) item.poller = null;
    }
    board.busy = false;
  }

  // ---- Backlog -----------------------------------------------------------

  function readBacklog(result) {
    const {items, active, total} = result;
    const sessions = Array.isArray(items) && items.every(listed) ? new Set(items.map(item => item.session)) : null;
    // Order matters here, so refuse the whole answer instead of skipping part of it.
    if (!sessions || sessions.size !== items.length || typeof result.paused !== "boolean" || typeof result.revision !== "string"
        || !result.revision || !Number.isSafeInteger(total) || total < items.length || active !== null && (typeof active !== "string" || !active)) {
      throw new Error("The worker returned an invalid backlog.");
    }
    return {paused: result.paused, revision: result.revision, active, total,
      items: items.map(item => ({session: item.session, title: String(item.title || "Untitled objective"), created: item.created_at}))};
  }

  function watchBacklog(context) {
    const {backlog} = context;
    let failures = 0;
    backlog.poller = poller(async signal => {
      const {changes, unsure} = backlog;
      try {
        const data = readBacklog(await send(context.session, {op: "studio_backlog", project: context.project.id}, {signal}));
        if (board !== context || signal.aborted) return 0;
        // An answer that overlaps a change may describe the order it replaced.
        if (backlog.busy || backlog.changes !== changes) return 1000;
        const order = item => item && JSON.stringify([item.active, item.items.map(row => row.session)]);
        const moved = backlog.data && order(backlog.data) !== order(data);
        backlog.data = data;
        backlog.error = "";
        failures = 0;
        if (backlog.unsure === unsure) backlog.unsure = null;
        if (moved) context.poller?.kick();
      } catch (error) {
        if (board !== context || signal.aborted) return 0;
        failures += 1;
        backlog.error = (backlog.data ? "The backlog could not be refreshed, so this is an earlier update. " : "The backlog could not be loaded. ")
          + reason(error, "The worker refused the request.");
      }
      render();
      renderForm();
      if (failures) return Math.min(60000, 5000 * 2 ** failures);
      return document.hidden ? 60000 : backlog.data.active || backlog.data.items.length ? 8000 : 30000;
    });
    backlog.poller.kick();
  }

  // Changes need the order on screen to be the latest one the worker reported.
  const changeable = backlog => Boolean(backlog?.data && !backlog.busy && !backlog.unsure && !backlog.error
    && now?.live && !now.session.writing && !now.project.uncertain);

  async function updateBacklog(action, session = "") {
    const context = board;
    const backlog = context?.backlog;
    if (!changeable(backlog) || action === "first" && !backlog.data.items.some(item => item.session === session)) return;
    backlog.busy = action;
    context.note = "";
    try {
      const result = await write({op: "studio_update_backlog", project: context.project.id, revision: backlog.data.revision, action, session},
        context.project, 20000);
      let data;
      try {
        data = readBacklog(result);
        if (action !== "first" && data.paused !== (action === "pause")) throw new Error("The worker did not confirm it.");
      } catch (error) {
        throw Object.assign(error, {uncertain: true});
      }
      Object.assign(backlog, {data, error: ""});
      if (action === "first") {
        Object.assign(context, data.items[0]?.session === session ? {note: "Moved to the front of the backlog.", tone: "mint"}
          : {note: "The worker accepted the move, but the backlog has changed since. Check the order below.", tone: "peach"});
      }
    } catch (error) {
      // Nothing is sent again. The next read supplies the current order and its revision.
      backlog.unsure = {};
      Object.assign(context, {tone: "red", note: error.uncertain ? "The worker did not confirm the backlog change. Check the backlog below before trying again."
        : "The backlog was not changed. " + reason(error, "It may have changed since it was last read. Check the order below, then try again.")});
    }
    backlog.busy = "";
    backlog.changes += 1;
    if (board !== context) return;
    backlog.poller?.kick();
    context.poller?.kick();
    render();
    // The button that was pressed may be gone, so keep the keyboard close to it.
    const focused = document.activeElement;
    if (shown !== "objectives" || focused !== document.body && !$("backlog").contains(focused)) return;
    const row = [...$("backlog").querySelectorAll(".objective-row")].find(item => item.dataset.session === session);
    (row || ($("backlog-toggle").disabled ? $("objectives-refresh") : $("backlog-toggle"))).focus({preventScroll: true});
  }

  function left(created) {
    if (!Number.isFinite(created)) return "";
    const seconds = created + APPROVAL_SECONDS - Date.now() / 1000;
    return seconds <= 0 ? "Approval expired" : "Expires in " + (seconds < 60 ? "under 1m" : seconds < 3600 ? Math.floor(seconds / 60) + "m"
      : Math.min(24, Math.floor(seconds / 3600)) + "h");
  }

  function backlogRow({session, title, detail, position}) {
    const row = node("li");
    const button = node("button", "", "objective-row");
    const text = node("span", "", "overview-text");
    button.type = "button";
    button.dataset.session = button.dataset.key = session;
    text.append(spelled("strong", title), node("span", detail, "muted"));
    button.append(position ? node("span", String(position), "backlog-position") : dotted("mint"), text);
    button.addEventListener("click", () => choose(session));
    row.append(button);
    if (position > 1) {
      const first = node("button", "", "icon-button quiet backlog-first");
      first.type = "button";
      first.dataset.key = "first " + session;
      first.title = "Move to front";
      first.setAttribute("aria-label", "Move number " + position + " to the front");
      first.append(icon("first"));
      first.addEventListener("click", () => void updateBacklog("first", session));
      row.append(first);
    }
    return row;
  }

  function renderBacklog(context) {
    const {backlog} = context;
    $("backlog").hidden = !backlog;
    if (!backlog) return;
    const {data, busy, error} = backlog;
    const items = data?.items || [];
    const usable = changeable(backlog);
    const {active = null, paused = false} = data || {};
    show("backlog-count", data?.total ? data.total + " waiting" : "");
    show("backlog-state", paused ? "Paused" : "");
    $("backlog-state").dataset.tone = "peach";
    $("backlog-toggle").hidden = !data;
    $("backlog-toggle").disabled = !usable;
    setText("backlog-toggle", busy === "pause" ? "Pausing…" : busy === "resume" ? "Resuming…" : paused ? "Resume" : "Pause");
    show("backlog-text", !data ? error ? "" : "Loading the backlog…"
      : paused ? active ? "The running team continues. Nothing else starts until you resume." : "Nothing starts until you resume." + (items.length ? " Approvals still expire." : "")
        : items.length ? "Starts one at a time from the top while the owner’s queue service is running."
          : active ? "Nothing else is waiting." : "Nothing is waiting. Queue a new objective to add it here.");
    show("backlog-error", error);

    const known = active && (context.items?.find(item => item.session === active) || context.open?.data?.session === active && context.open.data);
    const running = active ? [{session: active, title: known?.title || "Objective " + short(active), detail: "Running now"}] : [];
    fill("backlog-active", running, () => running.map(backlogRow));
    const rows = (backlog.all ? items : items.slice(0, BACKLOG_PREVIEW))
      .map((item, index) => ({session: item.session, title: item.title, detail: left(item.created), position: index + 1}));
    fill("backlog-list", rows, () => rows.map(backlogRow));
    for (const button of $("backlog").querySelectorAll(".backlog-first")) button.disabled = !usable;
    for (const button of $("backlog").querySelectorAll(".objective-row")) {
      if (button.dataset.session === context.open?.id) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
    }
    $("backlog-more").hidden = items.length <= BACKLOG_PREVIEW;
    $("backlog-more").setAttribute("aria-expanded", String(backlog.all));
    setText("backlog-more", backlog.all ? "Show fewer" : "Show " + (items.length - BACKLOG_PREVIEW) + " more waiting");
    show("backlog-rest", data && data.total > items.length ? "Only the first " + items.length + " of " + data.total + " are listed." : "");
  }

  // ---- Budget ------------------------------------------------------------

  // Amounts are exact decimal strings with up to 12 places. Keep them exact.
  function units(value) {
    const match = typeof value === "string" && value.length <= 40 && /^(\d+)(?:\.(\d{1,12}))?$/.exec(value);
    if (!match) throw new Error("The worker returned an invalid budget.");
    return BigInt(match[1] + (match[2] || "").padEnd(12, "0"));
  }

  function usd(value) {
    if (value > 0n && value < 10n ** 8n) return "under $0.0001";
    const digits = String(value).padStart(13, "0");
    const cents = digits.slice(-12, -8).replace(/0{1,2}$/, "");
    return "$" + BigInt(digits.slice(0, -12)).toLocaleString("en-US") + "." + cents;
  }

  function readBudget(result) {
    const limit = value => value === null ? null : units(value);
    if ([result.active, result.unknown].some(value => !Number.isSafeInteger(value) || value < 0)) {
      throw new Error("The worker returned an invalid budget.");
    }
    return {limit: limit(result.limit), agent: limit(result.agent_limit), spent: units(result.spent), reserved: units(result.reserved),
      active: result.active, unknown: result.unknown};
  }

  function watchBudget(context) {
    const {budget} = context;
    let failures = 0;
    budget.poller = poller(async signal => {
      try {
        const data = readBudget(await send(context.session, {op: "studio_budget", project: context.project.id}, {signal}));
        if (board !== context || signal.aborted) return 0;
        Object.assign(budget, {data, error: ""});
        failures = 0;
      } catch (error) {
        if (board !== context || signal.aborted) return 0;
        failures += 1;
        budget.error = (budget.data ? "Spend could not be refreshed, so this is an earlier update. " : "Spend could not be loaded. ")
          + reason(error, "The worker refused the request.");
      }
      render();
      if (failures) return Math.min(60000, 5000 * 2 ** failures);
      return !document.hidden && (budget.data.active || context.items?.some(item => ACTIVE.has(item.state))) ? 15000 : 60000;
    });
    budget.poller.kick();
  }

  function renderBudget({budget}) {
    $("budget").hidden = !budget;
    if (!budget) return;
    const {data, error} = budget;
    const limited = Boolean(data && (data.limit !== null || data.agent !== null));
    const reached = Boolean(data && data.limit !== null && data.spent + data.reserved >= data.limit);
    setText("budget-amount", !data ? error ? "Unavailable" : "Loading…" : !limited ? "No limit"
      : usd(data.spent) + (data.limit === null ? "" : " of " + usd(data.limit)));
    $("budget-bar").hidden = !data || data.limit === null;
    if (data && data.limit !== null) {
      const share = value => data.limit ? Number(value * 1000n / data.limit) / 10 : 100;
      const spent = Math.min(100, share(data.spent));
      $("budget-bar-spent").style.width = spent + "%";
      $("budget-bar-reserved").style.width = Math.min(100 - spent, share(data.reserved)) + "%";
      $("budget-bar").dataset.tone = reached || data.unknown ? "red" : "";
    }
    const unknown = data?.unknown ? plural(data.unknown, "model request") + (data.unknown === 1 ? " has" : " have") + " an unknown cost" : "";
    show("budget-alert", error || (unknown ? limited ? "Paid model requests are blocked because " + unknown + ". The owner must review usage on the worker." : unknown + "."
      : reached ? data.active ? "Spend and reservations reach the project limit." : "The project limit is reached." : ""));
    show("budget-text", !data ? "" : !limited ? "Spend is only recorded while a limit is set." + (data.spent ? " Recorded so far: " + usd(data.spent) + "." : "")
      : [data.active && usd(data.reserved) + " is reserved for " + plural(data.active, "request") + " in progress.",
        data.limit === null && "No project limit.", data.agent !== null && "Each agent can spend up to " + usd(data.agent) + ".",
        "The owner sets limits on the worker."].filter(Boolean).join(" "));
  }

  // ---- Detail ------------------------------------------------------------

  const showing = (context, detail) => board === context && context.open === detail;

  function openDetail(context, id) {
    if (context.open?.id === id) return;
    context.open?.poller?.stop();
    context.open = {id, data: null, error: "", busy: false, unsure: null, export: null, reading: false, exported: false,
      exportError: "", poller: null};
    watchDetail(context, context.open);
  }

  function readDetail(result, id) {
    if (typeof result.state !== "string" || !Array.isArray(result.members) || result.session !== id) {
      throw new Error("The worker returned an invalid objective.");
    }
    const list = value => Array.isArray(value) ? value.filter(item => item && typeof item === "object") : [];
    const run = value => ({state: String(value.state || "disabled"), run: String(value.run_id || ""), jobs: list(value.jobs)});
    const object = value => value && typeof value === "object" && !Array.isArray(value) ? value : null;
    const local = object(result.local_branch);
    const valid = Boolean(local && typeof local.branch === "string" && local.branch && typeof local.sha256 === "string"
      && OID.test(local.head) && OID.test(local.base));
    const publication = object(result.publication);
    const branchError = typeof result.branch_error === "string" ? result.branch_error : "";
    return {...summary(result), goal: String(result.goal || ""),
      assignments: Array.isArray(result.assignments) ? result.assignments.map(String) : [],
      strategy: String(result.strategy || ""), turns: result.turns, minutes: result.minutes, provider: String(result.provider || ""),
      model: String(result.model || ""), workflow: String(result.workflow || ""),
      members: list(result.members).filter(item => typeof item.id === "string" && item.id),
      ci: run(object(result.ci) || {}), previous: object(result.previous_ci) && run(result.previous_ci),
      queue: result.queue === true, repair: result.repair === true, branch: result.branch === true,
      export_id: result.export_id === result.repair_id ? result.export_id : null,
      repairId: typeof result.repair_id === "string" ? result.repair_id : "",
      local: valid ? {branch: local.branch, head: local.head, base: local.base, sha256: local.sha256} : null,
      branchError: branchError || (local && !valid ? "The worker returned invalid branch details." : ""),
      publication: publication && readPublication(publication), recoverable: result.recoverable === true,
      sha256: typeof result.sha256 === "string" ? result.sha256 : "", error: typeof result.error === "string" ? result.error : ""};
  }

  // An unfamiliar state counts as uncertain, so it never permits another publish.
  const readPublication = value => ({state: ["published", "publishing"].includes(value.state) ? value.state : "uncertain",
    url: safeLink(value.url), number: Number.isSafeInteger(value.number) && value.number > 0 ? value.number : 0,
    branch: typeof value.branch === "string" ? value.branch : ""});

  function watchDetail(context, detail) {
    let failures = 0;
    detail.poller = poller(async signal => {
      const unsure = detail.unsure;
      try {
        const data = readDetail(await send(context.session, {op: "studio_objective", project: context.project.id, session: detail.id},
          {signal, reports: true}), detail.id);
        if (!showing(context, detail)) return 0;
        // A review belongs to one export. Drop it if the worker now reports another.
        if (detail.export && detail.export.sha256 !== data.sha256) {
          Object.assign(detail, {export: null, exported: false});
          Object.assign(context, {note: "The export changed. Review it again.", tone: "peach"});
        }
        detail.data = data;
        if (data.publication) unconfirmed.delete(prKey(context, detail));
        detail.error = "";
        failures = 0;
        if (detail.unsure === unsure) detail.unsure = null;
        const row = context.items?.find(item => item.session === detail.id);
        if (row) row.state = data.state;
      } catch (error) {
        if (!showing(context, detail) || signal.aborted) return 0;
        failures += 1;
        detail.error = (detail.data ? "Progress could not be refreshed, so this is an earlier update. " : "This objective could not be loaded. ")
          + reason(error, "The worker refused the request.");
      }
      render();
      renderPr();
      renderRecover();
      if (failures) return Math.min(60000, 3000 * 2 ** failures);
      if (document.hidden) return 30000;
      if (detail.data.state === "queued") return 10000;
      return ACTIVE.has(detail.data.state) || detail.data.publication?.state === "publishing" ? 3000 : 30000;
    });
    detail.poller.kick();
  }

  function choose(id, focus = true) {
    const context = board;
    if (!context) return;
    context.browsing = false;
    context.note = "";
    openDetail(context, id);
    render();
    $("objective-scroller").scrollTop = 0;
    if (focus) $("objective-title").focus({preventScroll: true});
  }

  async function cancel() {
    const context = board;
    const detail = context?.open;
    const usable = () => showing(context, detail) && ACTIVE.has(detail.data?.state) && !detail.busy && !detail.unsure && now?.live;
    if (!usable()) return;
    const waiting = detail.data.state === "queued";
    if (!await ask("Cancel this objective?", detail.data.title + (waiting ? " will leave the queue. If its team has just started, that stops too."
      : " will stop. Its agents and any CI run shut down, and unfinished work is lost."),
      "Cancel objective") || !usable()) return;
    detail.busy = true;
    context.note = "";
    render();
    let note = waiting ? "Cancellation requested." : "Cancellation requested. The team is shutting down.";
    let tone = "mint";
    try {
      const result = await write({op: "studio_cancel_objective", project: context.project.id, session: detail.id}, context.project, 20000);
      if (result.ok !== true) throw new Error("The worker did not confirm it. Check the state below.");
    } catch (error) {
      if (error.uncertain) detail.unsure = {};
      note = error.uncertain ? "The worker did not confirm the cancellation. Check the state below before trying again."
        : "The objective was not cancelled. " + reason(error, "It may have finished already.");
      tone = "red";
    }
    detail.busy = false;
    if (showing(context, detail)) {
      Object.assign(context, {note, tone});
      refresh(context);
      host.moved();
    }
    render();
  }

  // Loads the exact export once. The caller renders the result.
  async function loadExport(context, detail) {
    const {sha256} = detail.data;
    Object.assign(detail, {reading: true, exportError: ""});
    render();
    try {
      const result = await send(context.session, {op: "studio_objective_review", project: context.project.id, session: detail.id},
        {timeout: 45000});
      if (["commit", "patch", "sha256", "title", "body"].some(key => typeof result[key] !== "string")) {
        throw new Error("The worker returned an invalid export.");
      }
      if (result.sha256 !== sha256 || detail.data.sha256 !== sha256) throw new Error("The export changed while it loaded. Try again.");
      detail.export = {commit: result.commit, patch: result.patch, sha256, title: result.title, body: result.body};
    } catch (error) {
      detail.exportError = "The export could not be loaded. " + reason(error, "It may no longer be available on the worker.");
    }
    detail.reading = false;
  }

  async function openExport() {
    const context = board;
    const detail = context?.open;
    if (!detail?.data?.sha256) return;
    if (detail.reading) {
      detail.exported = true;
      return render();
    }
    Object.assign(detail, {exported: true, exportError: ""});
    context.note = "";
    $("objective-export-scroller").scrollTop = 0;
    if (!detail.export) {
      const loading = loadExport(context, detail);
      $("objective-title").focus({preventScroll: true});
      await loading;
    }
    render();
    if (showing(context, detail) && shown === "objectives") $("objective-title").focus({preventScroll: true});
  }

  function closeExport() {
    if (!board?.open) return;
    board.open.exported = false;
    board.open.exportError = "";
    board.note = "";
    render();
    $("objective-export-open").focus();
  }

  async function copyDraft() {
    const context = board;
    const detail = context?.open;
    const draft = detail?.export;
    if (!draft) return;
    let note = "Copied the pull request draft. Nothing was published.";
    let tone = "mint";
    try {
      await navigator.clipboard.writeText(draft.title + "\n\n" + draft.body);
    } catch {
      note = "This browser blocked copying. Select the draft below and copy it.";
      tone = "peach";
    }
    if (!showing(context, detail)) return;
    Object.assign(context, {note, tone});
    render();
  }

  // ---- Rendering ---------------------------------------------------------

  function listRow(item) {
    const [label, tone] = described(STATES, item.state);
    const row = node("li");
    const button = node("button", "", "objective-row");
    const text = node("span", "", "overview-text");
    button.type = "button";
    button.dataset.session = button.dataset.key = item.session;
    text.append(spelled("strong", item.title), node("span", [label, short(item.commit)].filter(Boolean).join(" · "), "muted"));
    button.append(dotted(tone), text, node("time", host.age(item.created)));
    button.addEventListener("click", () => choose(item.session));
    row.append(button);
    return row;
  }

  function memberRow(member) {
    const [label, tone] = member.label;
    const row = node("li");
    const button = node("button", "", "overview-row objective-member");
    const text = node("span", "", "overview-text");
    const state = node("span", label, "overview-state");
    button.type = "button";
    button.dataset.member = button.dataset.key = member.id;
    state.dataset.tone = tone;
    text.append(spelled("strong", member.title), node("span", [words(member.role), short(member.id)].filter(Boolean).join(" · "), "muted"));
    button.append(dotted(tone), text, state, node("span", "Open", "objective-go"));
    button.addEventListener("click", () => { if (board) void host.open(board.project.id, member.id); });
    row.append(button);
    return row;
  }

  const repaired = data => Boolean(data.state === "repairing" || data.repairId || data.previous);
  // Whether CI has started again on the repaired patch.
  const rerun = data => Boolean(data.previous && data.ci.run && data.ci.run !== data.previous.run);

  // Returns [name, state] for each stage. A stage is done, current, stopped or still to come.
  function stages(data) {
    const fixed = repaired(data);
    const tested = fixed || data.ci.state !== "disabled";
    const queued = data.queue || data.state === "queued";
    const keys = [queued && "Queue", "Prepare", "Team", tested && "CI", fixed && "Repair", fixed && "CI again",
      "Review"].filter(Boolean);
    const stopped = ["failed", "cancelled"].includes(data.state);
    let at = "Team";
    if (data.state === "ready") at = "Review";
    else if (data.state === "queued" || stopped && queued && !data.members.length) at = "Queue";
    else if (data.state === "starting") at = "Prepare";
    else if (data.state === "repairing") at = "Repair";
    else if (data.state === "verifying") at = fixed ? "CI again" : tested ? "CI" : "Review";
    else if (stopped && fixed) at = rerun(data) ? "CI again" : "Repair";
    else if (stopped && data.sha256 && tested) at = "CI";
    const position = keys.indexOf(at);
    return keys.map((name, index) => [name, name === "CI" && fixed ? "failed" : index < position ? "done" : index > position ? "todo"
      : stopped ? data.state : "current"]);
  }

  function explain(data) {
    const finished = data.members.filter(item => item.state === "closed").length;
    const jobs = data.ci.jobs;
    const tally = jobs.length ? ": " + jobs.filter(job => job.state === "success").length + " of " + plural(jobs.length, "job") + " passed." : ".";
    if (data.state === "queued") {
      if (board?.backlog?.data?.paused) {
        return ["Queued, but the backlog is paused. It cannot start until someone resumes the backlog, and its approval still expires after 24 hours.", "asleep"];
      }
      return ["Queued on the worker. It can wait up to 24 hours and starts only while the owner’s queue service is running.", "asleep"];
    }
    if (data.state === "repairing") return ["CI failed. An agent is repairing the patch, then CI runs once more.", "curious"];
    if (data.state === "starting") return ["The worker is preparing the team’s VMs.", "curious"];
    if (data.state === "running") return [finished + " of " + plural(data.members.length, "agent") + " finished.", "curious"];
    if (data.state === "verifying") {
      return [(repaired(data) ? "The repair finished. CI is testing the new export" : "The team finished. CI is testing its export") + tally, "curious"];
    }
    if (data.state === "ready") {
      const skipped = data.ci.jobs.filter(job => job.state === "skipped").length;
      const checked = skipped ? "CI passed, but " + plural(skipped, "job") + (skipped === 1 ? " was" : " were") + " skipped" : "CI passed";
      return [data.ci.state === "success" && repaired(data) ? checked + " after one automatic repair. The export is ready to review."
        : data.ci.state === "success" ? "The team finished. " + checked + ". The export is ready to review."
        : data.ci.state === "disabled" ? "The team finished. CI was off, so check the export yourself." : "The export is ready to review.", "happy"];
    }
    if (data.state === "cancelled") return ["This objective was cancelled." + (data.sha256 ? " Its export is still available." : ""), "asleep"];
    if (data.state === "failed") {
      if (recoverable(data)) return ["This objective was interrupted. You can review how it would continue from the original team.", "curious"];
      if (data.queue && !data.members.length) return ["This objective ended before its team started.", "asleep"];
      if (repaired(data)) {
        return [(rerun(data) && data.ci.state === "failed" ? "CI failed again after the automatic repair." : "The automatic repair did not finish.")
          + (data.sha256 ? " You can still review the export." : ""), "asleep"];
      }
      return [data.sha256 ? (data.ci.state === "failed" ? "The team finished, but CI failed. You can still review the export."
        : "This objective did not pass every step. You can still review the export.") : "The team did not produce an export.", "asleep"];
    }
    return [words(data.state) || "Waiting for the worker.", "curious"];
  }

  function jobRows(id, run) {
    const jobs = run.jobs.map(job => [String(job.name || "Job"), String(job.state || "")]);
    fill(id, jobs, () => jobs.map(([name, state]) => {
      const [text, shade] = described(CI, state);
      const item = node("li");
      item.append(dotted(shade), spelled("span", name), node("span", text, "muted"));
      return item;
    }));
  }

  function toned(id, [label, tone]) {
    setText(id, label);
    $(id).dataset.tone = tone;
  }

  function renderRepair(data) {
    const fixed = repaired(data);
    $("objective-repair-section").hidden = !data.repair && !fixed;
    const ended = !ACTIVE.has(data.state);
    toned("objective-repair-state", !fixed ? [!ended ? "Standing by" : data.state === "ready" ? "Not needed" : "Not used", ""]
      : data.state === "repairing" ? ["Repairing", "mint"] : !ended ? ["Checking", "mint"] : data.state === "cancelled" ? ["Cancelled", ""]
        : rerun(data) ? data.ci.state === "success" ? ["CI passed", "mint"] : ["CI failed again", "red"] : ["Did not finish", "red"]);
    setText("objective-repair-text", !fixed ? "If CI fails, one agent gets " + REPAIR + ", then CI runs once more."
      : "One attempt, limited to " + REPAIR + "." + (data.previous ? " The first CI run"
        + (data.previous.run ? " (" + short(data.previous.run) + ")" : "") + " reported:" : ""));
    jobRows("objective-repair-jobs", fixed && data.previous || {jobs: []});
    $("objective-repair-open").hidden = !data.repairId;
  }

  function renderBranch(context, detail) {
    const {data} = detail;
    const {local, publication} = data;
    const ended = !ACTIVE.has(data.state);
    $("objective-branch-section").hidden = !data.branch && !local && !data.branchError && !publication;
    toned("objective-branch-state", local ? ["Created", "mint"] : data.branchError ? ["Not created", "red"] : ended ? ["Not created", ""] : ["Waiting", ""]);
    const changed = Boolean(local && data.sha256 && local.sha256 !== data.sha256);
    show("objective-branch-text", local ? changed ? "This branch does not match the current export, so it cannot be published here."
      : publication ? "" : allowed("publish") ? "This branch is only on the worker. Publishing it is a separate step that you confirm."
        : "This branch is only on the worker. Its owner can publish it from there."
      : data.branchError ? "" : ended ? "No branch was created. The objective did not finish with passing CI." : "Created on the worker only if CI passes. It is never published automatically.");
    show("objective-branch-error", data.branchError);
    $("objective-branch-facts").hidden = !local;
    for (const [id, value] of [["name", local?.branch], ["head", local?.head], ["base", local?.base], ["sha", local?.sha256]]) {
      setText("objective-branch-" + id, value || "");
    }
    const number = publication?.number ? " #" + publication.number : "";
    show("objective-publication", !publication ? "" : publication.state === "published" ? "Pull request" + number + " is published"
      + (publication.branch ? " from " + publication.branch : "") + "." + (publication.url ? "" : " The worker did not return a usable link.")
      : publication.state === "publishing" ? "The worker is publishing a pull request."
        : "The worker could not confirm whether a pull request was published. Check the repository before you do anything else. It will not be sent again from here.");
    $("objective-publication").dataset.tone = publication?.state === "uncertain" ? "peach" : "";
    const link = $("objective-publication-link");
    const url = publication?.state === "published" ? publication.url : "";
    link.hidden = !url;
    if (!url) link.removeAttribute("href");
    else if (link.href !== url) link.href = url;
    setText("objective-publication-link", url ? "Open pull request" + number + " on " + new URL(url).host : "");
    $("objective-pr-open").hidden = !publishable(detail);
    $("objective-pr-open").disabled = !now.live || now.session.writing || Boolean(now.project.uncertain) || Boolean(detail.unsure) || detail.reading;
    setText("objective-pr-open", detail.reading ? "Loading the draft…" : "Prepare pull request");
  }

  function renderProgress(context, detail) {
    const {data} = detail;
    const [sentence, fox] = explain(data);
    setText("objective-summary-text", sentence);
    $("objective-fox").className = "fox fox-" + fox;
    fill("objective-steps", stages(data), () => stages(data).map(([name, state]) => {
      const item = node("li", name);
      item.dataset.state = state;
      if (state === "current") item.setAttribute("aria-current", "step");
      const said = {done: "done", failed: "failed", cancelled: "cancelled"}[state];
      if (said) item.append(node("span", ", " + said, "sr-only"));
      return item;
    }));
    show("objective-failure", data.error);

    // The session list can know more than the objective, such as an agent waiting for an answer.
    const tasks = now.project.status?.tasks || [];
    const members = data.members.map(item => ({id: item.id, title: String(item.title || "Untitled session"), role: String(item.role || ""),
      label: host.describe({state: item.state, outcome: item.outcome, agent_state: tasks.find(row => row.id === item.id)?.agent_state})}));
    fill("objective-team", members, () => members.map(memberRow));
    $("objective-team-none").hidden = members.length > 0;

    const [label, tone] = described(CI, data.ci.state);
    setText("objective-ci-state", label);
    $("objective-ci-state").dataset.tone = tone;
    setText("objective-ci-text", data.ci.state === "disabled" ? "No workflow was chosen, so nothing tests this export automatically."
      : [data.workflow, data.ci.run ? "run " + short(data.ci.run) : "", rerun(data) ? "after the repair" : ""].filter(Boolean).join(" · "));
    jobRows("objective-jobs", data.ci);
    renderRepair(data);
    renderBranch(context, detail);

    spell("objective-goal", data.goal);
    fill("objective-assignments", data.assignments, () => data.assignments.map(text => spelled("li", text)));
    setText("objective-fact-order", orderName(data.strategy));
    setText("objective-fact-limits", [Number.isFinite(data.turns) && plural(data.turns, "turn"),
      Number.isFinite(data.minutes) && plural(data.minutes, "minute")].filter(Boolean).join(", "));
    const options = [data.queue && "queued launch", data.repair && "one CI repair", data.branch && "local branch"].filter(Boolean).join(", ");
    setText("objective-fact-options", words(options));
    $("objective-fact-automation").hidden = !options;
    setText("objective-fact-provider", PROVIDERS[data.provider] || "Not reported");
    setText("objective-fact-model", data.model || "Not reported");
    setText("objective-fact-commit", data.commit);
    setText("objective-fact-sha", data.sha256);
    $("objective-fact-export").hidden = !data.sha256;
  }

  function renderExport(detail) {
    const draft = detail.export;
    show("objective-export-state", detail.reading ? "Loading the exact export…" : detail.exportError);
    $("objective-export-retry").hidden = !detail.exportError || detail.reading;
    $("objective-export-body").hidden = !draft;
    const key = draft ? detail.id + "\0" + draft.sha256 : null;
    if (drawn !== key) {
      drawn = key;
      if (draft) {
        const count = draft.patch.trim() ? draw({patch: draft.patch, target: $("objective-diff"), list: $("objective-files"), prefix: "objective-diff-"}) : 0;
        if (!count) for (const id of ["objective-diff", "objective-files"]) $(id).replaceChildren();
        setText("objective-files-title", count ? plural(count, "changed file") : "This objective made no changes");
      } else {
        for (const id of ["objective-diff", "objective-files"]) $(id).replaceChildren();
      }
    }
    if (!draft) return;
    spell("objective-draft-title", draft.title);
    spell("objective-draft-body", draft.body);
    setText("objective-draft-help", detail.data.publication?.state === "published" ? "This is the original draft. The published pull request may differ."
      : publishable(detail) ? "This draft stays in this browser. To edit and publish it, go back to progress and prepare the pull request."
        : "This draft stays in this browser. Publish from the worker when you are ready.");
    setText("objective-export-commit", draft.commit);
    setText("objective-export-sha", draft.sha256);
    const {ci} = detail.data;
    show("objective-export-warning", ci.state === "success" ? "" : ci.state === "disabled" ? "CI was off for this objective. Nothing has tested this patch automatically."
      : ci.state === "failed" ? "CI failed on this patch." : "CI has not passed on this patch.");
  }

  function render() {
    const context = board;
    if (!context || shown !== "objectives" || !current(context)) return;
    const {items, open: detail} = context;
    const loaded = Boolean(items);
    const none = loaded && !items.length && !detail;
    // The backlog and spend stay useful before the first objective.
    const alone = none && !context.backlog && !context.budget;
    const data = detail?.data;
    const usable = now.live && !now.session.writing;
    $("objectives-view").dataset.pane = alone || !loaded ? "none" : context.browsing || !detail ? "list" : "detail";
    $("objectives-view").setAttribute("aria-busy", String(context.busy && !loaded));
    show("objectives-note", context.note);
    $("objectives-note").dataset.tone = context.tone;
    show("objectives-error", context.error);
    $("objectives-refresh").disabled = context.busy;
    $("objectives-new").disabled = $("objectives-first").disabled = !usable || !now.commit || Boolean(now.project.uncertain);
    setText("objectives-count", loaded ? plural(context.total, "objective") : "");

    const rows = items || [];
    fill("objectives-list", rows.map(item => [item, host.age(item.created)]), () => rows.map(listRow));
    for (const button of $("objectives-list").querySelectorAll("button")) {
      if (button.dataset.session === detail?.id) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
    }
    $("objectives-more").hidden = !loaded || context.total <= context.pages * PAGE;
    $("objectives-more").disabled = context.busy;
    renderBacklog(context);
    renderBudget(context);

    $("objectives-empty").hidden = Boolean(detail);
    $("objectives-first").hidden = !none;
    setText("objectives-empty-title", none ? "No objectives yet" : context.error ? "Waiting for the worker" : loaded ? "Choose an objective" : "Loading objectives…");
    setText("objectives-empty-text", none ? "Describe a goal and approve one plan. A small team works on it in separate VMs, then hands you a patch to review." : "");
    $("objectives-fox").className = "fox fox-" + (none ? "curious" : "asleep");

    $("objective-detail").hidden = !detail;
    if (!detail) return;
    const row = data || rows.find(item => item.session === detail.id);
    const [label, tone] = row ? described(STATES, row.state) : ["", ""];
    const exported = detail.exported;
    const title = row?.title || (detail.error ? "Objective unavailable" : "Loading…");
    spell("objective-title", title);
    $("objective-title").title = title;
    setText("objective-meta", row ? [exported ? "Export from commit " + short(row.commit) : "Commit " + short(row.commit),
      host.age(row.created) === "now" ? "started now" : "started " + host.age(row.created) + " ago"].join(" · ") : "");
    show("objective-state", label);
    $("objective-state").dataset.tone = tone;
    show("objective-error", detail.error);
    $("objective-cancel").hidden = exported || !data || !ACTIVE.has(data.state);
    $("objective-cancel").disabled = !usable || detail.busy || Boolean(detail.unsure);
    setText("objective-cancel", detail.busy ? "Cancelling…" : "Cancel objective");
    $("objective-export-open").hidden = exported || !data?.sha256;
    $("objective-recover-open").hidden = exported || !recoverable(data);
    $("objective-recover-open").disabled = !usable || Boolean(now.project.uncertain) || Boolean(detail.unsure);
    $("objective-recover-open").classList.toggle("primary", !data?.sha256);
    $("objective-export-close").hidden = !exported;
    $("objective-copy").hidden = !exported || !detail.export;
    $("objective-changes").hidden = !exported || !detail.export || !allowed("review") || !allowed("apply");
    $("objective-scroller").hidden = exported || !data;
    $("objective-export-scroller").hidden = !exported;
    if (data) renderProgress(context, detail);
    renderExport(detail);
  }

  $("objectives-refresh").addEventListener("click", () => {
    if (!board) return;
    board.note = "";
    refresh(board);
  });
  $("backlog-toggle").addEventListener("click", () => void updateBacklog(board?.backlog?.data?.paused ? "resume" : "pause"));
  $("backlog-more").addEventListener("click", () => {
    if (!board?.backlog) return;
    board.backlog.all = !board.backlog.all;
    render();
  });
  $("objectives-more").addEventListener("click", async () => {
    const context = board;
    if (!context || context.busy) return;
    const at = context.items.length;
    context.pages += 1;
    await context.poller?.kick();
    if (board === context && shown === "objectives" && [document.body, $("objectives-more")].includes(document.activeElement)) {
      $("objectives-list").children[at]?.firstChild.focus();
    }
  });
  $("objectives-list").addEventListener("keydown", event => {
    if (!["ArrowDown", "ArrowUp"].includes(event.key)) return;
    const rows = [...$("objectives-list").querySelectorAll("button")];
    event.preventDefault();
    rows[rows.indexOf(event.target.closest("button")) + (event.key === "ArrowDown" ? 1 : -1)]?.focus();
  });
  $("objective-back").addEventListener("click", () => {
    if (!board) return;
    board.browsing = true;
    board.note = "";
    render();
    ([...$("objectives-list").querySelectorAll("button")].find(button => button.dataset.session === board.open?.id) || $("objectives-refresh")).focus();
  });
  $("objective-cancel").addEventListener("click", cancel);
  $("objective-export-open").addEventListener("click", openExport);
  $("objective-export-retry").addEventListener("click", openExport);
  $("objective-export-close").addEventListener("click", closeExport);
  $("objective-copy").addEventListener("click", copyDraft);
  $("objective-repair-open").addEventListener("click", () => {
    if (board?.open?.data?.repairId) void host.open(board.project.id, board.open.data.repairId);
  });
  $("objective-changes").addEventListener("click", () => {
    if (board?.open) void host.changes(board.project.id, board.open.data?.export_id || board.open.id);
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && board) refresh(board);
  });

  // ---- New objective -----------------------------------------------------

  const dialog = $("objective");
  const form = $("objective-form");
  const fields = form.elements;
  // Drafts survive closing the form and switching projects. They leave with the connection.
  const drafts = new Map();
  let launch = null;

  const boxes = () => [...$("objective-tasks").querySelectorAll("textarea")];
  const written = draft => Boolean(draft.title.trim() || draft.goal.trim() || draft.tasks.some(text => text.trim()));
  const blank = () => ({title: "", goal: "", split: "auto", tasks: ["", ""], strategy: "sequence", turns: "24", minutes: "30", workflow: "",
    queue: false, repair: false, branch: false});

  function drawTasks(tasks) {
    $("objective-tasks").replaceChildren(...tasks.map((text, index) => {
      const item = node("li");
      const label = node("label", "Assignment " + (index + 1));
      const box = node("textarea");
      label.htmlFor = box.id = "objective-task-" + (index + 1);
      box.name = "assignment";
      box.rows = 2;
      box.value = text;
      item.append(label, box);
      if (tasks.length > 2) {
        const remove = node("button", "Remove", "quiet");
        remove.type = "button";
        remove.setAttribute("aria-label", "Remove assignment " + (index + 1));
        remove.addEventListener("click", () => {
          drawTasks(boxes().map(entry => entry.value).filter((_, at) => at !== index));
          keep();
          boxes()[Math.min(index, boxes().length - 1)].focus();
        });
        item.append(remove);
      }
      return item;
    }));
  }

  const formValues = () => ({title: fields.title.value, goal: fields.goal.value, split: fields.split.value,
    tasks: boxes().map(box => box.value), strategy: fields.strategy.value, turns: fields.turns.value, minutes: fields.minutes.value,
    workflow: fields.workflow.value, ...Object.fromEntries(OPTIONS.map(name => [name, fields[name].checked]))});

  // An option that is off is left out, so the request keeps its original shape.
  const request = draft => ({title: draft.title.trim(), goal: draft.goal.trim(),
    assignments: draft.split === "custom" ? draft.tasks.map(text => text.trim()) : [], strategy: draft.strategy,
    turns: Number(draft.turns), minutes: Number(draft.minutes), workflow: draft.workflow.trim(),
    ...Object.fromEntries(OPTIONS.filter(name => draft[name]).map(name => [name, true]))});

  // Says why the plan cannot be reviewed yet, or "" when it can.
  function problem(values) {
    const team = (values.assignments.length || 2) + 1;
    if (!values.title) return "Add a title.";
    if (!values.goal) return "Describe the goal.";
    if (bytes(values.goal) > GOAL_LIMIT) return "Shorten the goal to 4 KiB or less.";
    if (values.assignments.some(text => !text)) return "Fill in or remove the empty assignment.";
    const long = values.assignments.findIndex(text => bytes(text) > ASSIGNMENT_LIMIT);
    if (long >= 0) return "Shorten assignment " + (long + 1) + " to 1.5 KiB or less.";
    if (new Set(values.assignments.map(text => text.toLowerCase())).size !== values.assignments.length) return "Give each assignment different work.";
    if (!Number.isInteger(values.turns) || values.turns < team || values.turns > 40) {
      return "Choose " + team + " to 40 turns, so each of the " + team + " agents gets at least one.";
    }
    if (!Number.isInteger(values.minutes) || values.minutes < 1 || values.minutes > 60) return "Choose 1 to 60 minutes.";
    if (values.workflow && !WORKFLOW.test(values.workflow)) return "Enter only the workflow’s filename, such as verify.yml.";
    return "";
  }

  function openForm() {
    if (!now?.live || !allowed("objectives") || now.session.task || !current(board) || document.querySelector("dialog[open]")) return;
    const draft = drafts.get(now.project.id) || blank();
    launch = {session: now.session, project: now.project, plan: null, busy: "", error: ""};
    for (const name of ["title", "goal", "split", "strategy", "turns", "minutes", "workflow"]) fields[name].value = draft[name];
    for (const name of OPTIONS) fields[name].checked = Boolean(draft[name]);
    drawTasks(draft.tasks);
    setText("objective-project", "In " + now.project.name);
    dialog.showModal();
    renderForm();
    fields.title.focus();
  }

  function keep() {
    if (!launch) return;
    // Repairs and branches depend on CI, so clearing the workflow clears them too.
    if (!fields.workflow.value.trim()) fields.repair.checked = fields.branch.checked = false;
    const draft = formValues();
    if (written(draft)) drafts.set(launch.project.id, draft);
    else drafts.delete(launch.project.id);
    launch.error = "";
    renderForm();
  }

  const moved = () => Boolean(launch?.plan && now.commit !== launch.plan.commit && now.commit !== launch.plan.seen);

  function readPlan(result, values) {
    const text = ["title", "goal", "strategy", "commit", "token"].every(key => typeof result[key] === "string" && result[key]);
    if (!text || !Array.isArray(result.assignments) || result.assignments.length < 2 || result.assignments.some(item => typeof item !== "string")
        || !Number.isInteger(result.turns) || !Number.isInteger(result.minutes)) throw new Error("The worker returned an invalid plan.");
    // Approve only the options the worker will actually run.
    if (OPTIONS.some(name => (result[name] === true) !== (values[name] === true))) {
      throw new Error("The worker did not confirm the automation you chose. Nothing was launched.");
    }
    return {values, seen: now.commit, token: result.token, title: result.title, goal: result.goal, assignments: result.assignments,
      strategy: result.strategy, turns: result.turns, minutes: result.minutes, commit: result.commit,
      provider: Object.hasOwn(PROVIDERS, result.provider) ? result.provider : launch.session.provider, model: String(result.model || ""),
      workflow: String(result.workflow || ""), jobs: Array.isArray(result.jobs) ? result.jobs.map(String) : []};
  }

  async function plan() {
    const context = launch;
    if (!context || context.busy) return;
    const values = request(formValues());
    if (problem(values)) return;
    Object.assign(context, {plan: null, error: "", busy: "plan"});
    renderForm();
    try {
      const result = await send(context.session, {op: "studio_plan_objective", project: context.project.id, ...values}, {timeout: 30000});
      if (launch !== context) return;
      context.plan = readPlan(result, values);
    } catch (error) {
      if (launch !== context) return;
      context.error = reason(error, "The worker refused this plan. Check the limits, and that the CI workflow is committed and uses no secrets. Windows jobs also need a Windows image on the worker that has not expired.");
    }
    context.busy = "";
    renderForm();
    if (context.plan) {
      dialog.scrollTop = 0;
      $("objective-form-title").focus({preventScroll: true});
    }
  }

  async function start() {
    const context = launch;
    const reviewed = context?.plan;
    if (!reviewed || context.busy || moved() || !now.live || now.project.uncertain) return;
    Object.assign(context, {busy: "launch", error: ""});
    renderForm();
    try {
      const result = await write({op: "studio_start_objective", project: context.project.id, ...reviewed.values, reviewed: reviewed.token},
        context.project, 60000);
      if (typeof result.session !== "string" || !result.session) {
        throw Object.assign(new Error("The worker did not return the objective."), {uncertain: true});
      }
      drafts.delete(context.project.id);
      if (launch === context) dialog.close();
      if (!current(context) || board?.project !== context.project) return;
      choose(result.session, shown === "objectives");
      refresh(board);
      host.moved();
    } catch (error) {
      if (launch !== context) return;
      context.plan = null;
      context.busy = "";
      if (!error.uncertain) {
        context.error = "The team did not start. " + reason(error, "The review may have expired, the project may have moved, or too few guests are free. Review the plan again.");
        return renderForm();
      }
      // Whether it started is only visible in the list, so go there and keep the draft.
      dialog.close();
      if (board?.project !== context.project) return;
      Object.assign(board, {browsing: true, tone: "red",
        note: "The launch could not be confirmed. Look for “" + reviewed.title + "” in the list before trying again. Your draft is kept."});
      refresh(board);
      render();
      if (shown === "objectives") $("objectives-refresh").focus();
    }
  }

  function renderForm() {
    if (!launch || !dialog.open || !current(launch)) return;
    const {plan: ready, busy, error} = launch;
    const draft = formValues();
    const why = problem(request(draft));
    const stale = moved();
    const custom = draft.split === "custom";
    dialog.dataset.step = ready ? "review" : "edit";
    setText("objective-form-title", ready ? "Review this plan" : "New objective");
    $("objective-edit").hidden = Boolean(ready);
    $("objective-edit").disabled = Boolean(busy);
    $("objective-custom").hidden = !custom;
    $("objective-add").hidden = draft.tasks.length >= 4;
    const size = bytes(draft.goal.trim());
    setText("objective-goal-count", size.toLocaleString() + " / 4,096 bytes");
    $("objective-goal-count").hidden = size < GOAL_LIMIT * 0.8;
    $("objective-goal-count").dataset.over = String(size > GOAL_LIMIT);
    show("objective-problem", !ready && written(draft) ? why : "");
    const tested = Boolean(draft.workflow.trim());
    const need = tested ? "" : " Needs a CI workflow.";
    fields.repair.disabled = fields.branch.disabled = !tested;
    $("objective-branch-option").hidden = !allowed("branch");
    const provider = ready ? ready.provider : now.session.provider;
    const model = now.session.model || "the worker’s model";
    const hosted = ["openai", "anthropic"].includes(provider);
    show("objective-model", ready ? "" : "Every agent uses " + model + (hosted ? " through " + PROVIDERS[provider] + "." : provider ? ", running locally on the worker."
      : ". The worker did not report its provider."));
    setText("objective-repair-help", "Gives one agent up to " + REPAIR + ", then runs CI again."
      + (hosted ? " The extra turns are billed to the worker owner’s " + PROVIDERS[provider] + " account." : "") + need);
    setText("objective-branch-help", "Commits the tested patch on the worker. Your checkout stays the same and nothing is published." + need);
    show("objective-hosted", hosted ? "Every turn by every agent" + (ready?.values.repair ? ", including the automatic repair," : "")
      + " is billed to the worker owner’s " + PROVIDERS[provider]
      + " account. The goal, and any project files and command output the agents read, are sent to " + PROVIDERS[provider] + "." : "");
    show("objective-form-error", error || (stale ? "The project moved to " + now.commit.slice(0, 12) + ". Review the plan again." : ""));
    $("objective-review").hidden = Boolean(ready) && !stale;
    $("objective-review").disabled = Boolean(why) || Boolean(busy) || !now.live;
    setText("objective-review", busy === "plan" ? "Preparing…" : ready ? "Review again" : "Review plan");
    $("objective-launch").hidden = !ready || stale;
    $("objective-launch").disabled = Boolean(busy) || !now.live || now.session.writing || Boolean(now.project.uncertain);
    setText("objective-launch", busy === "launch" ? ready?.values.queue ? "Queueing…" : "Launching…"
      : ready?.values.queue ? "Approve and queue" : "Approve and launch");
    setText("objective-form-back", ready ? "Edit" : "Go back");
    $("objective-form-back").disabled = busy === "launch";
    $("objective-check").hidden = !ready;
    if (!ready) return;
    const team = ready.assignments.length + 1;
    const {active, limit} = now.project.status?.resources || {};
    const {queue, repair, branch} = ready.values;
    setText("objective-consent", "Approving " + (queue ? "queues" : "starts") + " this team. It works without asking again until it finishes or reaches a limit. "
      + (branch ? "It can create one local branch, but it cannot change your checkout or publish anything." : "It cannot change your checkout or publish anything."));
    for (const [name, text] of [["queue", queue && "Waits up to 24 hours, including across a worker restart. It starts only while the owner’s queue service is running. Work interrupted after it starts is not replayed."
      + (board?.backlog?.data?.paused ? " The backlog is paused now, so nothing starts until someone resumes it." : "")],
      ["repair", repair && "If CI fails, one agent gets " + REPAIR + " beyond the limits above, then CI runs once more."
        + (hosted ? " The extra turns are billed to the worker owner’s " + PROVIDERS[provider] + " account." : "")],
      ["branch", branch && "If CI passes, the worker commits the patch to a new local branch. Publishing stays a separate step."]]) {
      setText("objective-plan-" + name, text || "");
      $("objective-plan-" + name + "-row").hidden = !text;
    }
    spell("objective-plan-title", ready.title);
    setText("objective-plan-commit", ready.commit);
    setText("objective-plan-provider", PROVIDERS[ready.provider] || "Not reported");
    setText("objective-plan-model", ready.model || "Not reported");
    setText("objective-plan-vms", team + " agent VMs: " + ready.assignments.length + " assignments and 1 lead"
      + (Number.isFinite(active) && Number.isFinite(limit) ? ". " + active + " of " + limit + " guests are running now." : ""));
    setText("objective-plan-order", ready.strategy === "parallel" ? "In parallel. The lead combines the patches."
      : ready.strategy === "sequence" ? "In sequence. Each agent continues from the last patch." : orderName(ready.strategy));
    setText("objective-plan-limits", plural(ready.turns, "model turn") + " and " + plural(ready.minutes, "minute") + " shared by the team");
    setText("objective-plan-ci", ready.workflow ? "Runs " + ready.workflow + " on the finished patch without asking again"
      + (ready.jobs.length ? ". " + plural(ready.jobs.length, "job") + ": " + ready.jobs.join(", ") : "") : "Off. Nothing tests the finished patch automatically.");
    spell("objective-plan-goal", ready.goal);
    setText("objective-plan-split", ready.values.assignments.length ? "Assignments" : "Assignments, split automatically");
    fill("objective-plan-assignments", ready.assignments, () => ready.assignments.map(text => spelled("li", text)));
  }

  for (const id of ["objectives-new", "objectives-first"]) $(id).addEventListener("click", openForm);
  form.addEventListener("input", keep);
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (!$("objective-review").disabled) void plan();
  });
  form.addEventListener("keydown", event => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && event.target.matches("textarea") && !event.isComposing && !event.repeat) {
      event.preventDefault();
      if (!$("objective-review").disabled) void plan();
    }
  });
  $("objective-add").addEventListener("click", () => {
    if (boxes().length >= 4) return;
    drawTasks([...boxes().map(box => box.value), ""]);
    keep();
    boxes().at(-1).focus();
  });
  $("objective-launch").addEventListener("click", start);
  $("objective-form-back").addEventListener("click", () => {
    if (!launch?.plan) return dialog.close();
    Object.assign(launch, {plan: null, error: ""});
    renderForm();
    fields.goal.focus();
  });
  dialog.addEventListener("cancel", event => { if (launch?.busy === "launch") event.preventDefault(); });
  dialog.addEventListener("close", () => {
    launch = null;
    form.reset();
    $("objective-tasks").replaceChildren();
    for (const id of ["title", "goal", "assignments"]) wipe("objective-plan-" + id);
    for (const id of ["commit", "provider", "model", "vms", "order", "limits", "ci", "queue", "repair", "branch"]) setText("objective-plan-" + id, "");
  });

  // ---- Pull request ------------------------------------------------------

  const prDialog = $("objective-pr");
  const prForm = $("objective-pr-form");
  const prFields = prForm.elements;
  // Edited drafts survive closing the dialog, like objective drafts.
  const prDrafts = new Map();
  // Objectives whose last publish attempt had no clear answer.
  const unconfirmed = new Set();
  let pr = null;

  const prKey = (context, detail) => JSON.stringify([context.project.id, detail.id]);

  function publishable(detail) {
    const data = detail?.data;
    return Boolean(allowed("publish") && data && !ACTIVE.has(data.state) && data.sha256 && data.local && !data.publication
      && data.local.sha256 === data.sha256);
  }

  const prRequest = () => ({title: prFields.title.value.trim(), body: prFields.body.value});

  function prProblem({title, body}) {
    if (!title) return "Add a title.";
    if (title.length > PR_TITLE_LIMIT) return "Shorten the title to 255 characters or fewer.";
    if (bytes(body) > PR_BODY_LIMIT) return "Shorten the description to 32 KiB or less.";
    return "";
  }

  // Why this pull request can no longer be sent, or "".
  function prBlocked() {
    const {context, detail, plan: reviewed} = pr;
    if (!showing(context, detail) || !publishable(detail)) return "This objective can no longer be published from here. Close this and check its branch.";
    return reviewed && reviewed.head !== detail.data.local.head ? "The branch changed. Review the pull request again." : "";
  }

  async function openPr() {
    const context = board;
    const detail = context?.open;
    const usable = () => showing(context, detail) && current(context) && publishable(detail) && !detail.unsure && now.live
      && shown === "objectives" && !document.querySelector("dialog[open]");
    if (!usable() || detail.reading) return;
    context.note = "";
    if (!detail.export) {
      await loadExport(context, detail);
      if (!showing(context, detail)) return;
      if (!detail.export) Object.assign(context, {note: detail.exportError, tone: "red"});
      render();
    }
    if (!detail.export || !usable()) return;
    const draft = prDrafts.get(prKey(context, detail)) || detail.export;
    pr = {context, detail, plan: null, busy: "", error: ""};
    prFields.title.value = draft.title;
    prFields.body.value = draft.body;
    setText("objective-pr-project", "In " + context.project.name);
    prDialog.showModal();
    renderPr();
    prFields.title.focus();
  }

  function keepPr() {
    if (!pr) return;
    const key = prKey(pr.context, pr.detail);
    const draft = {title: prFields.title.value, body: prFields.body.value};
    // Compare with what the fields would hold, because they normalize line endings.
    const same = draft.title === pr.detail.export?.title && draft.body === pr.detail.export?.body.replace(/\r\n?/g, "\n");
    if (same) prDrafts.delete(key);
    else prDrafts.set(key, draft);
    pr.error = "";
    renderPr();
  }

  function readPr(result, detail) {
    if (["provider", "repository", "base", "branch", "head", "title", "review", "token"].some(key => typeof result[key] !== "string" || !result[key])
        || typeof result.body !== "string") throw new Error("The worker returned an incomplete review. Nothing was published.");
    if (result.head !== detail.data.local?.head) throw new Error("The branch changed while it was being reviewed. Review it again.");
    return Object.fromEntries(["provider", "repository", "base", "branch", "head", "title", "body", "review", "token"].map(key => [key, result[key]]));
  }

  async function reviewPr() {
    const context = pr;
    if (!context || context.busy || context.plan || prBlocked() || context.detail.unsure || !now.live) return;
    const values = prRequest();
    if (prProblem(values)) return;
    Object.assign(context, {error: "", busy: "review"});
    renderPr();
    try {
      const result = await send(context.context.session, {op: "studio_plan_publish", project: context.context.project.id,
        session: context.detail.id, ...values}, {timeout: 45000});
      if (pr !== context) return;
      context.plan = readPr(result, context.detail);
    } catch (error) {
      if (pr !== context) return;
      context.error = reason(error, "The worker refused this review. Its owner must set up publishing first, and the branch must still match the export.");
    }
    context.busy = "";
    renderPr();
    if (context.plan) {
      prDialog.scrollTop = 0;
      $("objective-pr-heading").focus({preventScroll: true});
    }
  }

  async function publish() {
    const context = pr;
    const reviewed = context?.plan;
    if (!reviewed || context.busy || prBlocked() || context.detail.unsure || !now.live || now.session.writing || now.project.uncertain) return;
    const {context: owner, detail} = context;
    const key = prKey(owner, detail);
    Object.assign(context, {busy: "publish", error: ""});
    renderPr();
    let published = null;
    let failure = null;
    try {
      // Send exactly the text that was reviewed. A review is good for one attempt.
      const result = await write({op: "studio_publish", project: owner.project.id, session: detail.id, title: reviewed.title, body: reviewed.body,
        reviewed: reviewed.token}, owner.project, 120000);
      if (result.state !== "published") throw Object.assign(new Error("The worker did not confirm it."), {uncertain: true});
      published = readPublication(result);
    } catch (error) {
      failure = error;
    }
    // Signing out clears everything held here. Do not bring any of it back.
    if (now?.session !== owner.session) return;
    if (published) {
      prDrafts.delete(key);
      unconfirmed.delete(key);
      if (detail.data) detail.data.publication = published;
    } else {
      if (failure.uncertain) unconfirmed.add(key);
      // Wait for a read that starts after this answer before allowing another review.
      detail.unsure = {};
    }
    const open = pr === context;
    if (open) Object.assign(context, {plan: null, busy: ""});
    if (showing(owner, detail)) {
      if (published) Object.assign(owner, {note: "Published pull request" + (published.number ? " #" + published.number : "") + ".", tone: "mint"});
      else if (failure.uncertain) {
        Object.assign(owner, {tone: "red", note: "Publishing could not be confirmed, and nothing will be sent again automatically. Check the repository and the state below. Your draft is kept."});
      }
      detail.poller?.kick();
    }
    if (open && (published || failure.uncertain)) prDialog.close();
    else if (open) {
      context.error = "The pull request was not confirmed as published. " + reason(failure, "The worker refused it. The review may have expired, or the branch or repository may have changed. Review it again.");
    }
    render();
    renderPr();
    if (open && !prDialog.open && showing(owner, detail) && shown === "objectives") {
      (published?.url ? $("objective-publication-link") : $("objective-title")).focus();
    } else if (open && prDialog.open) $("objective-pr-heading").focus({preventScroll: true});
  }

  function renderPr() {
    if (!pr || !prDialog.open || !now) return;
    const {plan: ready, busy, error, detail, context} = pr;
    const values = prRequest();
    const why = prProblem(values);
    const blocked = busy === "publish" ? "" : prBlocked();
    const checking = Boolean(detail.unsure);
    prDialog.dataset.step = ready ? "review" : "edit";
    setText("objective-pr-heading", ready ? "Review this pull request" : "Prepare pull request");
    setText("objective-pr-warning", ready ? "Publishing sends this branch’s commit, title and description to " + ready.repository
      + ". Anyone who can read that repository can see them, and closing the pull request does not remove them."
      : "Publishing sends code and text outside this worker, to the repository its owner configured. Nothing is sent until you review the destination and confirm.");
    $("objective-pr-earlier").hidden = !unconfirmed.has(prKey(context, detail));
    $("objective-pr-edit").hidden = Boolean(ready);
    $("objective-pr-edit").disabled = Boolean(busy);
    $("objective-pr-check").hidden = !ready;
    show("objective-pr-problem", ready ? "" : why || (checking && !blocked ? "Checking the latest state on the worker…" : ""));
    show("objective-pr-error", [error, blocked].filter(Boolean).join(" "));
    $("objective-pr-review").hidden = Boolean(ready);
    $("objective-pr-review").disabled = Boolean(why || busy || blocked || checking) || !now.live;
    setText("objective-pr-review", busy === "review" ? "Preparing…" : "Review pull request");
    $("objective-pr-publish").hidden = !ready;
    $("objective-pr-publish").disabled = Boolean(busy || blocked || checking) || !now.live || now.session.writing || Boolean(now.project.uncertain);
    setText("objective-pr-publish", busy === "publish" ? "Publishing…" : "Publish pull request");
    setText("objective-pr-back", ready ? "Edit" : "Go back");
    $("objective-pr-back").disabled = busy === "publish";
    if (!ready) return;
    setText("objective-pr-provider", Object.hasOwn(FORGES, ready.provider) ? FORGES[ready.provider] : ready.provider);
    for (const [id, text] of [["repository", ready.repository], ["base", ready.base], ["branch", ready.branch], ["head", ready.head],
      ["plan-title", ready.title], ["plan-body", ready.body || "No description"], ["plan-review", ready.review]]) spell("objective-pr-" + id, text);
  }

  $("objective-pr-open").addEventListener("click", openPr);
  prForm.addEventListener("input", keepPr);
  prForm.addEventListener("submit", event => {
    event.preventDefault();
    void reviewPr();
  });
  $("objective-pr-publish").addEventListener("click", publish);
  $("objective-pr-back").addEventListener("click", () => {
    if (!pr?.plan) return prDialog.close();
    if (pr.busy) return;
    Object.assign(pr, {plan: null, error: ""});
    renderPr();
    prFields.title.focus();
  });
  prDialog.addEventListener("cancel", event => { if (pr?.busy === "publish") event.preventDefault(); });
  prDialog.addEventListener("close", () => {
    pr = null;
    prForm.reset();
    for (const id of ["repository", "base", "branch", "head", "plan-title", "plan-body", "plan-review"]) wipe("objective-pr-" + id);
    for (const id of ["project", "provider", "warning"]) setText("objective-pr-" + id, "");
    show("objective-pr-error", "");
  });

  // ---- Recovery ----------------------------------------------------------

  const recoverDialog = $("objective-recover");
  // Objectives whose last recovery attempt had no clear answer.
  const unresumed = new Set();
  let recovery = null;

  const recoverable = data => Boolean(data?.recoverable && data.state === "failed" && allowed("recover"));
  const recoverBlocked = () => !showing(recovery.context, recovery.detail) || !recoverable(recovery.detail.data);

  function openRecover() {
    const context = board;
    const detail = context?.open;
    if (!detail || !recoverable(detail.data) || detail.unsure || !now.live || document.querySelector("dialog[open]")) return;
    context.note = "";
    recovery = {context, detail, plan: null, busy: "", error: ""};
    spell("objective-recover-name", detail.data.title);
    recoverDialog.showModal();
    $("objective-recover-title").focus({preventScroll: true});
    render();
    void planRecover();
  }

  async function planRecover() {
    const attempt = recovery;
    if (!attempt || attempt.busy || attempt.plan || recoverBlocked() || attempt.detail.unsure || !now.live) return;
    Object.assign(attempt, {busy: "plan", error: ""});
    renderRecover();
    try {
      const result = await send(attempt.context.session, {op: "studio_plan_resume_objective", project: attempt.context.project.id,
        session: attempt.detail.id}, {timeout: 45000});
      if (recovery !== attempt) return;
      if (["review", "token"].some(key => typeof result[key] !== "string" || !result[key])) throw new Error("The worker returned an incomplete review.");
      attempt.plan = {review: result.review, token: result.token};
    } catch (error) {
      if (recovery !== attempt) return;
      attempt.error = "Nothing was resumed. " + reason(error, "The worker refused this review. The original team, export or CI run may have changed.");
    }
    attempt.busy = "";
    renderRecover();
    $("objective-recover-title").focus({preventScroll: true});
  }

  async function recover() {
    const attempt = recovery;
    const reviewed = attempt?.plan;
    if (!reviewed || attempt.busy || recoverBlocked() || attempt.detail.unsure || !now.live || now.session.writing || now.project.uncertain) return;
    const {context, detail} = attempt;
    const key = prKey(context, detail);
    Object.assign(attempt, {busy: "resume", error: ""});
    renderRecover();
    let session = "";
    let failure = null;
    try {
      // A review is good for one attempt.
      const result = await write({op: "studio_resume_objective", project: context.project.id, session: detail.id, reviewed: reviewed.token},
        context.project, 60000);
      if (typeof result.session !== "string" || !result.session) throw Object.assign(new Error("The worker did not confirm it."), {uncertain: true});
      session = result.session;
    } catch (error) {
      failure = error;
    }
    // Signing out clears everything held here. Do not bring any of it back.
    if (now?.session !== context.session) return;
    if (session) unresumed.delete(key);
    else if (failure.uncertain) unresumed.add(key);
    // Wait for a read that starts after this answer before offering recovery again.
    detail.unsure = {};
    const open = recovery === attempt;
    if (open) Object.assign(attempt, {plan: null, busy: ""});
    if (open && (session || failure.uncertain)) recoverDialog.close();
    else if (open) {
      attempt.error = "The objective was not resumed. " + reason(failure, "The review may have expired, or the original team, export or CI run may have changed. Review it again.");
    }
    if (showing(context, detail)) {
      if (session && session !== detail.id) choose(session, false);
      if (session) Object.assign(context, {note: "Recovery approved. The latest state is below.", tone: "mint"});
      else if (failure.uncertain) {
        Object.assign(context, {tone: "red", note: "The recovery could not be confirmed, and nothing will be sent again automatically. Check the state below before trying again."});
      }
      refresh(context);
      host.moved();
    }
    render();
    renderRecover();
    if (open && showing(context, context.open) && shown === "objectives") {
      $(recoverDialog.open ? "objective-recover-title" : "objective-title").focus({preventScroll: true});
    }
  }

  function renderRecover() {
    if (!recovery || !recoverDialog.open || !now) return;
    const {plan: ready, busy, error, context, detail} = recovery;
    const blocked = busy !== "resume" && recoverBlocked();
    const checking = Boolean(detail.unsure);
    $("objective-recover-earlier").hidden = !unresumed.has(prKey(context, detail));
    show("objective-recover-state", busy === "plan" ? "Checking the original team, export and CI…"
      : checking && !blocked ? "Checking the latest state on the worker…" : "");
    $("objective-recover-check").hidden = !ready;
    if (ready) spell("objective-recover-review", ready.review);
    show("objective-recover-error", [error, blocked && "This objective can no longer be recovered from here. Close this and check its state."].filter(Boolean).join(" "));
    $("objective-recover-retry").hidden = Boolean(ready || blocked || busy === "plan");
    $("objective-recover-retry").disabled = checking || !now.live;
    $("objective-recover-confirm").hidden = !ready;
    $("objective-recover-confirm").disabled = Boolean(busy || blocked || checking) || !now.live || now.session.writing || Boolean(now.project.uncertain);
    setText("objective-recover-confirm", busy === "resume" ? "Resuming…" : "Approve recovery");
    $("objective-recover-back").disabled = busy === "resume";
  }

  $("objective-recover-open").addEventListener("click", openRecover);
  $("objective-recover-retry").addEventListener("click", planRecover);
  $("objective-recover-confirm").addEventListener("click", recover);
  recoverDialog.addEventListener("cancel", event => { if (recovery?.busy === "resume") event.preventDefault(); });
  recoverDialog.addEventListener("close", () => {
    recovery = null;
    for (const id of ["objective-recover-name", "objective-recover-review"]) wipe(id);
    for (const id of ["objective-recover-state", "objective-recover-error"]) show(id, "");
  });

  // ---- Lifecycle ---------------------------------------------------------

  function wipe(id) {
    stamps.delete(id);
    $(id).replaceChildren();
  }

  function leaveProject() {
    if (dialog.open) dialog.close();
    if (prDialog.open) prDialog.close();
    if (recoverDialog.open) recoverDialog.close();
    pause();
    board = null;
    drawn = null;
    for (const id of ["backlog", "budget"]) $(id).hidden = true;
    for (const id of ["objectives-list", "backlog-active", "backlog-list", "objective-title", "objective-steps", "objective-team", "objective-jobs", "objective-goal",
      "objective-assignments", "objective-draft-title", "objective-draft-body", "objective-repair-jobs"]) wipe(id);
    for (const id of ["objective-diff", "objective-files"]) $(id).replaceChildren();
    for (const id of ["objectives-count", "budget-amount", "objective-meta", "objective-fact-commit", "objective-fact-sha", "objective-fact-model",
      "objective-export-commit", "objective-export-sha", "objective-summary-text", "objective-ci-text", "objective-repair-text", "objective-branch-text", "objective-branch-name", "objective-branch-head",
      "objective-branch-base", "objective-branch-sha", "objective-publication-link"]) setText(id, "");
    $("objective-publication-link").removeAttribute("href");
    for (const id of ["backlog-count", "backlog-text", "backlog-error", "backlog-rest", "budget-alert", "budget-text", "objectives-note", "objectives-error", "objective-error", "objective-failure", "objective-export-state",
      "objective-branch-error", "objective-publication"]) show(id, "");
    $("objective-title").title = "";
    $("objective-detail").hidden = true;
  }

  return {
    // state: {session, project, row, view, live, commit}
    sync(state) {
      now = state;
      shown = state.view;
      if (shown !== "objectives") {
        pause();
      } else if (!current(board)) {
        leaveProject();
        openBoard();
      } else if (!board.poller) {
        const context = board;
        watchBoard(context);
        if (context.open) watchDetail(context, context.open);
      }
      render();
      renderForm();
      renderPr();
      renderRecover();
    },
    drafts: () => [...drafts.values()].filter(written).length + prDrafts.size,
    leaveProject,
    // Forget everything held for a connection that has ended.
    clear() {
      leaveProject();
      drafts.clear();
      prDrafts.clear();
      unconfirmed.clear();
      unresumed.clear();
      now = null;
      shown = "session";
    },
  };
};
