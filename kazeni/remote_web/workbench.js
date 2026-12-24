"use strict";

// Files, patch review, guest terminal and agent launch for Agent Studio.
// studio.js owns the connection and decides which view is open. It calls sync()
// after every update. Everything received from the worker is rendered as text.
(() => {
  const $ = id => document.getElementById(id);
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  const encoder = new TextEncoder();
  const bytes = text => encoder.encode(text).length;
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

  const FILE_LIMIT = 128 * 1024;
  const PROMPT_LIMIT = 8192;
  const WRITE_LIMIT = 4096;
  const PASTE_LIMIT = 32 * 1024;
  const LINE = 20;
  const PAD = 10;
  const TAB = 4;
  // Control, format and bidirectional characters can disguise code, so diffs spell them out.
  const HIDDEN = /[^\P{C}\t]/u;
  const HIDDEN_ALL = /([^\P{C}\t])/u;
  const HIDDEN_FILE = /[^\P{C}\t\n]/gu;

  // ---- Diff parsing ------------------------------------------------------

  function pathFrom(line) {
    const raw = line.slice(4).replace(/\t$/, "");
    if (raw === "/dev/null") return "";
    return raw.startsWith('"') ? raw.replace(/^"[ab]\//, '"') : raw.replace(/^[ab]\//, "");
  }

  // Hunk headers give exact line counts, so a removed "-- text" line is never
  // mistaken for a file header. Every input line lands in exactly one section.
  function parsePatch(patch) {
    const lines = patch.split("\n");
    if (lines.at(-1) === "") lines.pop();
    const sections = [];
    let section = null;
    let oldLeft = 0;
    let newLeft = 0;
    let oldLine = 0;
    let newLine = 0;
    const open = () => {
      section = {path: "", kind: "modified", added: 0, deleted: 0, lines: []};
      sections.push(section);
    };
    for (const text of lines) {
      const inside = oldLeft > 0 || newLeft > 0;
      if (!section || !inside && text.startsWith("diff --git ")) open();
      const row = {type: "meta", old: "", new: "", text};
      if (inside && text[0] === "+") {
        Object.assign(row, {type: "add", new: newLine++});
        newLeft -= 1;
        section.added += 1;
      } else if (inside && text[0] === "-") {
        Object.assign(row, {type: "del", old: oldLine++});
        oldLeft -= 1;
        section.deleted += 1;
      } else if (inside && text[0] !== "\\") {
        Object.assign(row, {type: "same", old: oldLine++, new: newLine++});
        oldLeft -= 1;
        newLeft -= 1;
      } else {
        const hunk = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(text);
        if (hunk) {
          row.type = "hunk";
          oldLine = Number(hunk[1]);
          oldLeft = Number(hunk[2] ?? 1);
          newLine = Number(hunk[3]);
          newLeft = Number(hunk[4] ?? 1);
        } else if (text.startsWith("--- ")) section.path ||= pathFrom(text);
        else if (text.startsWith("+++ ")) section.path = pathFrom(text) || section.path;
        else if (text.startsWith("new file mode ")) section.kind = "added";
        else if (text.startsWith("deleted file mode ")) section.kind = "deleted";
        else if (text.startsWith("diff --git ")) section.name = text.slice(11);
      }
      section.lines.push(row);
    }
    for (const item of sections) item.path ||= / b\/(.*)$/.exec(item.name || "")?.[1] || item.name || "Patch";
    return sections;
  }

  window.createStudioDiff = node => {
    const NAMES = {added: ["A", "Added"], modified: ["M", "Modified"], deleted: ["D", "Deleted"]};

    function literal(target, text) {
      if (!HIDDEN.test(text)) return void target.append(text);
      for (const part of text.split(HIDDEN_ALL)) {
        if (!part) continue;
        if (!HIDDEN.test(part)) target.append(part);
        else target.append(node("mark", part === "\r" ? "CR" : "U+" + part.codePointAt(0).toString(16).toUpperCase().padStart(4, "0"),
          "hidden-char"));
      }
    }

    function tally(added, deleted) {
      const item = node("span", "", "tally");
      item.append(node("span", "+" + added, "plus"), node("span", "−" + deleted, "minus"));
      item.setAttribute("aria-label", added + " added, " + deleted + " removed");
      item.setAttribute("role", "img");
      return item;
    }

    // Draws every line of a patch and returns the number of files. The file list is optional.
    function draw({patch, reviewed, target, list, prefix}) {
      const sections = parsePatch(patch);
      const entries = [];
      target.replaceChildren(...sections.map((section, index) => {
        const article = node("article", "", "diff");
        const heading = node("h3");
        // Only trust a reviewed row for the section at the same position with the same path.
        const row = reviewed?.length === sections.length ? reviewed[index] : null;
        const path = typeof row?.path === "string" ? row.path : section.path;
        const kind = NAMES[row?.kind] ? row.kind : section.kind;
        const added = Number.isInteger(row?.added) ? row.added : section.added;
        const deleted = Number.isInteger(row?.deleted) ? row.deleted : section.deleted;
        article.id = prefix + index;
        article.tabIndex = -1;
        literal(heading, path);
        const head = node("header");
        head.append(heading, tally(added, deleted));
        const body = node("div", "", "diff-body");
        const code = node("pre", "", "diff-code");
        const gutters = ["old", "new"].map(side => {
          const gutter = node("pre", section.lines.map(line => line[side]).join("\n"), "diff-gutter");
          gutter.setAttribute("aria-hidden", "true");
          return gutter;
        });
        let run = null;
        section.lines.forEach(line => {
          if (run?.dataset.type !== line.type) {
            run = node("span", "", "run");
            run.dataset.type = line.type;
            code.append(run);
          } else {
            run.append("\n");
          }
          // An empty block would collapse and shift the line numbers.
          literal(run, line.text || " ");
        });
        code.tabIndex = 0;
        code.setAttribute("aria-label", "Changes to " + path);
        body.append(...gutters, code);
        article.append(head, body);
        article.style.containIntrinsicSize = "auto " + (section.lines.length * 19 + 58) + "px";

        const item = node("li");
        const button = node("button", "", "patch-file");
        const badge = node("span", NAMES[kind][0], "badge");
        badge.dataset.kind = kind;
        badge.setAttribute("aria-label", NAMES[kind][1]);
        badge.setAttribute("role", "img");
        const name = node("span", "", "patch-name");
        literal(name, path);
        button.type = "button";
        button.title = path;
        button.append(badge, name, tally(added, deleted));
        button.addEventListener("click", () => {
          article.scrollIntoView({block: "start"});
          article.focus({preventScroll: true});
        });
        item.append(button);
        entries.push(item);
        return article;
      }));
      list?.replaceChildren(...entries);
      return sections.length;
    }

    return {draw, literal};
  };

  window.createStudioWorkbench = host => {
    const {send, write, ask, node, icon, setText, show} = host;
    const diffs = window.createStudioDiff(node);
    let now = null;
    let shown = "session";

    const current = context => Boolean(now && context && now.session === context.session && now.project === context.project);
    const allowed = scope => Boolean(now?.session.scopes.includes(scope));
    const wideGrant = () => Boolean(now && !now.session.task);

    // The gateway answers most refusals with one generic sentence. Say what it means here.
    function reason(error, refused) {
      if (error.uncertain) return "The connection to the worker was interrupted.";
      return [400, 403].includes(error.status) ? refused : error.message;
    }

    async function copy(text, done) {
      try {
        await navigator.clipboard.writeText(text);
        done("Copied.");
      } catch {
        done("This browser blocked copying.");
      }
    }

    // ---- Files -----------------------------------------------------------

    let files = null;
    let searchTimer = null;
    const editor = $("editor");

    const dirty = () => Boolean(files?.open && !files.open.readonly && editor.value !== files.open.saved);

    async function listFiles(context, more = false) {
      context.abort?.abort();
      const abort = context.abort = new AbortController();
      const query = $("file-search").value.trim();
      const offset = more ? context.items.length : 0;
      context.loading = true;
      context.listError = "";
      renderFiles();
      try {
        const result = await send(context.session, {op: "studio_files", project: context.project.id, query, offset},
          {signal: abort.signal});
        if (files !== context || context.abort !== abort) return;
        if (!Array.isArray(result.items) || !Number.isInteger(result.total)) throw new Error("The worker returned an invalid file list.");
        const items = result.items.filter(path => typeof path === "string" && path);
        context.items = more ? [...new Set([...context.items, ...items])] : items;
        context.total = result.total;
        context.more = offset + result.items.length < result.total && result.items.length > 0;
        context.query = query;
      } catch (error) {
        if (files !== context || context.abort !== abort) return;
        context.listError = "Files could not be listed. " + reason(error, "The worker refused the request.");
      }
      context.loading = false;
      drawList(context);
      if (more && $("file-list").children[offset]) $("file-list").children[offset].firstChild.focus();
      renderFiles();
    }

    function drawList(context) {
      $("file-list").replaceChildren(...context.items.map(path => {
        const item = node("li");
        const button = node("button", "", "file");
        const cut = path.lastIndexOf("/") + 1;
        button.type = "button";
        button.dataset.path = path;
        button.append(node("strong", path.slice(cut)));
        if (cut) button.append(node("span", path.slice(0, cut - 1), "muted"));
        button.addEventListener("click", () => openFile(path));
        item.append(button);
        return item;
      }));
    }

    async function readFile(context, path) {
      const result = await send(context.session, {op: "studio_read_file", project: context.project.id, path});
      if (typeof result.text !== "string" || result.stamp === undefined) throw new Error("The worker returned an invalid file.");
      return result;
    }

    async function openFile(path, reload = false) {
      const context = files;
      if (!context || context.opening) return;
      if (!reload && context.open?.path === path) {
        context.browsing = false;
        renderFiles();
        editor.focus();
        return;
      }
      if (dirty() && !await ask(reload ? "Reload this file?" : "Discard unsaved edits?",
        "Your edits to " + context.open.path + " are not saved on the worker.", "Discard edits")) return;
      if (files !== context || context.opening) return;
      context.opening = path;
      context.fileError = "";
      context.browsing = false;
      renderFiles();
      try {
        const result = await readFile(context, path);
        if (files !== context) return;
        loadEditor(context, path, result);
      } catch (error) {
        if (files !== context) return;
        context.fileError = "Could not open " + path + ". "
          + reason(error, "The editor opens tracked UTF-8 text files up to 128 KiB.");
      }
      context.opening = null;
      renderFiles();
      if (context.open?.path === path && shown === "files") editor.focus({preventScroll: true});
    }

    // A textarea turns every line ending into \n. Files that would not survive the trip open read-only.
    function loadEditor(context, path, {text, stamp}) {
      const crlf = text.includes("\r\n") && !/(^|[^\r])\n/.test(text);
      const plain = crlf ? text.replaceAll("\r\n", "\n") : text;
      editor.value = plain;
      const exact = !plain.includes("\r") && editor.value === plain;
      const hidden = plain.match(HIDDEN_FILE)?.length || 0;
      context.open = {path, stamp, saved: editor.value, crlf, readonly: !exact, busy: false, conflict: false, unsure: null,
        note: !exact ? "Mixed line endings. This file is read-only here."
          : hidden ? hidden + (hidden === 1 ? " hidden character" : " hidden characters") + " in this file" : ""};
      closeFind(false);
      editor.setSelectionRange(0, 0);
      editor.scrollTop = editor.scrollLeft = 0;
      drawnLines = 0;
      drawEditor();
    }

    async function save() {
      const context = files;
      const open = context?.open;
      if (!open || !allowed("edit") || open.busy || context.opening || open.conflict || open.unsure !== null || !dirty()) return;
      const sent = editor.value;
      const text = open.crlf ? sent.replaceAll("\n", "\r\n") : sent;
      if (bytes(text) > FILE_LIMIT) {
        open.note = "Not saved. Files can be up to 128 KiB.";
        return renderFiles();
      }
      if (!now.live || now.session.writing) {
        open.note = now.live ? "Another action is in progress. Save again in a moment." : "Reconnect before saving. Your edits are kept.";
        return renderFiles();
      }
      open.busy = true;
      open.note = "Saving…";
      renderFiles();
      try {
        const result = await write({op: "studio_save_file", project: context.project.id, path: open.path, text, stamp: open.stamp},
          context.project, 20000);
        open.stamp = result.stamp;
        open.saved = sent;
        open.note = "Saved";
      } catch (error) {
        if (files === context && context.open === open) await reconcile(context, open, sent, error);
      }
      open.busy = false;
      if (files === context && context.open === open) renderFiles();
    }

    // After a failed save, the file itself says whether the write arrived.
    async function reconcile(context, open, sent, failure) {
      try {
        const found = await readFile(context, open.path);
        if (files !== context || context.open !== open) return;
        const text = open.crlf ? sent.replaceAll("\n", "\r\n") : sent;
        open.unsure = null;
        if (found.text === text) {
          open.stamp = found.stamp;
          open.saved = sent;
          open.note = "Saved";
        } else if (same(found.stamp, open.stamp)) {
          open.note = "Not saved. " + (failure ? reason(failure, "The worker refused the change.") : "Save again to retry.");
        } else {
          open.conflict = true;
          open.note = "";
        }
      } catch {
        if (files !== context || context.open !== open) return;
        open.unsure = sent;
        open.note = "";
      }
    }

    function renderFiles() {
      const context = files;
      if (!context) return;
      const open = context.open;
      const changed = dirty();
      const canEdit = allowed("edit");
      $("files-view").dataset.pane = context.browsing || !open && !context.opening && !context.fileError ? "list" : "editor";
      setText("file-count", context.loading ? "Searching…" : context.listError ? ""
        : context.total === 1 ? "1 file" : context.total.toLocaleString() + " files");
      show("file-list-error", context.listError);
      $("file-retry").hidden = !context.listError;
      $("file-more").hidden = !context.more || Boolean(context.listError);
      $("file-more").disabled = context.loading;
      show("file-none", !context.loading && !context.listError && !context.items.length
        ? context.query ? "No tracked files match." : "No files can be opened in this project." : "");
      for (const button of $("file-list").querySelectorAll("button")) {
        if (button.dataset.path === open?.path) button.setAttribute("aria-current", "true");
        else button.removeAttribute("aria-current");
      }
      show("file-error", context.fileError);
      $("editor-empty").hidden = Boolean(open);
      setText("editor-empty-text", context.opening ? "Opening " + context.opening + "…" : "Choose a file to read"
        + (canEdit ? " or edit." : "."));
      $("editor-shell").hidden = !open;
      const dot = $("files-tab");
      dot.dataset.dirty = String(changed);
      $("files-dirty").hidden = !changed;
      if (!open) return;
      editor.readOnly = !canEdit || open.readonly || Boolean(context.opening);
      editor.setAttribute("aria-label", "Contents of " + open.path);
      setText("editor-path", open.path);
      $("editor-path").title = open.path;
      $("editor-save").hidden = !canEdit || open.readonly;
      $("editor-save").disabled = !changed || open.busy || !now.live || open.conflict || open.unsure !== null || Boolean(context.opening);
      setText("editor-status", context.opening ? "Opening " + context.opening + "…" : !canEdit ? "Read-only connection"
        : open.busy ? "Saving…" : open.note && !(open.note === "Saved" && changed) ? open.note : changed ? "Unsaved" : "");
      $("editor-conflict").hidden = !open.conflict && open.unsure === null;
      setText("editor-conflict-text", open.conflict
        ? "This file changed on the worker after you opened it. Your edits are still here but were not saved."
        : "The save could not be confirmed. Check the file on the worker before saving again.");
      $("editor-check").hidden = open.conflict;
      $("editor-check").disabled = open.busy;
      $("editor-reload").hidden = !open.conflict;
    }

    // ---- Editor surface --------------------------------------------------

    let drawnLines = 0;
    let match = null;
    let glyph = 0;
    const measure = document.createElement("canvas").getContext("2d");

    const width = text => {
      let column = "";
      for (const part of text.split(/(\t)/)) {
        column += part === "\t" ? " ".repeat(TAB - [...column].length % TAB) : part;
      }
      return measure.measureText(column).width;
    };

    function place(index) {
      const before = editor.value.slice(0, index);
      const start = before.lastIndexOf("\n") + 1;
      let line = 0;
      for (let at = before.indexOf("\n"); at >= 0; at = before.indexOf("\n", at + 1)) line += 1;
      return {line, start, text: before.slice(start)};
    }

    function drawEditor() {
      let lines = 1;
      for (let at = editor.value.indexOf("\n"); at >= 0; at = editor.value.indexOf("\n", at + 1)) lines += 1;
      if (lines !== drawnLines) {
        drawnLines = lines;
        $("editor-gutter").textContent = Array.from({length: lines}, (_, index) => index + 1).join("\n");
      }
      const caret = place(editor.selectionDirection === "backward" ? editor.selectionStart : editor.selectionEnd);
      setText("editor-place", "Ln " + (caret.line + 1) + ", Col " + ([...caret.text].length + 1));
      const top = -editor.scrollTop;
      $("editor-gutter").style.transform = "translateY(" + top + "px)";
      $("editor-band").style.transform = "translateY(" + (top + PAD + caret.line * LINE) + "px)";
      const mark = $("editor-mark");
      mark.hidden = !match;
      if (match) {
        const at = place(match.start);
        const left = width(at.text);
        mark.style.width = Math.max(4, width(at.text + editor.value.slice(match.start, match.end)) - left) + "px";
        mark.style.transform = "translate(" + (PAD + left - editor.scrollLeft) + "px," + (top + PAD + at.line * LINE) + "px)";
      }
    }

    function reveal(start, end) {
      editor.setSelectionRange(start, end);
      if (!glyph) {
        measure.font = getComputedStyle(editor).font;
        glyph = measure.measureText("m").width;
      }
      const at = place(start);
      const top = at.line * LINE;
      if (top < editor.scrollTop + LINE || top > editor.scrollTop + editor.clientHeight - 3 * LINE) {
        editor.scrollTop = Math.max(0, top - editor.clientHeight / 3);
      }
      const left = width(at.text);
      const right = width(at.text + editor.value.slice(start, end));
      if (left < editor.scrollLeft || right > editor.scrollLeft + editor.clientWidth - 4 * glyph) {
        editor.scrollLeft = right < editor.clientWidth - 4 * glyph ? 0 : left - editor.clientWidth / 3;
      }
      drawEditor();
    }

    function openFind() {
      if (!files?.open) return;
      $("editor-find").hidden = false;
      const picked = editor.value.slice(editor.selectionStart, editor.selectionEnd);
      if (picked && !picked.includes("\n") && picked.length <= 200) $("find-text").value = picked;
      $("find-text").focus();
      $("find-text").select();
      find(0);
    }

    function closeFind(focus = true) {
      $("editor-find").hidden = true;
      match = null;
      if (focus) {
        drawEditor();
        editor.focus({preventScroll: true});
      }
    }

    // step 0 keeps the match at the cursor while the query is being typed.
    function find(step) {
      const query = $("find-text").value;
      const text = editor.value;
      const goto = /^:(\d*)$/.exec(query);
      match = null;
      $("find-count").dataset.none = "false";
      if (!query || goto) {
        if (goto?.[1]) {
          const lines = text.split("\n");
          const line = Math.min(lines.length, Math.max(1, Number(goto[1])));
          const start = lines.slice(0, line - 1).reduce((sum, item) => sum + item.length + 1, 0);
          setText("find-count", "Line " + line);
          reveal(start, start);
        } else {
          setText("find-count", goto ? "Type a line number" : "");
          drawEditor();
        }
        return;
      }
      const pattern = new RegExp(query.replace(/[\\^$.*+?()[\]{}|/]/g, "\\$&"), "giu");
      const found = [...text.matchAll(pattern)].map(item => [item.index, item.index + item[0].length]);
      if (!found.length) {
        setText("find-count", "No matches");
        $("find-count").dataset.none = "true";
        return drawEditor();
      }
      let index;
      if (step < 0) {
        index = found.findLastIndex(([start]) => start < editor.selectionStart);
        if (index < 0) index = found.length - 1;
      } else {
        const from = step ? Math.max(editor.selectionStart + 1, editor.selectionEnd) : editor.selectionStart;
        index = Math.max(0, found.findIndex(([start]) => start >= from));
      }
      match = {start: found[index][0], end: found[index][1]};
      setText("find-count", (index + 1) + " of " + found.length);
      reveal(match.start, match.end);
    }

    // execCommand keeps the browser's own undo history. setRangeText is the fallback.
    function insert(text) {
      if (!document.execCommand("insertText", false, text)) {
        editor.setRangeText(text, editor.selectionStart, editor.selectionEnd, "end");
        editor.dispatchEvent(new Event("input"));
      }
    }

    const indentUnit = () => /^\t/m.test(editor.value) ? "\t" : /^ {2}\S/m.test(editor.value) ? "  " : "    ";
    let releaseTab = false;

    function indent(outdent) {
      const {selectionStart: from, selectionEnd: to, value} = editor;
      const unit = indentUnit();
      if (!outdent && !value.slice(from, to).includes("\n")) return insert(unit);
      const start = value.lastIndexOf("\n", from - 1) + 1;
      const last = to > from && value[to - 1] === "\n" ? to - 1 : to;
      const stop = value.indexOf("\n", last);
      const end = stop < 0 ? value.length : stop;
      const block = value.slice(start, end);
      const next = block.split("\n").map(line => outdent
        ? line.replace(unit === "\t" ? /^(\t| {1,4})/ : new RegExp("^(\\t| {1," + unit.length + "})"), "")
        : line && unit + line).join("\n");
      if (next === block) return;
      editor.setSelectionRange(start, end);
      insert(next);
      if (from === to) {
        const caret = Math.max(start, from + next.length - block.length);
        editor.setSelectionRange(caret, caret);
      } else {
        editor.setSelectionRange(start, start + next.length);
      }
    }

    editor.addEventListener("keydown", event => {
      if (event.isComposing) return;
      const plain = !event.ctrlKey && !event.metaKey && !event.altKey;
      if (event.key === "Escape") {
        releaseTab = true;
        if (!$("editor-find").hidden) closeFind();
        return;
      }
      if (event.key === "Tab" && plain && !editor.readOnly && !releaseTab) {
        event.preventDefault();
        indent(event.shiftKey);
      } else if (event.key === "Enter" && plain && !event.shiftKey && !editor.readOnly) {
        const at = place(editor.selectionStart);
        const lead = /^[ \t]*/.exec(at.text)[0];
        if (lead) {
          event.preventDefault();
          insert("\n" + lead);
        }
      }
      if (event.key !== "Shift") releaseTab = false;
    });
    editor.addEventListener("blur", () => { releaseTab = false; });
    editor.addEventListener("input", () => {
      if (!files?.open) return;
      if (files.open.note && !files.open.busy) files.open.note = "";
      match = null;
      if (!$("editor-find").hidden) setText("find-count", "");
      drawEditor();
      renderFiles();
    });
    editor.addEventListener("scroll", drawEditor, {passive: true});
    document.addEventListener("selectionchange", () => {
      if (document.activeElement === editor && files?.open) drawEditor();
    });
    $("editor-save").addEventListener("click", save);
    $("editor-find-open").addEventListener("click", openFind);
    $("find-text").addEventListener("input", () => find(0));
    $("find-next").addEventListener("click", () => find(1));
    $("find-previous").addEventListener("click", () => find(-1));
    $("find-close").addEventListener("click", () => closeFind());
    $("find-text").addEventListener("keydown", event => {
      if (event.isComposing) return;
      if (event.key === "Enter") {
        event.preventDefault();
        if (/^:\d+$/.test($("find-text").value)) closeFind();
        else find(event.shiftKey ? -1 : 1);
      } else if (event.key === "Escape") {
        event.preventDefault();
        closeFind();
      }
    });
    $("editor-copy").addEventListener("click", () => {
      const open = files?.open;
      if (open) void copy(editor.value, text => {
        open.note = text;
        renderFiles();
      });
    });
    $("editor-reload").addEventListener("click", () => { if (files?.open) void openFile(files.open.path, true); });
    $("editor-check").addEventListener("click", async () => {
      const context = files;
      const open = context?.open;
      if (!open || open.busy || open.unsure === null) return;
      open.busy = true;
      renderFiles();
      await reconcile(context, open, open.unsure, null);
      open.busy = false;
      if (files === context) renderFiles();
    });
    $("editor-back").addEventListener("click", () => {
      if (!files) return;
      files.browsing = true;
      files.fileError = "";
      renderFiles();
      ($("file-list").querySelector("[aria-current]") || $("file-search")).focus();
    });
    $("file-search").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { if (files) void listFiles(files); }, 180);
    });
    $("file-more").addEventListener("click", () => { if (files) void listFiles(files, true); });
    $("file-retry").addEventListener("click", () => { if (files) void listFiles(files); });
    $("file-search").addEventListener("keydown", event => {
      if (event.isComposing) return;
      const first = $("file-list").querySelector("button");
      if (event.key === "ArrowDown" && first) {
        event.preventDefault();
        first.focus();
      } else if (event.key === "Enter" && first && !files.loading && files.query === $("file-search").value.trim()) {
        event.preventDefault();
        first.click();
      }
    });
    $("file-list").addEventListener("keydown", event => {
      const row = event.target.closest("li");
      if (!row || !["ArrowDown", "ArrowUp"].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === "ArrowDown" ? row.nextElementSibling : row.previousElementSibling;
      if (next) next.firstChild.focus();
      else if (event.key === "ArrowUp") $("file-search").focus();
    });

    function clearFiles() {
      clearTimeout(searchTimer);
      files?.abort?.abort();
      files = null;
      match = null;
      editor.value = "";
      drawnLines = 0;
      $("editor-gutter").textContent = "";
      $("editor-find").hidden = true;
      $("find-text").value = "";
      $("file-search").value = "";
      $("file-list").replaceChildren();
      setText("editor-path", "");
      $("editor-path").title = "";
      editor.removeAttribute("aria-label");
      show("file-error", "");
      $("editor-shell").hidden = true;
      $("files-dirty").hidden = true;
      $("files-tab").dataset.dirty = "false";
    }

    // ---- Changes ---------------------------------------------------------

    let changes = null;
    let drawnPatch = null;

    async function loadPatch() {
      const context = changes = {session: now.session, project: now.project, task: now.row.id, patch: null, commit: "",
        sha256: "", review: null, busy: true, error: "", note: "", tone: "", applied: false};
      renderChanges();
      try {
        const result = await send(context.session, {op: "studio_patch", project: context.project.id, task: context.task},
          {timeout: 30000});
        if (changes !== context) return;
        if (typeof result.patch !== "string") throw new Error("The worker returned an invalid patch.");
        Object.assign(context, {patch: result.patch, commit: String(result.commit || ""), sha256: String(result.sha256 || "")});
      } catch (error) {
        if (changes !== context) return;
        context.error = "The changes could not be loaded. " + reason(error, "This session may not have an exported patch.");
      }
      context.busy = false;
      renderChanges();
    }

    async function reviewPatch() {
      const context = changes;
      if (!context || context.busy || context.applied || !now.live) return;
      context.busy = true;
      context.note = "Checking the patch against the checkout…";
      context.tone = "";
      renderChanges();
      try {
        const result = await send(context.session, {op: "studio_review_patch", project: context.project.id, task: context.task},
          {timeout: 45000});
        if (changes !== context) return;
        if (typeof result.token !== "string" || !result.token || typeof result.patch !== "string" || !Array.isArray(result.files)) {
          throw new Error("The worker returned an invalid review.");
        }
        context.note = result.patch === context.patch ? "" : "The export changed since you opened it. This is the current version.";
        context.review = {token: result.token, files: result.files, seen: now.commit};
        context.patch = result.patch;
        if (result.commit) context.commit = String(result.commit);
        $("patch-scroller").scrollTop = 0;
      } catch (error) {
        if (changes !== context) return;
        context.note = "This patch cannot be applied now. "
          + reason(error, "The checkout must be clean and at the commit this session started from.");
        context.tone = "red";
      }
      context.busy = false;
      renderChanges();
      if (context.review && shown === "changes") $("patch-apply").focus();
    }

    const patchMoved = context => Boolean(context.review && now.commit !== context.commit && now.commit !== context.review.seen);

    async function applyPatch() {
      const context = changes;
      const review = context?.review;
      if (!review || context.busy || !now.live || patchMoved(context)) return;
      const count = review.files.length;
      const extra = files?.open && dirty() ? " Your unsaved edits to " + files.open.path + " stay in this browser." : "";
      if (!await ask("Apply this patch?", (count === 1 ? "1 file" : count + " files") + " will change in the " + context.project.name
        + " checkout on the worker. Nothing is staged or committed." + extra, "Apply patch")) return;
      if (changes !== context || context.review !== review || context.busy || patchMoved(context)) return;
      context.busy = true;
      context.note = "Applying…";
      context.tone = "";
      renderChanges();
      try {
        const result = await write({op: "studio_apply_patch", project: context.project.id, task: context.task, reviewed: review.token},
          context.project, 45000);
        if (result.applied !== true) throw new Error("The worker did not confirm the change.");
        context.applied = true;
        context.note = "Applied to the checkout. The changes are not staged or committed.";
        context.tone = "mint";
        if (files && current(files) && files.open && !dirty()) void openFile(files.open.path, true);
      } catch (error) {
        context.note = error.uncertain ? "The worker did not confirm the patch. Check the checkout before reviewing again."
          : "The patch was not applied. " + reason(error, "The checkout or the export changed. Review it again.");
        context.tone = "red";
      }
      context.review = null;
      context.busy = false;
      if (changes === context) renderChanges();
    }

    function drawPatch(context) {
      const count = diffs.draw({patch: context.patch, reviewed: context.review?.files, target: $("patch-diff"), list: $("patch-files"),
        prefix: "diff-"});
      setText("patch-count", count === 1 ? "1 changed file" : count + " changed files");
    }

    function renderChanges() {
      const context = changes;
      if (!context) return;
      const loaded = context.patch !== null;
      const empty = loaded && !context.patch.trim();
      const canApply = allowed("review") && allowed("apply") && wideGrant();
      const moved = patchMoved(context);
      const elsewhere = loaded && !context.review && now.commit && context.commit && now.commit !== context.commit;
      $("patch-body").hidden = !loaded || empty;
      const drawn = loaded && !empty ? context.patch + "\0" + (context.review?.token || "") : null;
      if (drawn !== drawnPatch) {
        drawnPatch = drawn;
        if (drawn === null) {
          $("patch-diff").replaceChildren();
          $("patch-files").replaceChildren();
        } else {
          drawPatch(context);
        }
      }
      setText("patch-title", context.applied ? "Applied changes" : context.review ? "Review before applying" : "Session changes");
      setText("patch-meta", loaded ? "From commit " + context.commit.slice(0, 12) : "");
      $("patch-meta").title = context.commit;
      $("patch-hashes").hidden = !loaded || empty;
      setText("patch-commit", context.commit);
      setText("patch-sha", context.sha256);
      $("patch-sha-row").hidden = !context.sha256 || Boolean(context.review);
      const state = context.error || (!loaded ? "Loading the changes…" : empty ? "This session made no changes." : "");
      show("patch-state", state);
      $("patch-retry").hidden = !context.error;
      const message = moved ? "The project moved to another commit while you were reviewing. Review the patch again."
        : context.note || (canApply && !empty && !context.applied && elsewhere
          ? "The project is now at " + now.commit.slice(0, 12) + ". This patch only applies at the commit it came from."
          : context.review ? "Read the exact patch below, then apply it to the checkout." : "");
      show("patch-note", message);
      $("patch-note").dataset.tone = moved ? "peach" : context.tone || (context.review ? "peach" : "");
      const usable = canApply && loaded && !empty && !context.applied;
      $("patch-review").hidden = !usable || Boolean(context.review && !moved);
      $("patch-review").disabled = context.busy || !now.live || elsewhere || moved && now.commit !== context.commit;
      $("patch-apply").hidden = !usable || !context.review || moved;
      $("patch-apply").disabled = context.busy || !now.live || now.session.writing;
      $("changes-view").setAttribute("aria-busy", String(context.busy));
    }

    $("patch-review").addEventListener("click", reviewPatch);
    $("patch-apply").addEventListener("click", applyPatch);
    $("patch-retry").addEventListener("click", () => { if (changes && !changes.busy) void loadPatch(); });

    function clearChanges() {
      changes = null;
      drawnPatch = null;
      $("patch-diff").replaceChildren();
      $("patch-files").replaceChildren();
      for (const id of ["patch-meta", "patch-commit", "patch-sha", "patch-count"]) setText(id, "");
      $("patch-meta").title = "";
      show("patch-note", "");
    }

    // ---- Terminal --------------------------------------------------------

    let terminal = null;
    let closing = null;
    const keysIn = $("terminal-input");
    const screen = $("terminal-screen");

    const call = (term, action, data = "", options = {}) => send(term.session,
      {op: "studio_terminal", project: term.project.id, task: term.task, action, handle: term.handle, data}, options);

    async function openTerminal() {
      const term = terminal = {session: now.session, project: now.project, task: now.row.id, handle: "", queue: "", timer: null,
        busy: true, ended: false, failures: 0, delay: 120, screen: "", message: "Opening a shell…", left: false};
      setControl(false);
      screen.textContent = "";
      renderTerminal();
      try {
        const reply = await call(term, "open", "", {timeout: 20000});
        if (typeof reply.handle !== "string" || !reply.handle) throw new Error("The worker did not open a shell.");
        term.handle = reply.handle;
        term.busy = false;
        if (term.left) return;
        accept(term, reply);
        if (shown === "terminal" && !document.querySelector("dialog[open]")) keysIn.focus({preventScroll: true});
      } catch (error) {
        term.busy = false;
        if (terminal !== term) return;
        finish(term, "The shell did not open. " + reason(error, "The guest must be running, and nobody can be controlling its desktop."));
      }
    }

    function accept(term, reply) {
      const text = typeof reply.screen === "string" ? reply.screen : "";
      term.failures = 0;
      term.message = "";
      term.delay = text === term.screen ? Math.min(1000, term.delay * 1.4) : 120;
      term.screen = text;
      term.cursor = reply.cursor;
      term.application = reply.application === true;
      if (reply.running === false) {
        term.handle = "";
        return finish(term, "The shell exited.");
      }
      schedule(term, term.queue ? 0 : document.hidden ? 10000 : term.delay);
      renderTerminal();
    }

    function finish(term, message) {
      clearTimeout(term.timer);
      Object.assign(term, {ended: true, queue: "", message});
      renderTerminal();
      if (document.activeElement === keysIn) $("terminal-open").focus();
    }

    function schedule(term, delay) {
      clearTimeout(term.timer);
      if (terminal === term && !term.ended) term.timer = setTimeout(() => void pump(term), delay);
    }

    // One request at a time keeps keystrokes in order. Input that may have arrived is never sent twice.
    async function pump(term) {
      if (terminal !== term || term.busy || term.ended || !term.handle) return;
      clearTimeout(term.timer);
      let data = term.queue;
      if (bytes(data) > WRITE_LIMIT) {
        let size = 0;
        let end = 0;
        for (const char of data) {
          size += bytes(char);
          if (size > WRITE_LIMIT) break;
          end += char.length;
        }
        data = data.slice(0, end);
      }
      term.queue = term.queue.slice(data.length);
      term.busy = true;
      try {
        const reply = await call(term, data ? "write" : "poll", data);
        term.busy = false;
        if (terminal !== term) return;
        if (data) term.delay = 60;
        accept(term, reply);
      } catch (error) {
        term.busy = false;
        if (terminal !== term) return;
        term.failures += 1;
        if (data) term.queue = "";
        if (error.status === 403 || error.status >= 400 && error.status < 500 && term.failures >= 3) {
          term.handle = error.status === 403 ? "" : term.handle;
          drop(term);
          return finish(term, "This shell has closed.");
        }
        term.message = data ? "Connection interrupted. Your last keys may not have arrived." : "Connection interrupted. Retrying…";
        schedule(term, Math.min(15000, 500 * 2 ** term.failures));
        renderTerminal();
      }
    }

    // Close a shell nobody is watching. The worker also expires it after a minute without a request.
    async function drop(term, options = {}) {
      if (!term.handle) return;
      const handle = term.handle;
      await call({...term, handle}, "close", "", options).catch(() => {});
      term.handle = "";
    }

    function closeTerminal(options) {
      const term = terminal;
      if (!term) return closing || Promise.resolve();
      terminal = null;
      term.left = true;
      term.queue = "";
      clearTimeout(term.timer);
      screen.textContent = "";
      keysIn.value = "";
      setControl(false);
      const work = (async () => {
        for (let wait = 0; term.busy && !term.handle && wait < 100; wait += 1) await new Promise(resolve => setTimeout(resolve, 50));
        await drop(term, options);
      })();
      const pending = closing = Promise.race([work, new Promise(resolve => setTimeout(resolve, 6000))]).then(() => {
        if (closing !== pending) return;
        closing = null;
        host.render();
      });
      return pending;
    }

    function type(text) {
      const term = terminal;
      if (!term || term.ended || !term.handle || !text) return;
      term.queue += text;
      if (!term.busy) void pump(term);
    }

    const controlByte = char => /^[a-z]$/i.test(char) ? String.fromCharCode(char.toUpperCase().charCodeAt(0) - 64)
      : {" ": "\0", "@": "\0", "[": "\x1b", "\\": "\x1c", "]": "\x1d", "^": "\x1e", "_": "\x1f", "?": "\x7f"}[char] ?? "";

    let holdControl = false;
    function setControl(on) {
      holdControl = on;
      $("terminal-ctrl").setAttribute("aria-pressed", String(on));
    }

    const CURSOR = {ArrowUp: "A", ArrowDown: "B", ArrowRight: "C", ArrowLeft: "D", Home: "H", End: "F"};
    const EDIT = {Insert: 2, Delete: 3, PageUp: 5, PageDown: 6, F5: 15, F6: 17, F7: 18, F8: 19, F9: 20, F10: 21, F11: 23, F12: 24};
    const SINGLE = {Enter: "\r", Backspace: "\x7f", Escape: "\x1b", Tab: "\t"};

    function sequence(event) {
      const {key, shiftKey: shift, altKey: alt} = event;
      const ctrl = event.ctrlKey || holdControl;
      const modifier = 1 + shift + 2 * alt + 4 * ctrl;
      if (key === "Tab" && shift) return "\x1b[Z";
      if (CURSOR[key]) return modifier === 1 ? (terminal?.application ? "\x1bO" : "\x1b[") + CURSOR[key] : "\x1b[1;" + modifier + CURSOR[key];
      if (EDIT[key]) return "\x1b[" + EDIT[key] + (modifier === 1 ? "" : ";" + modifier) + "~";
      if (/^F[1-4]$/.test(key)) {
        const suffix = "PQRS"[key[1] - 1];
        return modifier === 1 ? "\x1bO" + suffix : "\x1b[1;" + modifier + suffix;
      }
      if (SINGLE[key]) return (alt ? "\x1b" : "") + (key === "Backspace" && ctrl ? "\b" : SINGLE[key]);
      if (event.getModifierState("AltGraph") || key.length !== 1) return "";
      if (ctrl) return (alt ? "\x1b" : "") + controlByte(key);
      return alt && !mac ? "\x1b" + key : "";
    }

    keysIn.addEventListener("keydown", event => {
      if (event.isComposing || event.keyCode === 229 || event.metaKey) return;
      if (event.key === "Escape" && event.shiftKey) {
        event.preventDefault();
        event.stopPropagation();
        $("terminal-close").focus();
        return;
      }
      const key = event.key.toLowerCase();
      // Leave the browser's own paste shortcuts to the paste event.
      if (event.ctrlKey && key === "v" && (event.shiftKey || !mac) || event.shiftKey && key === "insert") return;
      if (event.ctrlKey && event.shiftKey && key === "c") return;
      const data = sequence(event);
      if (!data) return;
      event.preventDefault();
      event.stopPropagation();
      setControl(false);
      type(data);
    });

    function typed() {
      let text = keysIn.value.replace(/\r\n?|\n/g, "\r");
      keysIn.value = "";
      if (holdControl && text) {
        const [first] = text;
        text = controlByte(first) + text.slice(first.length);
        setControl(false);
      }
      type(text);
    }
    keysIn.addEventListener("input", event => { if (!event.isComposing) typed(); });
    keysIn.addEventListener("compositionend", () => setTimeout(typed));
    keysIn.addEventListener("beforeinput", event => {
      // Touch keyboards report Backspace here rather than as a key.
      if (event.inputType === "deleteContentBackward" && !keysIn.value) {
        event.preventDefault();
        type("\x7f");
      }
    });

    async function paste(raw) {
      const term = terminal;
      if (!term || term.ended || !term.handle) return;
      const text = raw.replace(/\r\n?/g, "\n").replace(/[^\P{Cc}\n\t]/gu, "");
      if (!text) return;
      if (bytes(text) > PASTE_LIMIT) {
        term.message = "Paste up to 32 KiB at a time.";
        return renderTerminal();
      }
      const breaks = text.split("\n").length - 1;
      if (breaks && !await ask("Paste " + (breaks + 1) + " lines?", "Each line break presses Enter in the guest shell.", "Paste")) return;
      if (terminal !== term) return;
      type(text.replaceAll("\n", "\r"));
      keysIn.focus({preventScroll: true});
    }
    keysIn.addEventListener("paste", event => {
      event.preventDefault();
      void paste(event.clipboardData?.getData("text/plain") || "");
    });
    $("terminal-paste").addEventListener("click", async () => {
      const term = terminal;
      try {
        await paste(await navigator.clipboard.readText());
      } catch {
        if (terminal !== term || !term) return;
        term.message = "This browser blocked clipboard access. Focus the terminal and press " + (mac ? "⌘V" : "Ctrl+V") + ".";
        renderTerminal();
      }
    });
    $("terminal-ctrl").addEventListener("click", () => {
      setControl(!holdControl);
      keysIn.focus({preventScroll: true});
    });
    const BUTTONS = {esc: "\x1b", tab: "\t", interrupt: "\x03", eof: "\x04", up: "\x1b[A", down: "\x1b[B", left: "\x1b[D", right: "\x1b[C"};
    for (const button of document.querySelectorAll("#terminal-keys [data-key]")) {
      // Keep the touch keyboard open while tapping these.
      button.addEventListener("pointerdown", event => event.preventDefault());
      button.addEventListener("click", () => {
        const key = BUTTONS[button.dataset.key];
        type(terminal?.application ? key.replace("\x1b[", "\x1bO") : key);
      });
    }
    $("terminal-frame").addEventListener("click", event => {
      if (event.target.closest("button") || !getSelection().isCollapsed) return;
      keysIn.focus({preventScroll: true});
    });
    document.addEventListener("selectionchange", () => { if (terminal && getSelection().isCollapsed) drawScreen(); });
    $("terminal-open").addEventListener("click", () => {
      if (!now || shown !== "terminal" || closing || terminal && !terminal.ended || !now.row) return;
      void openTerminal();
    });
    $("terminal-close").addEventListener("click", () => host.view("session"));
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && terminal && !terminal.busy) void pump(terminal);
    });
    window.addEventListener("pagehide", () => { void closeTerminal({keepalive: true}); });

    // Redrawing would drop a selection someone is about to copy.
    function drawScreen() {
      const selection = getSelection();
      if (!selection.isCollapsed && screen.contains(selection.anchorNode)) return;
      if (terminal && screen.textContent !== terminal.screen) screen.textContent = terminal.screen;
      const cursor = !terminal?.ended && terminal?.cursor;
      screen.classList.toggle("has-cursor", Boolean(cursor));
      if (cursor) {
        screen.style.setProperty("--column", cursor.x);
        screen.style.setProperty("--row", cursor.y);
      }
    }

    function renderTerminal() {
      const term = terminal;
      drawScreen();
      const ready = Boolean(term?.handle && !term.ended);
      setText("terminal-status", !term ? (closing ? "Closing the previous shell…" : now?.releasing ? "Releasing the desktop…" : "")
        : term.message || "Connected");
      $("terminal-status").dataset.tone = !term || !term.message ? "mint" : term.ended || term.failures ? "peach" : "";
      $("terminal-frame").dataset.ended = String(Boolean(term?.ended));
      $("terminal-open").hidden = !term?.ended;
      keysIn.disabled = !ready;
      for (const button of $("terminal-keys").querySelectorAll("button")) button.disabled = !ready;
    }

    // ---- New agent -------------------------------------------------------

    const PROVIDERS = {local: "Local model on the worker", openai: "OpenAI", anthropic: "Anthropic"};
    const agentDrafts = new Map();
    const dialog = $("agent");
    const fields = $("agent-form").elements;
    let launch = null;

    function openAgent() {
      if (!now?.live || !allowed("agent") || !wideGrant() || document.querySelector("dialog[open]")) return;
      const draft = agentDrafts.get(now.project.id) || {title: "", prompt: "", turns: "16", minutes: "30"};
      launch = {session: now.session, project: now.project, plan: null, busy: "", error: ""};
      fields.title.value = draft.title;
      fields.prompt.value = draft.prompt;
      fields.turns.value = draft.turns;
      fields.minutes.value = draft.minutes;
      setText("agent-project", "In " + now.project.name);
      dialog.showModal();
      renderAgent();
      fields.prompt.focus();
    }

    const agentValues = () => ({prompt: fields.prompt.value, title: fields.title.value.trim(),
      turns: Number(fields.turns.value), minutes: Number(fields.minutes.value)});

    const agentMoved = () => Boolean(launch?.plan && now.commit !== launch.plan.commit && now.commit !== launch.plan.seen);

    async function planAgent() {
      const context = launch;
      if (!context || context.busy) return;
      const values = agentValues();
      context.plan = null;
      context.error = "";
      context.busy = "plan";
      renderAgent();
      try {
        const result = await send(context.session, {op: "studio_plan_agent", project: context.project.id, ...values}, {timeout: 20000});
        if (launch !== context) return;
        if (typeof result.token !== "string" || !result.token || typeof result.commit !== "string") {
          throw new Error("The worker returned an invalid launch plan.");
        }
        context.plan = {values, commit: result.commit, model: String(result.model || ""),
          provider: Object.hasOwn(PROVIDERS, result.provider) ? result.provider : context.session.provider,
          token: result.token, seen: now.commit};
      } catch (error) {
        if (launch !== context) return;
        context.error = reason(error, "The worker refused this launch. Check the task and limits.");
      }
      context.busy = "";
      renderAgent();
      if (context.plan) $("agent-launch").focus();
    }

    async function launchAgent() {
      const context = launch;
      const plan = context?.plan;
      if (!plan || context.busy || agentMoved() || !now.live || now.project.uncertain) return;
      context.busy = "launch";
      context.error = "";
      renderAgent();
      try {
        const result = await write({op: "studio_create_agent", project: context.project.id, ...plan.values, reviewed: plan.token},
          context.project, 45000);
        if (typeof result.id !== "string" || !result.id) throw new Error("The worker did not return a session. Check the session list.");
        agentDrafts.delete(context.project.id);
        if (launch === context) dialog.close();
        if (current(context)) host.launched(context.project, result.id);
        return;
      } catch (error) {
        if (launch !== context) return;
        context.plan = null;
        context.error = error.uncertain ? "The launch could not be confirmed. Check the session list before trying again."
          : "The agent did not start. " + reason(error, "The project may have moved, or no guest is free. Review the launch again.");
      }
      context.busy = "";
      renderAgent();
    }

    function renderAgent() {
      if (!launch || !dialog.open || !current(launch)) return;
      const {plan, busy, error} = launch;
      const step = plan ? "review" : "edit";
      const size = bytes(fields.prompt.value);
      const moved = agentMoved();
      $("agent-edit").hidden = Boolean(plan);
      $("agent-check").hidden = !plan;
      $("agent-edit").disabled = Boolean(busy);
      dialog.dataset.step = step;
      setText("agent-title", plan ? "Review this launch" : "New agent");
      const provider = plan ? plan.provider : now.session.provider;
      const model = now.session.model || "the worker’s model";
      const hosted = ["openai", "anthropic"].includes(provider);
      show("agent-model", plan ? "" : hosted ? "Runs " + model + " through " + PROVIDERS[provider] + "."
        : provider ? "Runs " + model + " locally on the worker." : "Runs " + model + ". The worker did not report its provider.");
      show("agent-hosted", hosted ? "Each turn is billed to the worker owner’s " + PROVIDERS[provider] + " account. The task, and any project files and command output the agent reads, are sent to "
        + PROVIDERS[provider] + "." : "");
      setText("agent-count", size.toLocaleString() + " / 8,192 bytes");
      $("agent-count").hidden = size < PROMPT_LIMIT * 0.8;
      $("agent-count").dataset.over = String(size > PROMPT_LIMIT);
      show("agent-error", error || (moved ? "The project moved to " + now.commit.slice(0, 12) + ". Review the launch again." : ""));
      const valid = fields.prompt.value.trim() && size <= PROMPT_LIMIT && $("agent-form").checkValidity();
      $("agent-review").hidden = Boolean(plan) && !moved;
      $("agent-review").disabled = !valid || Boolean(busy) || !now.live;
      setText("agent-review", busy === "plan" ? "Preparing…" : plan ? "Review again" : "Review launch");
      $("agent-launch").hidden = !plan || moved;
      $("agent-launch").disabled = Boolean(busy) || !now.live || now.session.writing || Boolean(now.project.uncertain);
      setText("agent-launch", busy === "launch" ? "Launching…" : "Launch agent");
      setText("agent-back", plan ? "Edit" : "Go back");
      $("agent-back").disabled = busy === "launch";
      if (plan) {
        setText("agent-plan-title", plan.values.title || "Untitled");
        setText("agent-plan-model", plan.model || "Not reported");
        setText("agent-plan-provider", PROVIDERS[plan.provider] || "Not reported");
        setText("agent-plan-commit", plan.commit);
        setText("agent-plan-limits", (plan.values.turns === 1 ? "1 turn" : plan.values.turns + " turns") + ", "
          + (plan.values.minutes === 1 ? "1 minute" : plan.values.minutes + " minutes"));
        setText("agent-plan-prompt", plan.values.prompt);
      }
    }

    $("agent-form").addEventListener("input", () => {
      if (!launch) return;
      const draft = {title: fields.title.value, prompt: fields.prompt.value, turns: fields.turns.value, minutes: fields.minutes.value};
      if (draft.prompt.trim() || draft.title.trim()) agentDrafts.set(launch.project.id, draft);
      else agentDrafts.delete(launch.project.id);
      launch.error = "";
      renderAgent();
    });
    $("agent-form").addEventListener("submit", event => {
      event.preventDefault();
      if (!launch?.plan && !$("agent-review").disabled) void planAgent();
    });
    fields.prompt.addEventListener("keydown", event => {
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && !event.isComposing && !event.repeat) {
        event.preventDefault();
        if (!$("agent-review").disabled) void planAgent();
      }
    });
    $("agent-review").addEventListener("click", event => {
      if (!launch?.plan) return;
      event.preventDefault();
      void planAgent();
    });
    $("agent-launch").addEventListener("click", launchAgent);
    $("agent-back").addEventListener("click", () => {
      if (!launch?.plan) return dialog.close();
      launch.plan = null;
      launch.error = "";
      renderAgent();
      fields.prompt.focus();
    });
    dialog.addEventListener("cancel", event => { if (launch?.busy === "launch") event.preventDefault(); });
    dialog.addEventListener("close", () => {
      launch = null;
      $("agent-form").reset();
      for (const id of ["agent-plan-title", "agent-plan-provider", "agent-plan-model", "agent-plan-commit", "agent-plan-limits", "agent-plan-prompt"]) setText(id, "");
    });

    // ---- Shortcuts and lifecycle -----------------------------------------

    document.addEventListener("keydown", event => {
      if (!now || event.isComposing || event.altKey || event.shiftKey || !(mac ? event.metaKey : event.ctrlKey)
          || document.querySelector("dialog[open]") || $("desktop-root").contains(event.target)
          || $("terminal-view").contains(event.target)) return;
      const key = event.key.toLowerCase();
      if (key === "p" && allowed("files") && wideGrant()) {
        event.preventDefault();
        host.view("files");
        if (files) files.browsing = true;
        renderFiles();
        $("file-search").focus();
        $("file-search").select();
      } else if (shown === "files" && files?.open && key === "s") {
        event.preventDefault();
        if (!event.repeat) void save();
      } else if (shown === "files" && files?.open && key === "f") {
        event.preventDefault();
        openFind();
      }
    });
    $("editor-save").title = mac ? "⌘S" : "Ctrl+S";
    $("editor-find-open").title = mac ? "⌘F" : "Ctrl+F";

    function leaveTask() {
      void closeTerminal();
      clearChanges();
    }

    return {
      // state: {session, project, row, view, live, commit, releasing}
      sync(state) {
        const entered = state.view !== shown;
        now = state;
        shown = state.view;
        if (shown !== "terminal" && terminal) void closeTerminal();
        if (shown === "files") {
          if (!files) {
            files = {session: now.session, project: now.project, items: [], total: 0, query: "", loading: false, more: false,
              listError: "", fileError: "", abort: null, open: null, opening: null, browsing: true};
            void listFiles(files);
          } else if (entered && !files.loading) {
            void listFiles(files);
          }
        } else if (shown === "changes") {
          if (changes?.task !== now.row.id) void loadPatch();
        } else if (shown === "terminal") {
          if (!terminal && !closing && !now.releasing) void openTerminal();
        }
        if (files) renderFiles();
        if (entered && shown === "files" && files.open) drawEditor();
        if (changes) renderChanges();
        if (shown === "terminal") renderTerminal();
        renderAgent();
      },
      views(row, scopes, task) {
        const has = scope => scopes.includes(scope);
        const coding = row?.mode === "coding";
        return {
          terminal: Boolean(coding && row.terminal === true && row.state === "running" && has("terminal")),
          changes: Boolean(coding && row.state === "closed" && row.outcome === "success" && has("review")),
          files: has("files") && !task,
        };
      },
      unsaved: () => ({file: dirty() ? files.open.path : null, drafts: [...agentDrafts.values()].filter(item => item.prompt.trim()).length,
        shell: Boolean(terminal && !terminal.ended)}),
      closing: () => closing,
      closeTerminal,
      openAgent,
      leaveTask,
      leaveProject() {
        leaveTask();
        clearFiles();
        if (dialog.open) dialog.close();
      },
      // Forget everything held for a connection that has ended.
      clear() {
        this.leaveProject();
        agentDrafts.clear();
        now = null;
        shown = "session";
      },
    };
  };
})();
