"use strict";

(() => {
  const FRAME_AGE = 4000;
  const keys = new Map([
    ["Enter", "ret"], ["Escape", "esc"], [" ", "spc"], ["Tab", "tab"],
    ["Backspace", "backspace"], ["Delete", "delete"], ["Home", "home"], ["End", "end"],
    ["PageUp", "pgup"], ["PageDown", "pgdn"], ["ArrowUp", "up"], ["ArrowDown", "down"],
    ["ArrowLeft", "left"], ["ArrowRight", "right"],
  ]);

  function chord(event) {
    const key = keys.get(event.key) ?? (/^(?:[a-z0-9]|F(?:[1-9]|1[0-2]))$/i.test(event.key)
      ? event.key.toLowerCase() : "");
    if (!key || key === "tab" || event.isComposing) return "";
    return [
      event.ctrlKey && "ctrl", event.altKey && "alt",
      event.metaKey && "super", event.shiftKey && "shift", key,
    ].filter(Boolean).join("+");
  }

  window.createStudioDesktop = (element, request) => {
    function node(tag, name, className = "") {
      const item = document.createElement(tag);
      item.textContent = name;
      item.className = className;
      return item;
    }

    function button(name, handler) {
      const item = node("button", name);
      item.type = "button";
      item.addEventListener("click", handler);
      return item;
    }

    let selection = null;
    let watching = false;
    let run = 0;
    let pollTimer;
    let freshnessTimer;
    let inFlight = false;
    let command = null;
    let cleanup = null;
    let lease = null;
    let image = null;
    let frameStarted = -Infinity;
    let failures = 0;
    let message = "";

    const title = node("h2", "Guest desktop");
    const status = node("p", "", "studio-desktop-status");
    status.setAttribute("role", "status");
    const viewport = node("div", "", "studio-desktop-viewport");
    viewport.setAttribute("aria-label", "Guest desktop keyboard and pointer input");
    viewport.setAttribute("role", "group");
    const watch = button("Watch desktop", () => {
      if (watching) {
        void stop();
        return;
      }
      watching = true;
      message = "";
      render();
      schedule(0);
    });
    const control = button("Take control", async () => {
      if (lease) {
        await release();
        return;
      }
      const target = selection;
      const version = run;
      confirmation.returnValue = "";
      confirmation.showModal();
      await new Promise(resolve => confirmation.addEventListener("close", resolve, {once: true}));
      if (confirmation.returnValue !== "take" || selection !== target || version !== run
          || !canTake()) return;
      const pending = {target, held: false, observed: false};
      lease = pending;
      await execute(async () => {
        await call(target, "take");
        pending.held = true;
        pending.observed = target.control === "mine";
      }, true);
    });
    const actions = node("div", "", "studio-desktop-actions");
    actions.append(watch, control);
    const controls = node("div", "", "studio-desktop-controls");
    for (const [label, key] of [["Terminal", "super+ret"], ["Launcher", "super+spc"],
      ["Enter", "ret"], ["Esc", "esc"], ["Tab", "tab"]]) {
      controls.append(button(label, () => input("key", {key})));
    }
    const form = node("form", "", "studio-desktop-type");
    const field = node("input", "");
    field.type = "text";
    field.maxLength = 256;
    field.autocomplete = "off";
    field.spellcheck = false;
    field.placeholder = "Type US keyboard text";
    field.setAttribute("aria-label", "Text to type in the guest");
    const send = node("button", "Send");
    send.type = "submit";
    form.append(field, send);

    const confirmation = node("dialog", "", "studio-desktop-confirm");
    confirmation.setAttribute("aria-label", "Take control of the guest desktop");
    const confirmForm = node("form", "");
    confirmForm.method = "dialog";
    const cancel = node("button", "Cancel");
    cancel.value = "cancel";
    cancel.autofocus = true;
    const take = node("button", "Take control");
    take.value = "take";
    const confirmActions = node("div", "", "studio-desktop-actions");
    confirmActions.append(cancel, take);
    confirmForm.append(node("h2", "Take control?"),
      node("p", "Keyboard and pointer input will be sent to this guest. Control expires after 60 seconds of inactivity."),
      confirmActions);
    confirmation.append(confirmForm);
    element.classList.add("studio-desktop");
    element.replaceChildren(title, actions, status, viewport, controls, form, confirmation);

    function call(target, op, args = {}) {
      return request({op: "studio_" + op, project: target.project, task: target.id, ...args})
        .then(result => {
          if (result?.ok === false) throw new Error(result.error || "Desktop action failed.");
          return result;
        });
    }

    function fresh() {
      return watching && !document.hidden && image && performance.now() - frameStarted < FRAME_AGE;
    }

    function canTake() {
      return fresh() && selection?.canControl && selection.control !== "busy" && !command && !cleanup;
    }

    function canInput() {
      return Boolean(fresh() && lease?.held && selection?.canControl
        && selection.control !== "busy" && !command && !cleanup);
    }

    function render() {
      element.hidden = !selection;
      watch.textContent = watching ? "Stop watching" : "Watch desktop";
      control.hidden = !selection?.canControl || !watching;
      control.textContent = lease ? "Release control" : selection?.control === "busy" ? "Control in use" : "Take control";
      control.disabled = lease ? Boolean(cleanup) : !canTake();
      viewport.hidden = !image;
      viewport.tabIndex = lease?.held ? 0 : -1;
      viewport.dataset.control = lease?.held ? "mine" : "";
      controls.hidden = form.hidden = !lease?.held;
      for (const item of [...controls.children, field, send]) item.disabled = !canInput();
      const text = message || (!watching ? "Watch this session’s live desktop."
        : !fresh() ? "Waiting for a fresh desktop frame…"
        : lease?.held ? "You have control. Click the desktop to focus keyboard input."
        : "Live view · Read only");
      if (status.textContent !== text) status.textContent = text;
    }

    function discard() {
      clearTimeout(freshnessTimer);
      image = null;
      frameStarted = -Infinity;
      viewport.replaceChildren();
    }

    function schedule(delay) {
      clearTimeout(pollTimer);
      if (watching && selection && !document.hidden && !inFlight) {
        pollTimer = setTimeout(poll, delay);
      }
    }

    async function poll() {
      if (!watching || !selection || document.hidden || inFlight) return;
      const version = run;
      const started = performance.now();
      inFlight = true;
      try {
        const result = await call(selection, "frame");
        if (version !== run) return;
        if (result?.pending === true) {
          failures = 0;
          render();
          return;
        }
        if (typeof result?.png !== "string" || !result.png || result.png.length > 5592408) {
          throw new Error("Frame unavailable");
        }
        const next = new Image();
        next.alt = "Live view of the guest desktop";
        next.draggable = false;
        next.src = "data:image/png;base64," + result.png;
        await next.decode();
        if (version !== run) return;
        if (performance.now() - started >= FRAME_AGE) throw new Error("Frame expired");
        discard();
        image = next;
        frameStarted = started;
        viewport.replaceChildren(image);
        freshnessTimer = setTimeout(() => {
          discard();
          render();
        }, FRAME_AGE - (performance.now() - started));
        failures = 0;
        render();
      } catch {
        if (version === run) {
          discard();
          failures = Math.min(failures + 1, 4);
          render();
        }
      } finally {
        inFlight = false;
        schedule(version === run && failures ? 500 * 2 ** failures : 1000);
      }
    }

    async function execute(operation, taking = false) {
      const version = run;
      message = "";
      const pending = Promise.resolve().then(operation);
      command = pending;
      render();
      try {
        await pending;
      } catch (error) {
        if (version === run) {
          message = error.message || "Desktop action failed.";
          if (taking) void release();
        }
      } finally {
        if (command === pending) command = null;
        render();
      }
    }

    function release() {
      if (cleanup) return cleanup;
      const pending = lease;
      if (!pending) return Promise.resolve();
      const previous = command;
      lease = null;
      field.value = "";
      const version = run;
      cleanup = (async () => {
        try {
          if (!pending.held && previous) await previous.catch(() => {});
          await call(pending.target, "release");
        } catch {
          if (version === run && selection === pending.target) {
            message ||= "Could not release control. It expires after 60 seconds of inactivity.";
          }
        } finally {
          cleanup = null;
          render();
        }
      })();
      render();
      return cleanup;
    }

    function stop() {
      run += 1;
      watching = false;
      clearTimeout(pollTimer);
      if (confirmation.open) confirmation.close("cancel");
      discard();
      message = "";
      failures = 0;
      const released = release();
      render();
      return released;
    }

    function input(op, args) {
      if (!canInput()) return false;
      const target = selection;
      void execute(() => call(target, op, args));
      return true;
    }

    viewport.addEventListener("click", event => {
      if (event.target !== image || !canInput()) return;
      const rect = image.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const x = Math.floor((event.clientX - rect.left) * image.naturalWidth / rect.width);
      const y = Math.floor((event.clientY - rect.top) * image.naturalHeight / rect.height);
      if (x >= 0 && y >= 0 && x < image.naturalWidth && y < image.naturalHeight) {
        viewport.focus({preventScroll: true});
        input("click", {x, y});
      }
    });

    viewport.addEventListener("keydown", event => {
      const key = chord(event);
      if (!key || !lease?.held) return;
      event.preventDefault();
      if (!event.repeat) input("key", {key});
    });

    form.addEventListener("submit", event => {
      event.preventDefault();
      if (!/^[ -~]{1,256}$/.test(field.value)) {
        message = "Enter 1 to 256 US keyboard characters.";
        render();
        return;
      }
      if (input("type", {text: field.value})) field.value = "";
    });

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) void stop();
    });
    window.addEventListener("pagehide", () => { void stop(); });

    function clear() {
      selection = null;
      return stop();
    }

    function select(project, row, scopes) {
      if (!project || !row?.id || row.mode !== "coding" || row.state !== "running"
          || row.standalone === false || !scopes?.includes("view")) {
        if (selection) void clear();
        return;
      }
      if (selection?.project !== project || selection.id !== row.id) {
        void clear();
        selection = {project, id: row.id};
      }
      selection.canControl = scopes.includes("control");
      selection.control = row.control;
      if (lease && (!selection.canControl || row.control === "busy")) {
        void release();
      } else if (lease?.held) {
        if (row.control === "mine") lease.observed = true;
        else if (lease.observed) {
          lease = null;
          field.value = "";
          message = "Control ended. Take control again to send input.";
        }
      }
      render();
    }

    render();
    return {select, clear};
  };
})();
