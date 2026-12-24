// Optional Chromium integration for the private gateway. See docs/remote-studio.md.
const assert = require("node:assert/strict");
const http = require("node:http");
const { chromium } = require("playwright-core");
const config = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const origin = "https://" + config.host;

// Substitute only the Serve hop. Chromium exercises the real assets, CSP and API.
async function forward(request) {
  const incoming = await request.allHeaders();
  return new Promise((resolve, reject) => {
    const url = new URL(request.url());
    assert.equal(url.origin, origin);
    const headers = { host: config.host, "Tailscale-User-Login": config.login };
    for (const name of ["content-type", "origin", "authorization", "cookie"]) {
      if (incoming[name]) headers[name] = incoming[name];
    }
    const body = request.postDataBuffer();
    if (body) headers["content-length"] = body.length;
    const req = http.request({ socketPath: config.socket, method: request.method(),
      path: url.pathname, headers, agent: false }, res => {
      const chunks = [];
      res.on("data", chunk => chunks.push(chunk));
      res.on("error", reject);
      res.on("end", () => {
        delete res.headers.connection;
        if (res.headers["set-cookie"]) res.headers["set-cookie"] = res.headers["set-cookie"][0];
        resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks) });
      });
    });
    req.on("error", reject);
    req.end(body);
  });
}

async function development(page, capture) {
  function response(op) {
    return page.waitForResponse(res => res.url() === origin + "/api" && res.request().postDataJSON().op === op);
  }
  async function submit(op, selector) {
    const [reply] = await Promise.all([response(op), page.click(selector)]);
    assert.equal(reply.status(), 200, op);
    return reply.json();
  }
  if (config.mode === "backlog") {
    await page.click("#objectives-button");
    await page.waitForSelector("#budget-amount:visible");
    await page.waitForFunction(() => document.getElementById("budget").innerText.includes("$10.00"));
    const paused = await submit("studio_update_backlog", "#backlog-toggle");
    assert.ok(paused.paused);
    const reordered = await submit("studio_update_backlog", "#backlog-list .backlog-first");
    assert.equal(reordered.items[0].title, "Repair release notes");
    await page.locator("#objectives-list button").filter({hasText: "Fix the note"}).click();
    const plan = await submit("studio_plan_resume_objective", "#objective-recover-open");
    assert.match(plan.review, /SHA-256/);
    await page.waitForSelector("#objective-recover-confirm:visible");
    await capture("studio-recovery");
    await submit("studio_resume_objective", "#objective-recover-confirm");
    await page.waitForSelector("#objective-export-open:visible");
    await capture("studio-backlog");
    await page.setViewportSize({width: 390, height: 844});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await capture("studio-backlog-mobile");
    await page.click("#menu");
    return;
  }
  if (config.mode === "objective") {
    await page.click("#objectives-button");
    await page.locator("#objectives-first:visible, #objectives-new:visible").first().click();
    await page.fill("#objective-form [name=title]", "Prepare the release note");
    await page.fill("#objective-form [name=goal]", "Mark the release ready, add the checks and combine the results.");
    await page.fill("#objective-form [name=workflow]", "verify.yml");
    for (const name of ["queue", "repair", "branch"]) {
      assert.equal(await page.isChecked("#objective-" + name), false);
      await page.check("#objective-" + name);
    }
    const plan = await submit("studio_plan_objective", "#objective-review");
    assert.equal(plan.assignments.length, 2);
    assert.deepEqual(plan.jobs, ["verify"]);
    assert.ok(plan.queue && plan.repair && plan.branch);
    await page.waitForSelector("#objective-launch:visible");
    await capture("studio-objective-plan");
    const finished = page.waitForResponse(async res => {
      if (res.url() !== origin + "/api" || res.request().postDataJSON().op !== "studio_objective") return false;
      const row = await res.json();
      return ["ready", "failed", "cancelled"].includes(row.state);
    }, {timeout: 2000000});
    const {session} = await submit("studio_start_objective", "#objective-launch");
    console.log("Approved the team in Chromium. Waiting for the combined export and its CI result.");
    const detail = await (await finished).json();
    assert.equal(detail.session, session);
    assert.equal(detail.state, "ready", detail.error);
    assert.equal(detail.members.length, 4);
    assert.equal(detail.previous_ci.state, "failed");
    assert.equal(detail.export_id, detail.repair_id);
    assert.equal(detail.local_branch.sha256, detail.sha256);
    assert.equal(detail.ci.state, "success");
    await page.waitForSelector("#objective-export-open:visible");
    await capture("studio-objective-team");
    const review = await submit("studio_objective_review", "#objective-export-open");
    assert.equal(review.sha256, detail.sha256);
    assert.equal(review.commit, plan.commit);
    assert.match(review.body, /verify · success/);
    assert.match(review.patch, /[+]integrated/);
    assert.match(review.patch, /[+]repaired/);
    await page.waitForSelector("#objective-draft-body:visible");
    await capture("studio-objective-review");
    await page.setViewportSize({width: 390, height: 844});
    await capture("studio-objective-mobile");
    await page.setViewportSize({width: 1440, height: 900});
    return;
  }
  if (config.mode === "hub") {
    const saved = async () => {
      const cookies = await page.context().cookies(origin);
      assert.equal(cookies.length, 1);
      const [cookie] = cookies;
      assert(cookie.name.startsWith("__Host-kazeni-") && cookie.httpOnly && cookie.secure && cookie.sameSite === "Strict");
      assert.equal(await page.evaluate(() => document.cookie + localStorage.length + sessionStorage.length), "00");
      return cookie.value;
    };
    const conversation = page.getByText(config.message, {exact: true}).first();
    await conversation.waitFor();
    const before = await saved();
    const [resume] = await Promise.all([response("resume"), page.reload()]);
    assert.equal(resume.status(), 200);
    await conversation.waitFor();
    assert(before !== await saved());
    await submit("studio_dashboard", "#overview-button");
    await page.waitForSelector("#overview-finished button");
    await capture("studio-browser-overview");
    await page.locator("#overview-projects button").filter({hasText: "other"}).click();
    await page.waitForFunction(() => document.querySelector("#project-name").textContent === "other");
    await submit("studio_dashboard", "#overview-button");
    await page.selectOption("#overview-filter", {label: "host"});
    await page.click("#overview-finished button");
    await conversation.waitFor();

    await page.click("#agent-button");
    await page.fill("#agent-form [name=prompt]", "Review the installer.");
    await page.waitForSelector("#agent-hosted:visible");
    const plan = await submit("studio_plan_agent", "#agent-review");
    assert.equal(plan.provider, "anthropic");
    await page.waitForSelector("#agent-launch:visible");
    assert.match(await page.textContent("#agent-hosted"), /Anthropic/);
    await capture("studio-browser-hosted");
    await page.click("#agent-back");
    await page.click("#agent-back");

    await submit("studio_git_status", "#views [data-view=git]");
    for (const staged of [false, true, false]) {
      const diff = await submit("studio_git_diff", (staged ? "#git-staged-list" : "#git-unstaged-list") + " button");
      assert.equal(diff.staged, staged);
      assert.match(diff.patch, /Ready for review/);
      const changed = await submit("studio_git_update_index", "#git-update-index");
      assert.equal(changed.staged, !staged);
    }
    await page.waitForSelector("#git-staged-list button");
    await page.fill("#git-message", "Update the release notes");
    const review = await submit("studio_git_review_commit", "#git-review-commit");
    assert.equal(review.author, "Trial Owner <owner@example.invalid>");
    await page.waitForSelector("#git-facts:visible");
    await capture("studio-browser-git");
    await page.setViewportSize({width: 390, height: 844});
    await capture("studio-browser-git-narrow");
    await page.setViewportSize({width: 1440, height: 900});
    const result = await submit("studio_git_commit", "#git-commit");
    assert.match(result.commit, /^[a-f0-9]{40,64}$/);
    await page.waitForSelector("#git-none:visible");
    return;
  }
  if (config.mode === "terminal") {
    await submit("studio_terminal", "#views [data-view=terminal]");
    await page.waitForSelector("#terminal-input:enabled", {state: "attached"});
    await page.focus("#terminal-input");
    await page.keyboard.insertText("export browser_value=42 && echo separate-${studio_value:-shell}-$browser_value | tee browser-check");
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => document.querySelector("#terminal-screen").textContent.includes("separate-shell-42"));
    await capture("studio-browser-terminal");
    await submit("studio_terminal", "#terminal-close");
    return;
  }
  await page.click("#agent-button");
  await page.fill('#agent-form [name=title]', "Update the release status");
  await page.fill('#agent-form [name=prompt]', "Change pending to ready in status.txt and finish.");
  const plan = await submit("studio_plan_agent", "#agent-review");
  assert.equal(plan.model, "trial");
  await page.getByText(plan.commit, {exact: true}).first().waitFor();
  await capture("studio-browser-plan");
  const task = await submit("studio_create_agent", "#agent-launch");
  assert.match(task.id, /^[a-f0-9]{24}$/);
  console.log("Launched reviewed agent from Chromium. Waiting for the guest export.");
  await page.click("#views [data-view=changes]", {timeout: 920000});
  await page.waitForFunction(() => document.querySelector("#patch-diff").textContent.includes("ready"));
  const review = await submit("studio_review_patch", "#patch-review");
  assert.match(review.patch, /-pending\n\+ready/);
  await page.waitForSelector("#patch-apply:enabled");
  await capture("studio-browser-review");
  await page.click("#patch-apply");
  const result = await submit("studio_apply_patch", "#confirm-action");
  assert.equal(result.applied, true);
  await page.click("#views [data-view=files]");
  await page.click('#file-list [data-path="guide.md"]');
  await page.waitForFunction(() => document.querySelector("#editor").value === "# Before\n");
  await page.fill("#editor", "# After\n");
  await submit("studio_save_file", "#editor-save");
  await capture("studio-browser-editor");
}

async function trial(browser) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.stack));
  let offline = false;
  await page.route("**/*", async route => {
    if (offline) return route.abort();
    await route.fulfill(await forward(route.request()));
  });
  const button = name => page.getByRole("button", { name, exact: true });
  const capture = async name => {
    await page.evaluate(() => document.fonts.ready);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.screenshot({animations: "disabled", path: config.output + "/" + name + ".png"});
  };
  await page.goto(origin + "/studio");
  await capture("studio-pair");
  if (config.mode === "hub") await page.check("#pair-remember");
  await page.fill("#pair-code", config.code);
  await page.click("#pair-submit");
  if (config.mode) {
    try {
      await development(page, capture);
      await page.click("#logout");
      if (config.mode === "hub") await page.click("#confirm-action");  // Discard the unlaunched hosted task.
      await page.waitForSelector("#pairing:visible");
      assert.equal((await page.context().cookies(origin)).length, 0);
      assert.deepEqual(errors, []);
      console.log("Verified Remote Studio " + config.mode + " in Chromium.");
    } catch (error) {
      await page.screenshot({path: config.output + "/studio-browser-" + config.mode + "-error.png"});
      console.error(errors);
      throw error;
    }
    return;
  }
  await page.getByText(config.message, {exact: true}).first().waitFor();
  assert.equal(await page.evaluate(() => localStorage.length + sessionStorage.length), 0);
  offline = true;
  await page.waitForSelector("#reconnect:visible");
  offline = false;
  await page.click("#reconnect");
  await page.waitForSelector("#banner", { state: "hidden" });
  if (config.live) {
    await button("Watch desktop").click();
    await button("Take control").click();
    await page.locator("dialog[open]").getByRole("button", { name: "Take control" }).click();
    await button("Esc").click();
    await button("Release control").waitFor();
    await capture("studio-browser-live");
    await button("Release control").click();
    await button("Take control").waitFor();
  } else {
    await capture("studio-browser");
    await page.click("#project-button");
    await page.locator("#project-list").getByText("other", {exact: true}).click();
    await page.waitForFunction(() => document.querySelector("#project-name").textContent === "other");
    assert.equal(await page.locator("#log").innerText(), "");
    await page.click("#project-button");
    await page.locator("#project-list").getByText("host", {exact: true}).click();
    await page.getByText(config.message, {exact: true}).first().waitFor();
    await page.setViewportSize({width: 390, height: 844});
    await capture("studio-browser-narrow");
    await page.setViewportSize({width: 1440, height: 900});
  }
  await page.click("#logout");
  await page.waitForSelector("#pairing:visible");
  assert.deepEqual(errors, []);
  console.log("Verified Chromium pairing, reconnect, " +
    (config.live ? "guest control" : "project switching and narrow layout") + " and sign-out.");
}

(async () => {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM || "/usr/bin/chromium"});
  try { await trial(browser); } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
