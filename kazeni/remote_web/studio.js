"use strict";

(() => {
  const $ = id => document.getElementById(id);
  const TEXT_LIMIT = 4096;
  const HIDDEN_CHARS = /[^\P{C}\n\r\t]/u;
  const ENDED = new Set(["finished", "failed", "stopped", "closed"]);
  const AGENT = {
    starting: ["Starting", "mint"], waiting: ["Waiting", "mint"], thinking: ["Thinking", "mint"],
    working: ["Working", "mint"], question: ["Needs your answer", "peach"],
    approval: ["Approval needed", "peach"], paused: ["Paused", "peach"],
    suspended: ["Suspended", "peach"], retrying: ["Retrying the model", "peach"],
    finished: ["Finished", ""], failed: ["Failed", "red"], stopped: ["Stopped", ""], closed: ["Closed", ""],
  };
  const NAMES = {message: "Agent", question: "Question", owner: "You", finish: "Finished"};
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  const wide = matchMedia("(min-width: 1161px)");
  const drawer = matchMedia("(max-width: 820px)");
  const encoder = new TextEncoder();

  // Session, project and conversation objects double as identity tokens. A late
  // response is dropped when its object is no longer the current one.
  let access = null;
  let project = null;
  let talk = null;
  let desktopOpen = null;
  let view = "session";
  let listStamp = "";
  let buildStamp = "";
  const drafts = new Map();

  class ApiError extends Error {
    constructor(message, status = 0, uncertain = false) {
      super(message);
      this.status = status;
      this.uncertain = uncertain;
    }
  }

  // ---- Transport ---------------------------------------------------------

  // reports marks a read whose successful result can carry its own error field.
  async function send(session, body, {signal, timeout = 12000, keepalive = false, reports = false} = {}) {
    if (session && session !== access) throw new ApiError("Pairing ended.", 401);
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (signal?.aborted) abort();
    signal?.addEventListener("abort", abort, {once: true});
    const timer = setTimeout(abort, timeout);
    let response;
    let data = null;
    try {
      const headers = {"Content-Type": "application/json"};
      if (session?.token) headers.Authorization = "Bearer " + session.token;
      response = await fetch("/api", {
        method: "POST", headers, body: JSON.stringify(body), signal: controller.signal,
        cache: "no-store", credentials: "same-origin", redirect: "error", keepalive,
      });
      data = await response.json();
    } catch {
      if (!response || response.ok) {
        throw new ApiError("The connection to the worker was interrupted.", 0, true);
      }
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
    }
    if (session && session !== access) throw new ApiError("Pairing ended.", 401);
    if (response.status === 401 && session) {
      disconnect(session.remembered
        ? "This connection has ended. Opening Agent Studio in another tab also ends it here. Check for a saved connection, or enter a new code."
        : "This connection has ended. Enter a new code to reconnect.");
      $("pair-resume").hidden = !session.remembered;
      throw new ApiError("Pairing ended.", 401);
    }
    if (!response.ok || !data || typeof data !== "object" || data.error && !reports) {
      const message = typeof data?.error === "string" ? data.error : "The worker could not complete the request.";
      throw new ApiError(message, response.status, response.ok ? !data?.error : response.status >= 500);
    }
    return data;
  }

  // Runs one read at a time. work(signal) returns the delay before the next read.
  function poller(work) {
    const abort = new AbortController();
    let timer = null;
    let running = null;
    let queued = null;
    function start() {
      clearTimeout(timer);
      if (abort.signal.aborted) return Promise.resolve();
      running = work(abort.signal).catch(error => {
        console.error(error);
        return 5000;
      }).then(delay => {
        running = null;
        if (!abort.signal.aborted && !queued) timer = setTimeout(start, delay);
      });
      return running;
    }
    return {
      // Resolves after a read that began after this call.
      kick() {
        if (!running) return start();
        queued ??= running.then(() => {
          queued = null;
          return start();
        });
        return queued;
      },
      stop() {
        clearTimeout(timer);
        abort.abort();
      },
    };
  }

  const backoff = failures => Math.min(30000, 1500 * 2 ** failures);
  const allowed = scope => Boolean(access?.scopes.includes(scope));
  const online = () => Boolean(access && !access.closing && project?.status && !project.error && !access.projectError);

  // ---- Small helpers -----------------------------------------------------

  function node(tag, text = "", className = "") {
    const item = document.createElement(tag);
    if (text) item.textContent = text;
    if (className) item.className = className;
    return item;
  }

  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    use.setAttribute("href", "#i-" + name);
    svg.append(use);
    return svg;
  }

  function setText(id, text) {
    const item = $(id);
    if (item.textContent !== text) item.textContent = text;
  }

  function show(id, text) {
    setText(id, text);
    $(id).hidden = !text;
  }

  const short = value => typeof value === "string" ? value.slice(0, 8) : "";
  const words = value => typeof value === "string" && value
    ? value[0].toUpperCase() + value.slice(1).replaceAll("_", " ") : "";
  const modeName = row => row.conversation ? "Agent session" : row.mode === "coding" ? "Coding desktop" : row.mode === "report" ? "Git report" : words(row.mode);
  const titleOf = row => row.title || (row.conversation ? "Agent conversation" : modeName(row));

  function span(seconds) {
    if (seconds < 60) return "under 1m";
    if (seconds < 3600) return Math.floor(seconds / 60) + "m";
    if (seconds < 86400) return Math.floor(seconds / 3600) + "h " + Math.floor(seconds % 3600 / 60) + "m";
    return Math.floor(seconds / 86400) + "d";
  }

  function age(at) {
    if (!Number.isFinite(at)) return "";
    const seconds = Math.max(0, Date.now() / 1000 - at);
    return seconds < 60 ? "now" : seconds < 3600 ? Math.floor(seconds / 60) + "m"
      : seconds < 86400 ? Math.floor(seconds / 3600) + "h" : Math.floor(seconds / 86400) + "d";
  }

  function describe(row) {
    if (row.state !== "closed" && row.agent_state && AGENT[row.agent_state]) return AGENT[row.agent_state];
    if (row.state !== "closed") return [words(row.state) || "Unknown", "mint"];
    if (row.outcome === "success") return ["Finished", ""];
    return [words(row.outcome) || "Closed", /fail|error/.test(row.outcome || "") ? "red" : ""];
  }

  const needsOwner = row => row.state !== "closed" && ["question", "approval"].includes(row.agent_state);
  const rows = () => project?.status?.tasks || [];
  const current = () => talk && rows().find(row => row.id === talk.id) || null;
  const hasDesktop = row => Boolean(row && row.mode === "coding" && row.state === "running"
    && row.standalone !== false && allowed("view"));
  const canCancel = row => Boolean(row?.standalone && row.state === "running" && allowed("manage"));
  const canLaunch = () => allowed("manage") && !access.task;
  const canAgent = () => Boolean(bench) && allowed("agent") && !access.task;

  // Plain text plus code fences and inline code. Everything goes through textContent.
  function prose(target, text) {
    const parts = document.createDocumentFragment();
    let lines = [];
    let code = null;
    const flush = () => {
      const chunk = lines.join("\n");
      lines = [];
      if (code !== null) {
        const pre = node("pre");
        pre.tabIndex = 0;
        pre.append(node("code", chunk));
        parts.append(pre);
      } else if (chunk.trim()) {
        const paragraph = node("p");
        for (const piece of chunk.replace(/^\n+|\s+$/g, "").split(/(`[^`\n]+`)/)) {
          if (/^`[^`\n]+`$/.test(piece)) paragraph.append(node("code", piece.slice(1, -1)));
          else if (piece) paragraph.append(piece);
        }
        parts.append(paragraph);
      }
    };
    for (const line of text.split(/\r\n?|\n/)) {
      if (/^\s*```/.test(line)) {
        flush();
        code = code === null ? line : null;
      } else {
        lines.push(line);
      }
    }
    if (lines.length || code === null) flush();
    target.replaceChildren(parts);
  }

  function ask(title, text, action) {
    const dialog = $("confirm");
    if (document.querySelector("dialog[open]")) return Promise.resolve(false);
    setText("confirm-title", title);
    setText("confirm-text", text);
    setText("confirm-action", action);
    dialog.returnValue = "";
    dialog.showModal();
    return new Promise(resolve => dialog.addEventListener("close",
      () => resolve(dialog.returnValue === "confirm"), {once: true}));
  }

  // ---- Desktop module ----------------------------------------------------

  const desktop = {module: null, clearing: null};
  if (typeof window.createStudioDesktop === "function") {
    desktop.module = window.createStudioDesktop($("desktop-root"), body => {
      // Project IDs belong to one pairing, so work left over from an earlier one stops here.
      if (!access?.projects?.some(item => item.id === body.project)) {
        return Promise.reject(new ApiError("Pairing ended.", 401));
      }
      return send(access, body);
    });
  } else {
    $("desktop-missing").hidden = false;
  }

  function clearDesktop() {
    if (!desktop.module) return Promise.resolve();
    const cleared = Promise.race([
      Promise.resolve(desktop.module.clear()).catch(() => {}),
      new Promise(resolve => setTimeout(resolve, 6000)),
    ]);
    desktop.clearing = cleared;
    return cleared.then(() => {
      if (desktop.clearing !== cleared) return;
      desktop.clearing = null;
      render();
    });
  }

  function syncDesktop() {
    if (!desktop.module || desktop.clearing || bench?.closing() || !access || access.closing || !project) return;
    const row = current();
    desktop.module.select(project.id, view === "session" && hasDesktop(row) && !$("desktop-pane").hidden ? row : null, access.scopes);
  }

  // ---- Workbench ---------------------------------------------------------

  // The desktop and the terminal both send input to one guest, so each is released before the other starts.
  const bench = typeof window.createStudioWorkbench !== "function" ? null : window.createStudioWorkbench({
    send, write: transact, ask, node, icon, setText, show, render, view: setView,
    launched: (context, id) => void openSession(context, id),
  });
  const hub = typeof window.createStudioHub !== "function" ? null : window.createStudioHub({
    send, poller, write: transact, node, setText, show, describe, titleOf, modeName, needsOwner, age, short, words,
    open: navigate, moved: () => project?.poller.kick(),
  });
  const objectives = !hub || !bench || typeof window.createStudioObjectives !== "function" ? null : window.createStudioObjectives({
    send, poller, write: transact, ask, node, setText, show, describe, age, short, words,
    open: navigate, changes: openChanges, moved: () => project?.poller.kick(),
  });
  const VIEWS = [...document.querySelectorAll("#views [data-view]")];
  const available = () => ({...bench?.views(current(), access.scopes, access.task),
    git: Boolean(hub && project && allowed("git") && !access.task)});
  const canObjectives = () => Boolean(objectives && project) && allowed("objectives") && !access.task;
  // These cover the workspace from the sidebar and do not depend on the selected session.
  const covering = () => ["overview", "objectives"].includes(view);

  function setView(next) {
    if (!access || access.closing || view === next) return;
    if (next === "overview" ? !hub || !allowed("studio") : next === "objectives" ? !canObjectives() : next !== "session" && !available()[next]) return;
    view = next;
    if (next === "terminal") clearDesktop();
    show("notice", "");
    render();
    if (next === "session") VIEWS[0].focus();
  }

  for (const button of VIEWS) button.addEventListener("click", () => setView(button.dataset.view));

  function renderViews() {
    const open = available();
    if (view === "objectives" ? !canObjectives() : view !== "session" && view !== "overview" && !open[view]) view = "session";
    const overview = view === "overview";
    $("overview").hidden = !overview;
    $("overview-button").hidden = !hub || !allowed("studio");
    $("overview-button").disabled = access.closing;
    if (overview) $("overview-button").setAttribute("aria-current", "page");
    else $("overview-button").removeAttribute("aria-current");
    $("objectives-view").hidden = view !== "objectives";
    $("objectives-button").hidden = !canObjectives();
    $("objectives-button").disabled = access.closing;
    if (view === "objectives") $("objectives-button").setAttribute("aria-current", "page");
    else $("objectives-button").removeAttribute("aria-current");
    $("views").hidden = covering() || !Object.values(open).some(Boolean);
    for (const button of VIEWS) {
      const name = button.dataset.view;
      button.hidden = name !== "session" && !open[name];
      if (name === view) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
      if (name !== "session") $(name + "-view").hidden = name !== view;
    }
    setText("session-tab", current()?.conversation ? "Conversation" : "Session");
  }

  function syncBench() {
    if (access.closing) return;
    const state = {session: access, project, row: current(), view, live: online(), commit: project?.status?.commit || "",
      releasing: Boolean(desktop.clearing)};
    if (project) bench?.sync(state);
    hub?.sync(state);
    objectives?.sync(state);
  }

  $("overview-button").addEventListener("click", () => {
    openSidebar(false);
    setView("overview");
  });
  $("objectives-button").addEventListener("click", () => {
    openSidebar(false);
    setView("objectives");
  });

  // ---- Pairing and teardown ----------------------------------------------

  function disconnect(message = "") {
    const session = access;
    if (!session) return;
    if (message && bench?.unsaved().file) message += " Unsaved edits to " + bench.unsaved().file + " were cleared.";
    access = null;
    drafts.clear();
    session.token = "";
    session.poller?.stop();
    clearTimeout(session.expiry);
    leaveProject();
    view = "session";
    bench?.clear();
    hub?.clear();
    objectives?.clear();
    $("remember-note").hidden = true;
    $("access-meta").title = "";
    clearDesktop();
    for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close("cancel");
    openSidebar(false);
    show("notice", "");
    show("banner-text", "");
    $("banner").hidden = true;
    $("studio").hidden = true;
    $("pairing").hidden = false;
    $("pair-code").value = "";
    $("pair-remember").checked = false;
    $("search").value = "";
    $("project-list").replaceChildren();
    setText("worker", "");
    setText("access-meta", "");
    setText("pair-error", message);
    document.title = "Kazeni Agent Studio";
    $("pair-code").focus();
  }

  async function connect(result, wanted) {
    const remembered = result.remembered === true;
    // The token lives only in this object. A remembered browser is recognised by a cookie scripts cannot read.
    const token = typeof result.token === "string" ? result.token : "";
    if (!token && !remembered) throw new ApiError("The worker did not return a connection.");
    const time = value => Number.isFinite(value) ? value : null;
    const session = {
      token, worker: String(result.worker || "Kazeni worker"), task: result.task || null,
      model: typeof result.model === "string" ? result.model : "",
      provider: ["local", "openai", "anthropic"].includes(result.provider) ? result.provider : null,
      scopes: Array.isArray(result.scopes) ? result.scopes.filter(scope => typeof scope === "string") : [],
      expires: time(result.expires), remembered, rememberUntil: remembered ? time(result.remember_until) : null,
      projects: null, projectError: null, writing: false, closing: false,
    };
    $("pair-code").value = "";
    access = session;
    if (!session.scopes.includes("studio")) {
      // The code is spent and nothing here can use this grant, so end it.
      await send(session, {op: "logout"}).catch(() => {});
      if (access === session) disconnect();
      throw new ApiError("This code does not include Agent Studio. Ask the worker owner for a code with Studio access.");
    }
    desktopOpen = null;
    $("pairing").hidden = true;
    $("studio").hidden = false;
    $("remember-note").hidden = !wanted || remembered;
    setText("remember-note-text", wanted && !remembered
      ? "Connected, but this invitation does not allow the browser to be remembered. Reloading the page ends the connection." : "");
    const date = value => new Date(value * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
    $("access-meta").title = [session.expires !== null && "Access ends " + date(session.expires),
      session.rememberUntil !== null && "Remembered until " + date(session.rememberUntil)].filter(Boolean).join(". ");
    setText("worker", session.worker === "local" ? location.hostname.split(".")[0] : session.worker);
    session.poller = projectPoller(session);
    render();
    session.poller.kick();
    watchExpiry(session);
    $("project-button").focus();
  }

  $("remember-dismiss").addEventListener("click", () => {
    $("remember-note").hidden = true;
    $("session-title").focus();
  });

  // Asks once whether this browser was remembered. Pairing waits, so the two never race to set the cookie.
  async function resume(asked = false) {
    if (access || $("pair-submit").disabled) return;
    $("pair-submit").disabled = true;
    $("pair-resume").hidden = true;
    show("pair-status", "Checking for a saved connection…");
    let status = "";
    try {
      await connect(await send(null, {op: "resume", client: "studio"}, {timeout: 8000}), false);
    } catch (error) {
      if (error.status !== 401) status = "Could not check for a saved connection. Check again, or enter a code.";
      else if (asked) status = "No saved connection was found. Enter a new code.";
      $("pair-resume").hidden = error.status === 401;
    }
    $("pair-submit").disabled = false;
    show("pair-status", status);
    $("pairing").dataset.resuming = "false";
  }

  $("pair-resume").addEventListener("click", () => {
    setText("pair-error", "");
    $("pair-code").focus();
    void resume(true);
  });

  $("pair-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("pair-submit");
    const code = $("pair-code").value.trim();
    if (!code || button.disabled || access) return;
    const remember = $("pair-remember").checked;
    $("pair-resume").hidden = true;
    show("pair-status", "");
    button.disabled = true;
    setText("pair-submit", "Connecting…");
    setText("pair-error", "");
    try {
      await connect(await send(null, {op: "pair", client: "studio", code, remember}), remember);
    } catch (error) {
      if (!access) {
        setText("pair-error", error.uncertain
          ? "Could not confirm the connection. Try again. If the code is refused, ask for a new one." : error.message);
        $("pair-code").focus();
      }
    } finally {
      button.disabled = false;
      setText("pair-submit", "Connect");
    }
  });

  function watchExpiry(session) {
    if (access !== session || session.expires === null) return;
    const remaining = session.expires * 1000 - Date.now();
    if (remaining <= 0) disconnect("This connection has expired. Enter a new code to reconnect.");
    else session.expiry = setTimeout(() => watchExpiry(session), Math.min(remaining, 2147483647));
  }

  const unsent = () => [...drafts.values()].filter(draft => draft.text.trim()).length + (bench?.unsaved().drafts || 0) + (hub?.drafts() || 0)
    + (objectives?.drafts() || 0);

  $("logout").addEventListener("click", async () => {
    const session = access;
    if (!session || session.closing) return;
    const count = unsent();
    const file = bench?.unsaved().file;
    const lost = [file && "Your unsaved edits to " + file + " will be discarded.", count && (count === 1
      ? "Your unsent draft will be discarded." : count + " unsent drafts will be discarded.")].filter(Boolean).join(" ");
    if (lost && !await ask("Sign out?", lost, "Sign out")) return;
    if (access !== session || session.closing) return;
    session.closing = true;
    render();
    await Promise.all([clearDesktop(), bench?.closeTerminal()]);
    if (access !== session) return;
    try {
      await send(session, {op: "logout"});
    } catch {
      if (access === session && !await ask("The worker did not confirm sign-out",
        session.remembered ? "You can disconnect this tab now, but this browser may still be remembered. Reloading could sign in again until access expires or the worker owner revokes it."
          : "You can disconnect this browser now. The pairing stays valid on the worker until it expires or its owner revokes it.",
        "Disconnect")) {
        if (access === session) {
          session.closing = false;
          reconnect();
          render();
        }
        return;
      }
    }
    if (access === session) disconnect();
  });

  // ---- Projects and status -----------------------------------------------

  function projectPoller(session) {
    let failures = 0;
    return poller(async signal => {
      try {
        const result = await send(session, {op: "studio_projects"}, {signal});
        if (!Array.isArray(result.projects)) throw new ApiError("The worker returned an invalid project list.");
        session.projects = result.projects.filter(item => typeof item?.id === "string" && item.id)
          .map(item => ({id: item.id, name: String(item.name || "Untitled project")}));
        session.projectError = null;
        failures = 0;
        if (project && !session.projects.some(item => item.id === project.id)) {
          const file = bench?.unsaved().file;
          leaveProject();
          clearDesktop();
          show("notice", "That project is no longer shared with this browser."
            + (file ? " Unsaved edits to " + file + " were cleared." : ""));
        }
        if (!project && session.projects.length) selectProject(session.projects[0]);
      } catch (error) {
        if (access !== session) return 0;
        session.projectError = error;
        failures += 1;
      }
      render();
      return failures ? backoff(failures) : 60000;
    });
  }

  function leaveProject() {
    leaveTalk();
    bench?.leaveProject();
    hub?.leaveProject();
    objectives?.leaveProject();
    if (view !== "overview") view = "session";
    project?.poller.stop();
    project = null;
  }

  function selectProject(entry) {
    openSidebar(false);
    if (project?.id === entry.id) return;
    leaveProject();
    clearDesktop();
    show("notice", "");
    $("search").value = "";
    const context = {id: entry.id, name: entry.name, status: null, error: null, uncertain: null, poller: null};
    context.poller = statusPoller(access, context);
    project = context;
    render();
    context.poller.kick();
  }

  function statusPoller(session, context) {
    let failures = 0;
    return poller(async signal => {
      const uncertain = context.uncertain;
      try {
        const result = await send(session, {op: "studio_status", project: context.id}, {signal});
        if (project !== context) return 0;
        if (!Array.isArray(result.tasks)) throw new ApiError("The worker returned an invalid status.");
        context.status = {
          repo: String(result.repo || context.name), commit: typeof result.commit === "string" ? result.commit : "",
          tasks: result.tasks.filter(row => typeof row?.id === "string" && row.id),
          runs: Array.isArray(result.runs) ? result.runs.filter(run => run && typeof run === "object") : [],
          resources: result.resources && typeof result.resources === "object" ? result.resources : {},
        };
        context.error = null;
        failures = 0;
        if (context.uncertain === uncertain) context.uncertain = null;
        if (!talk) {
          const tasks = context.status.tasks;
          const first = tasks.find(row => row.id === (session.lastTask?.get(context.id) || session.task))
            || tasks.find(needsOwner) || tasks.find(row => row.state === "running") || tasks[0];
          if (first) selectTask(first.id);
        }
      } catch (error) {
        if (project !== context || access !== session) return 0;
        context.error = error;
        failures += 1;
      }
      render();
      updateLaunch();
      return failures ? backoff(failures) : document.hidden ? 15000 : 3000;
    });
  }

  function reconnect() {
    access?.poller?.kick();
    project?.poller.kick();
    talk?.poller?.kick();
  }

  $("reconnect").addEventListener("click", reconnect);
  window.addEventListener("online", reconnect);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      project?.poller.kick();
      talk?.poller?.kick();
    }
  });

  // ---- Conversation ------------------------------------------------------

  const draftKey = id => project.id + "\n" + id;
  const draftOf = id => access && drafts.get(draftKey(id)) || {text: "", turn: null};

  function leaveTalk() {
    talk?.poller?.stop();
    talk = null;
    bench?.leaveTask();
    if (!["files", "git", "overview", "objectives"].includes(view)) view = "session";
    follow = true;
    drawn = [];
    $("log").replaceChildren();
    $("partial-text").replaceChildren();
    $("partial").hidden = true;
    $("prompt").hidden = true;
    $("prompt").open = false;
    setText("prompt-preview", "");
    $("prompt-text").replaceChildren();
    $("draft").value = "";
  }

  function selectTask(id) {
    if (talk?.id === id) return;
    leaveTalk();
    talk = {id, chat: null, error: null, uncertain: null, sentTurn: null, note: "", turnAt: 0, starting: false,
      partial: "", prompt: null, poller: null};
    (access.lastTask ??= new Map()).set(project.id, id);
    $("draft").value = draftOf(id).text;
    fitDraft();
  }

  function ensureChat() {
    if (!talk || talk.poller || !current()?.conversation) return;
    talk.poller = chatPoller(access, project, talk);
    talk.poller.kick();
  }

  function chatPoller(session, context, conversation) {
    let failures = 0;
    return poller(async signal => {
      const uncertain = conversation.uncertain;
      const began = performance.now();
      try {
        const chat = await send(session, {op: "studio_chat", project: context.id, task: conversation.id}, {signal});
        if (talk !== conversation) return 0;
        if (typeof chat.state !== "string" || !Array.isArray(chat.events)) {
          throw new ApiError("The worker returned an invalid conversation.");
        }
        const previous = conversation.chat;
        if (previous && previous.turn !== chat.turn) {
          conversation.turnAt = performance.now();
          conversation.note = "";
        }
        conversation.chat = chat;
        conversation.error = null;
        failures = 0;
        if (conversation.uncertain === uncertain && uncertain) {
          conversation.uncertain = null;
          conversation.note = "Delivery was not confirmed. Check the transcript before sending again.";
        }
      } catch (error) {
        if (talk !== conversation || access !== session) return 0;
        conversation.error = error;
        failures += 1;
      }
      render();
      if (failures) return backoff(failures);
      if (document.hidden) return 15000;
      const state = conversation.chat.state;
      const base = ENDED.has(state) ? 20000 : state === "thinking" ? 600 : state === "question" ? 3000 : 1200;
      return Math.max(base, performance.now() - began);
    });
  }

  let drawn = [];
  let follow = true;

  function turnNode(event) {
    const article = node("article", "", "turn turn-" + event.kind);
    const body = node("div", "", "prose");
    prose(body, event.text);
    article.append(node("h3", NAMES[event.kind]), body);
    return article;
  }

  // Events arrive as a sliding window, so drop turns that left and append new ones.
  function drawTranscript(chat) {
    const events = chat.events.filter(event => NAMES[event?.kind] && typeof event.text === "string");
    const last = events.at(-1);
    if (chat.state === "question" && chat.question && last?.text !== chat.question) {
      events.push({kind: "question", text: chat.question});
    }
    let gone = 0;
    while (!drawn.slice(gone).every((item, index) => events[index]?.kind === item.kind && events[index].text === item.text)) gone += 1;
    for (const item of drawn.splice(0, gone)) item.element.remove();
    for (const event of events.slice(drawn.length)) {
      const element = turnNode(event);
      drawn.push({kind: event.kind, text: event.text, element});
      $("log").append(element);
    }

    const prompt = typeof chat.prompt === "string" ? chat.prompt.trim() : "";
    if (talk.prompt !== prompt) {
      talk.prompt = prompt;
      $("prompt").hidden = !prompt;
      setText("prompt-preview", prompt.replace(/\s+/g, " ").slice(0, 240));
      prose($("prompt-text"), prompt);
    }
    const partial = typeof chat.partial === "string" ? chat.partial : "";
    if (talk.partial !== partial) {
      talk.partial = partial;
      prose($("partial-text"), partial);
    }
    $("partial").hidden = !partial;
  }

  function stick() {
    const scroller = $("scroller");
    if (follow) scroller.scrollTop = scroller.scrollHeight;
    $("latest").hidden = follow;
  }

  $("scroller").addEventListener("scroll", () => {
    const scroller = $("scroller");
    follow = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 60;
    $("latest").hidden = follow;
  }, {passive: true});
  new ResizeObserver(() => { if (follow) stick(); }).observe($("scroller"));
  $("latest").addEventListener("click", () => {
    follow = true;
    stick();
    $("scroller").focus({preventScroll: true});
  });

  // ---- Composer ----------------------------------------------------------

  function fitDraft() {
    if (CSS.supports("field-sizing", "content")) return;
    const draft = $("draft");
    draft.style.height = "auto";
    draft.style.height = Math.min(draft.scrollHeight, innerHeight * 0.32) + "px";
  }

  // Returns why the current draft cannot be sent, or "" when it can.
  function blocked() {
    const chat = talk?.chat;
    const text = $("draft").value;
    if (!chat || talk.error || !online()) return "Reconnect before sending. Your draft is kept.";
    if (talk.uncertain) return "Checking whether your message arrived…";
    if (access.writing) return talk.sending ? "Sending…" : "Another action is in progress.";
    if (chat.queued || chat.turn && chat.turn === talk.sentTurn) return "Message queued. The agent reads it on its next turn.";
    if (!chat.turn) return "You can reply while the agent is thinking or asks a question.";
    if (encoder.encode(text).length > TEXT_LIMIT) return "Shorten the message to 4 KB or less.";
    if (HIDDEN_CHARS.test(text)) return "Remove hidden characters or combined emoji before sending.";
    return "";
  }

  function renderComposer() {
    const chat = talk?.chat;
    const text = $("draft").value;
    const ended = Boolean(chat && ENDED.has(chat.state));
    const replies = allowed("reply");
    $("composer").hidden = !chat || !replies || ended && !text;
    show("readonly", !chat ? "" : !replies ? "This connection can read the conversation but not reply."
      : ended && !text ? "This conversation has ended." : "");
    if ($("composer").hidden) return;
    const question = chat.state === "question" && Boolean(chat.turn);
    const reason = ended ? "This conversation has ended. Copy your draft if you want to keep it." : blocked();
    const draft = draftOf(talk.id);
    let note = reason || talk.note;
    if (!note && text.trim() && draft.turn && draft.turn !== chat.turn) {
      note = "The agent moved to a new turn. Check your draft before sending.";
    }
    if (!note && chat.turn) note = question ? "Your answer goes to the agent." : "Sending redirects this turn and skips its pending action.";
    $("composer").dataset.question = String(question);
    setText("target", ended ? "Unsent draft" : question ? "Answer the question"
      : chat.turn ? "Redirect turn " + chat.step + " of " + chat.limit : "Draft a reply");
    setText("compose-note", note);
    setText("send-label", talk.sending ? "Sending" : question ? "Answer" : "Send");
    $("send").disabled = Boolean(reason) || !text.trim();
    const bytes = encoder.encode(text).length;
    show("count", bytes > TEXT_LIMIT * 0.85 ? bytes + " / " + TEXT_LIMIT : "");
    $("count").dataset.over = String(bytes > TEXT_LIMIT);
  }

  $("draft").addEventListener("input", () => {
    if (!talk || !access) return;
    const text = $("draft").value;
    if (text) drafts.set(draftKey(talk.id), {text, turn: talk.chat?.turn || null});
    else drafts.delete(draftKey(talk.id));
    talk.note = "";
    fitDraft();
    renderComposer();
  });

  $("draft").addEventListener("keydown", event => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && !event.isComposing && !event.repeat) {
      event.preventDefault();
      $("composer").requestSubmit($("send"));
    }
  });

  $("composer").addEventListener("submit", async event => {
    event.preventDefault();
    const session = access;
    const context = project;
    const conversation = talk;
    const text = $("draft").value;
    if (!conversation || !text.trim() || !allowed("reply") || blocked()) return;
    if (performance.now() - conversation.turnAt < 500) {
      conversation.note = "The turn just changed. Check your draft, then send again.";
      renderComposer();
      return;
    }
    const turn = conversation.chat.turn;
    const key = draftKey(conversation.id);
    session.writing = conversation.sending = true;
    render();
    try {
      await send(session, {op: "studio_reply", project: context.id, task: conversation.id, turn, text}, {timeout: 20000});
      conversation.sentTurn = turn;
      conversation.note = "";
      if (drafts.get(key)?.text === text) drafts.delete(key);
      if (talk === conversation && $("draft").value === text) {
        $("draft").value = "";
        fitDraft();
      }
      follow = talk === conversation || follow;
    } catch (error) {
      if (error.uncertain) conversation.uncertain = {};
      else conversation.note = "Not sent. The turn may have changed. Your draft is kept.";
    } finally {
      session.writing = conversation.sending = false;
      if (access === session) {
        render();
        if (talk === conversation) conversation.poller.kick();
      }
    }
  });

  window.addEventListener("beforeunload", event => {
    const kept = bench?.unsaved();
    if (unsent() || kept?.file || kept?.shell) event.preventDefault();
  });

  // ---- Launch and cancel -------------------------------------------------

  // A failed write is never repeated. An uncertain one blocks launches until a fresh status read.
  async function transact(body, context, timeout) {
    const session = access;
    if (!session || session.writing || !online() || project !== context) {
      throw new ApiError(session?.writing ? "Another action is in progress." : "The connection to the worker is not ready.");
    }
    session.writing = true;
    render();
    try {
      return await send(session, body, {timeout});
    } catch (error) {
      if (error.uncertain && access === session && project === context) context.uncertain = {};
      throw error;
    } finally {
      session.writing = false;
      if (access === session) render();
    }
  }

  async function act(body, context, failure, timeout) {
    const session = access;
    if (session.writing || !online() || project !== context) return null;
    show("notice", "");
    let result = null;
    try {
      result = await transact(body, context, timeout);
    } catch (error) {
      if (access === session && project === context) {
        show("notice", error.uncertain ? failure + " could not be confirmed. Check the session list before trying again."
          : failure + " was refused. " + error.message);
      }
    }
    if (access !== session || project !== context) return null;
    return result;
  }

  $("cancel").addEventListener("click", async () => {
    const context = project;
    const row = current();
    if (!canCancel(row)) return;
    const confirmed = await ask("Cancel this session?",
      titleOf(row) + " (" + short(row.id) + ") will stop and its guest will shut down.", "Cancel session");
    if (!confirmed || project !== context || !canCancel(rows().find(item => item.id === row.id))) return;
    await act({op: "studio_cancel", project: context.id, task: row.id}, context, "Cancellation", 20000);
    if (project === context) context.poller.kick();
  });

  let review = null;
  const launchMode = () => $("launch-form").elements.mode.value;

  function updateLaunch() {
    if (!review || !$("launch").open) return;
    const status = review.context.status;
    const moved = status.commit !== review.commit;
    setText("launch-commit", review.commit);
    $("launch-moved").hidden = !moved;
    setText("launch-moved-text", moved ? "The project moved to " + short(status.commit) + " while you were reviewing." : "");
    $("launch-review").disabled = !status.commit;
    const {active, limit} = status.resources;
    show("launch-capacity", Number.isFinite(active) && Number.isFinite(limit) ? active + " of " + limit + " guests running" : "");
    setText("launch-confirm", launchMode() === "coding" ? "Launch coding desktop" : "Launch Git report");
    $("launch-confirm").disabled = moved || !online() || access.writing || Boolean(review.context.uncertain);
  }

  function openLaunch() {
    if (!access || !online() || !canLaunch() || !project.status.commit || document.querySelector("dialog[open]")) return;
    review = {context: project, commit: project.status.commit};
    setText("launch-project", "In " + project.name);
    const dialog = $("launch");
    dialog.returnValue = "";
    dialog.showModal();
    updateLaunch();
    $("launch-form").querySelector("input:checked").focus();
  }

  $("launch-button").addEventListener("click", openLaunch);
  $("launch-form").addEventListener("change", updateLaunch);
  $("launch-review").addEventListener("click", () => {
    review.commit = review.context.status.commit;
    updateLaunch();
    $("launch-confirm").focus();
  });
  $("launch").addEventListener("close", async () => {
    const reviewed = review;
    review = null;
    if ($("launch").returnValue !== "confirm" || !access || project !== reviewed?.context
        || !canLaunch() || project.status.commit !== reviewed.commit || project.uncertain) return;
    const context = reviewed.context;
    const result = await act({op: "studio_launch", project: context.id, mode: launchMode(), commit: reviewed.commit},
      context, "The launch", 45000);
    if (project !== context) return;
    if (typeof result?.id === "string") await openSession(context, result.id);
    else context.poller.kick();
  });

  async function openSession(context, id) {
    openSidebar(false);
    view = "session";
    selectTask(id);
    const launched = talk;
    launched.starting = true;
    render();
    await context.poller.kick();
    launched.starting = false;
    if (talk === launched) render();
  }

  $("agent-button").addEventListener("click", () => bench.openAgent());

  // Opens an exact session from the overview, which may belong to another project.
  async function navigate(id, task) {
    const session = access;
    if (!session || session.closing || !await leaveEdits(id) || access !== session || session.closing) return;
    const entry = session.projects?.find(item => item.id === id);
    if (!entry) return show("notice", "That project is no longer shared with this browser.");
    view = "session";
    selectProject(entry);
    if (task) selectTask(task);
    show("notice", "");
    render();
    $("session-title").focus();
  }

  // Changes is only offered for a finished session with an export. Otherwise the session itself says why.
  async function openChanges(id, task) {
    await navigate(id, task);
    if (project?.id === id && talk?.id === task && view === "session") setView("changes");
  }

  // Unsaved file edits belong to the open project, so ask before another one replaces it.
  function leaveEdits(id) {
    const file = id !== project?.id && bench?.unsaved().file;
    return file ? ask("Switch project?", "Your unsaved edits to " + file + " will be discarded.", "Discard edits") : Promise.resolve(true);
  }

  // ---- Project switcher --------------------------------------------------

  let matches = [];
  let active = 0;

  function drawProjects() {
    const query = $("project-search").value.trim().toLowerCase();
    matches = (access?.projects || []).filter(item => item.name.toLowerCase().includes(query));
    active = Math.min(active, Math.max(0, matches.length - 1));
    $("project-list").replaceChildren(...matches.map((item, index) => {
      const option = node("div", "", "option");
      option.id = "project-option-" + index;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", String(index === active));
      option.dataset.active = String(index === active);
      option.append(node("span", item.name));
      if (item.id === project?.id) option.append(icon("check"));
      option.addEventListener("click", () => pickProject(item));
      return option;
    }));
    $("project-none").hidden = matches.length > 0;
    if (matches.length) {
      $("project-search").setAttribute("aria-activedescendant", "project-option-" + active);
      $("project-list").children[active].scrollIntoView({block: "nearest"});
    } else {
      $("project-search").removeAttribute("aria-activedescendant");
    }
  }

  async function pickProject(item) {
    $("projects").close();
    const session = access;
    if (!session || session.closing) return;
    if (!await leaveEdits(item.id) || access !== session || session.closing) return;
    if (view === "overview") view = "session";
    selectProject(item);
    render();
  }

  function openProjects() {
    if (!access || access.closing || document.querySelector("dialog[open]")) return;
    $("project-search").value = "";
    active = Math.max(0, (access.projects || []).findIndex(item => item.id === project?.id));
    $("projects").showModal();
    drawProjects();
    $("project-search").focus();
  }

  $("project-button").addEventListener("click", openProjects);
  $("project-search").addEventListener("input", () => {
    active = 0;
    drawProjects();
  });
  $("project-search").addEventListener("keydown", event => {
    if (event.isComposing) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (matches.length) active = (active + (event.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length;
      drawProjects();
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (matches[active]) pickProject(matches[active]);
    }
  });
  $("projects").addEventListener("click", event => {
    if (event.target === $("projects")) $("projects").close();
  });

  // ---- Shell -------------------------------------------------------------

  function openSidebar(open) {
    const shown = open && drawer.matches;
    const had = $("sidebar").contains(document.activeElement);
    $("sidebar").dataset.open = String(shown);
    $("scrim").hidden = !shown;
    $("menu").setAttribute("aria-expanded", String(shown));
    if (shown) $("project-button").focus();
    else if (had && drawer.matches) $("menu").focus();
  }

  $("menu").addEventListener("click", () => openSidebar(true));
  $("scrim").addEventListener("click", () => openSidebar(false));
  drawer.addEventListener("change", () => openSidebar(false));
  wide.addEventListener("change", () => render());
  $("search").addEventListener("input", renderSessions);
  $("desktop-toggle").addEventListener("click", () => {
    desktopOpen = $("desktop-pane").hidden;
    render();
  });
  document.addEventListener("keydown", event => {
    if (!access || $("desktop-root").contains(event.target)) return;
    if ((event.metaKey || event.ctrlKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === "k") {
      event.preventDefault();
      openProjects();
    } else if (event.key === "Escape" && $("sidebar").dataset.open === "true" && !document.querySelector("dialog[open]")) {
      openSidebar(false);
    }
  });

  function renderSessions() {
    const query = $("search").value.trim().toLowerCase();
    const visible = rows().filter(row => [titleOf(row), row.id, row.model, row.mode, modeName(row), row.state, describe(row)[0]]
      .some(value => typeof value === "string" && value.toLowerCase().includes(query)));
    const groups = [
      ["Needs you", visible.filter(needsOwner)],
      ["Active", visible.filter(row => row.state !== "closed" && !needsOwner(row))],
      ["Earlier", visible.filter(row => row.state === "closed")],
    ].filter(([, items]) => items.length);
    const empty = groups.length ? "" : !project ? "" : !project.status ? (project.error ? "Sessions are unavailable." : "Loading sessions…")
      : query ? "No sessions match your search." : "No sessions yet.";
    const selected = covering() ? null : talk?.id;
    const stamp = JSON.stringify([project?.id, selected, empty, groups.map(([name, items]) =>
      [name, items.map(row => [row.id, titleOf(row), row.model, modeName(row), describe(row), age(row.created_at)])])]);
    if (stamp === listStamp) return;
    listStamp = stamp;
    const list = $("sessions");
    const focused = list.contains(document.activeElement) ? document.activeElement.dataset.task : null;
    const scroll = list.scrollTop;
    list.replaceChildren();
    if (empty) list.append(node("p", empty));
    for (const [name, items] of groups) {
      list.append(node("h2", name));
      for (const row of items) {
        const [label, tone] = describe(row);
        const button = node("button", "", "session");
        const dot = node("span", "", "dot");
        const sub = node("span", "", "sub");
        button.type = "button";
        button.dataset.task = row.id;
        if (row.id === selected) button.setAttribute("aria-current", "true");
        dot.dataset.tone = tone;
        sub.append(node(needsOwner(row) ? "b" : "span", label), " · " + (row.model || (row.title ? modeName(row) : short(row.id))));
        button.append(dot, node("strong", titleOf(row)), node("time", age(row.created_at)), sub);
        button.addEventListener("click", () => {
          if (!access || access.closing) return;
          view = "session";
          selectTask(row.id);
          show("notice", "");
          openSidebar(false);
          render();
        });
        list.append(button);
        if (focused === row.id) button.focus({preventScroll: true});
      }
    }
    list.scrollTop = scroll;
  }

  function renderBuilds() {
    const runs = project?.status?.runs || [];
    $("builds").hidden = !runs.length;
    const stamp = JSON.stringify(runs);
    if (stamp === buildStamp) return;
    buildStamp = stamp;
    const failed = runs.filter(run => run.state === "failed").length;
    setText("builds-summary", failed ? failed + " failed" : runs.length + " recent");
    $("runs").replaceChildren(...runs.map(run => {
      const item = node("li");
      const dot = node("span", "", "dot");
      dot.dataset.tone = run.state === "success" ? "mint" : run.state === "failed" ? "red"
        : ["running", "queued"].includes(run.state) ? "peach" : "";
      item.append(dot, node("span", [run.name || "Workflow", short(run.commit)].filter(Boolean).join(" · ")),
        node("span", words(run.state) || "Unknown", "muted"));
      return item;
    }));
  }

  function renderBanner() {
    const error = access.projectError || project?.error;
    $("banner").hidden = !error;
    if (!error) return;
    const denied = [400, 403, 404].includes(error.status);
    setText("banner-text", denied && !access.projectError ? "This project is unavailable. It may have moved or lost its access."
      : denied ? "The worker refused the project list for this connection."
      : (project?.status ? "Connection interrupted. Showing the last update and retrying." : "Cannot reach the worker. Retrying."));
  }

  function emptyState(row) {
    const state = {title: "", text: "", fox: "asleep", action: ""};
    const failed = access.projectError || project?.error;
    if (!project) {
      if (!access.projects) state.title = failed ? "Waiting for the worker" : "Opening your projects…";
      else if (!access.projects.length) {
        state.title = "No projects shared";
        state.text = "The worker owner chooses which projects this browser can open when creating a code.";
      } else {
        state.title = "Choose a project";
        state.action = "projects";
      }
    } else if (!project.status) {
      state.title = failed ? "Waiting for " + project.name : "Opening " + project.name + "…";
    } else if (talk?.starting) {
      state.title = "Starting your session…";
      state.fox = "happy";
    } else if (!row && talk) {
      state.title = "Session not listed";
      state.text = "Only the 40 most recent sessions appear here. Choose another from the list.";
    } else if (!row) {
      state.title = "No sessions yet";
      state.text = canAgent() ? "Give an agent a task, and follow its work here."
        : canLaunch() ? "Launch a coding desktop or a Git report from the current commit."
        : "Sessions started on the worker will appear here.";
      state.action = canAgent() ? "agent" : canLaunch() ? "launch" : "";
    } else if (row.state === "closed") {
      state.title = row.outcome === "success" ? "This session finished" : "This session has closed";
      state.action = available().changes ? "changes" : "";
      state.text = row.mode === "report" ? "Open Mission Control on the worker to read the report."
        : "Its guest has shut down, so there is no desktop to watch.";
      state.fox = row.outcome === "success" ? "happy" : "asleep";
    } else {
      state.fox = "curious";
      state.title = modeName(row) + (row.state === "running" ? " running" : " is " + (words(row.state).toLowerCase() || "waiting"));
      state.text = row.mode !== "coding" ? "Git reports run without a conversation or a live desktop here."
        : row.state !== "running" ? "The desktop appears here once the guest is running."
        : !allowed("view") ? "This connection does not include desktop viewing."
        : "This session belongs to a team, so its desktop is not available here.";
    }
    return state;
  }

  function render() {
    if (!access) return;
    ensureChat();
    renderViews();
    const row = current();
    const status = project?.status;
    const chat = talk?.chat;
    const live = online();

    setText("project-name", project?.name || "Choose a project");
    const {active: running, limit} = status?.resources || {};
    setText("project-meta", [short(status?.commit), Number.isFinite(running) && Number.isFinite(limit)
      ? running + " of " + limit + " guests" : ""].filter(Boolean).join(" · "));
    $("launch-button").hidden = !canLaunch();
    $("launch-button").disabled = !live || access.writing || !status.commit || Boolean(project.uncertain);
    $("agent-button").hidden = !canAgent();
    $("agent-button").disabled = $("launch-button").disabled;
    $("link-dot").dataset.tone = access.projectError || project?.error ? "red" : access.projects && (live || !project) ? "mint" : "";
    setText("access-meta", access.closing ? "Signing out…" : access.projectError || project?.error ? "Reconnecting"
      : access.expires === null ? "Connected" : access.remembered ? "Remembered · " + span(access.expires - Date.now() / 1000)
      : "Access ends in " + span(access.expires - Date.now() / 1000));
    $("logout").disabled = access.closing;
    renderBanner();
    renderSessions();
    renderBuilds();

    // Header
    const [label, tone] = row ? (chat && row.state !== "closed" && AGENT[chat.state] || describe(row)) : ["", ""];
    const overview = view === "overview";
    const team = view === "objectives";
    const browsing = covering() || Boolean(project) && ["files", "git"].includes(view);
    setText("session-title", overview ? "Overview" : team ? "Objectives" : browsing ? project.name : row ? titleOf(row) : project?.name || "Agent Studio");
    const left = row && row.state !== "closed" && Number.isFinite(row.expires_at) ? row.expires_at - Date.now() / 1000 : 0;
    setText("session-meta", overview ? "Sessions across every project shared with this browser"
      : team ? "Approved team runs in " + project.name : browsing ? "Working tree on the worker" : row ? [modeName(row), row.model, short(row.id), left > 0 ? "Closes in " + span(left) : ""]
      .filter(Boolean).join(" · ") : "");
    show("session-state", browsing ? "" : label);
    $("session-state").dataset.tone = tone;
    $("cancel").hidden = browsing || !canCancel(row);
    $("cancel").disabled = !live || access.writing;
    document.title = overview ? "Overview · Agent Studio" : team ? "Objectives · Agent Studio" : (row ? (needsOwner(row) ? "• " : "") + titleOf(row) + " · " : "") + "Agent Studio";

    // Panes
    const talks = Boolean(row?.conversation);
    const screen = hasDesktop(row);
    const open = screen && (!talks || (desktopOpen ?? wide.matches));
    const layout = talks ? (open ? "split" : "chat") : open ? "desktop" : "empty";
    $("panes").hidden = view !== "session";
    $("panes").dataset.view = layout;
    $("chat").hidden = !talks;
    $("desktop-pane").hidden = !open;
    $("empty").hidden = layout !== "empty";
    $("desktop-toggle").hidden = view !== "session" || !(talks && screen);
    $("desktop-toggle").setAttribute("aria-expanded", String(open));
    if (layout === "empty") {
      const state = emptyState(row);
      setText("empty-title", state.title);
      setText("empty-text", state.text);
      $("empty-fox").className = "fox fox-" + state.fox;
      const action = $("empty-action");
      action.hidden = !state.action;
      action.dataset.action = state.action;
      action.disabled = ["launch", "agent"].includes(state.action) && $("launch-button").disabled;
      setText("empty-action", {launch: "New session", agent: "New agent", changes: "Review changes"}[state.action] || "Choose project");
    }

    if (talks) {
      if (chat) drawTranscript(chat);
      const approval = chat?.state === "approval";
      const activity = talk.error ? (chat ? "Conversation interrupted. Retrying…" : "The conversation is unavailable. Retrying…")
        : !chat ? "Loading the conversation…"
        : ENDED.has(chat.state) || chat.partial ? "" : approval ? "Approval needed. Review the request in Mission Control."
        : (AGENT[chat.state]?.[0] || words(chat.state)) + (chat.limit ? " · Turn " + chat.step + " of " + chat.limit : "");
      show("activity-text", activity);
      $("activity").hidden = !activity;
      $("activity").dataset.tone = talk.error ? "muted" : AGENT[chat?.state]?.[1] || "mint";
      renderComposer();
      stick();
    }
    syncDesktop();
    syncBench();
  }

  $("empty-action").addEventListener("click", () => {
    const action = $("empty-action").dataset.action;
    if (action === "launch") openLaunch();
    else if (action === "agent") bench.openAgent();
    else if (action === "changes") setView("changes");
    else openProjects();
  });

  setText("shortcut", mac ? "⌘ Return" : "Ctrl Enter");
  $("pair-code").focus();
  void resume();
})();
