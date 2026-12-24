"""Owner UI for planning, launching and inspecting repository CI runs."""
import html
import json
import os
import subprocess
import sys
import tempfile
import threading

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from . import ci_cache, ci_containers, windows_images
from .ci import CI, DEFAULT_WORKFLOW, plan
from .ci_diagnostics import FAILURE_STATES
from .ci_expressions import WORDS
from .ci_services import public
from .controller import ROOT
from .mission_ui import MINT, MUTED, PEACH, RED, button, column, label, row, stamp


def environment(values):
    return ", ".join(f"{name}={value!r}" for name, value in values.items())


def key_text(parts):
    return "".join(part if isinstance(part, str) else f"<hash of {', '.join(part['files'])}>" for part in parts)


def describe_service(name, service):
    lines = [f"Service  {name}  ·  {service['image']}"]
    if service["ports"]:
        lines.append("Ports " + ", ".join(f"localhost:{guest} → {container}" for guest, container in service["ports"]))
    if service.get("command"):
        lines.append("Command " + " ".join(service["command"]))
    if service.get("env"):
        lines.append("Environment " + environment(service["env"]))
    if health := service.get("health"):
        lines.append(f"Healthy when  {health['command']}  succeeds, checked every {health['interval_seconds']} s, "
                     f"{health['retries']} attempts")
    return "\n  · ".join(lines)


def describe_container(container):
    lines = [f"Container  {container['image']}"]
    if container.get("user"):
        lines.append("Steps run as " + container["user"])
    if container.get("env"):
        lines.append("Environment " + environment(container["env"]))
    return "\n  · ".join(lines)


def describe(manifest):
    flow = public(manifest)["workflow"]
    lines = [flow["name"], manifest["commit"]]
    if flow.get("env"):
        lines.append("Environment  " + environment(flow["env"]))
    for name, spec in flow["jobs"].items():
        lines.append(f"\n{name}  ·  {spec['runs_on']}  ·  {spec['timeout_minutes']} min")
        if spec.get("matrix"):
            lines.append("Matrix  " + ", ".join(f"{k}={v}" for k, v in spec["matrix"].items()))
        if spec.get("dependencies"):
            lines.append("Approved inputs requested  " + ", ".join(spec["dependencies"]))
        if spec["needs"]:
            lines.append("Needs  " + ", ".join(spec["needs"]))
        if spec.get("if"):
            lines.append("Runs if  " + spec["if"])
        if spec.get("env"):
            lines.append("Environment  " + environment(spec["env"]))
        for item in spec.get("cache", []):
            lines.append(f"Cache  {key_text(item['key'])} → {', '.join(item['paths'])}")
            lines.extend(f"  or an entry that starts with {key_text(key)}" for key in item["restore_keys"])
        for item in spec.get("inputs", []):
            lines.append(f"Input  {item['name']} from {item['job']} → {item['path']}")
        if spec.get("container"):
            lines.append(describe_container(spec["container"]))
        lines.extend(describe_service(*item) for item in spec.get("services", {}).items())
        for step in spec["steps"]:
            lines.append(f"\n  {step['name']}\n  $ " + step["run"].rstrip().replace("\n", "\n    "))
            options = []
            if "if" in step:
                options.append(f"Runs on {step['if']}" if step["if"] in WORDS else f"Runs if  {step['if']}")
            if "id" in step:
                options.append("ID " + step["id"])
            if "working_directory" in step:
                options.append("In " + step["working_directory"])
            if "timeout_minutes" in step:
                options.append(f"At most {step['timeout_minutes']} min")
            if step.get("continue_on_error"):
                options.append("Failure does not fail the job")
            if "env" in step:
                options.append("Environment " + environment(step["env"]))
            lines.extend("  · " + option for option in options)
        for item in spec["artifacts"]:
            lines.append(f"  Export  {item['path']} → {item['name']}")
        for key, value in spec.get("outputs", {}).items():
            lines.append(f"  Output  {key} = {value}")
    return "\n".join(lines)


def describe_images(rows):
    """One line per Windows image for the panel, with full details for its tooltip."""
    lines, details = [], []
    for item in rows:
        facts = [item["edition"] or "No description"]
        if item["days_left"] is not None:
            facts.append(f"{item['days_left']} day{'' if item['days_left'] == 1 else 's'} left")
        if item["state"] in windows_images.REFUSED:
            facts = [item["state"].capitalize()]
        tools = ", ".join(f"{tool['name']} {tool['version']}" for tool in item["tools"])
        if item["active"]:
            lines = ["Windows image  ·  " + "  ·  ".join([item["name"], *facts, *([tools] if tools else [])])]
            if item["message"]:
                lines.append(item["message"])
        details.append("\n".join(filter(None, ["  ·  ".join([item["name"], *facts]), tools, item["path"], item["message"]])))
    if rows and not lines:
        lines = ["Windows image  ·  None selected. Choose one with kazeni ci images default NAME."]
    return "\n".join(lines), "\n\n".join(details)


class Pipeline(W.QDialog):
    open_source = C.Signal(str, int, int)
    repair_requested = C.Signal(dict)

    def __init__(self, parent):
        super().__init__(parent)
        mission = parent.mission
        self.engine = CI(mission.repo, image=mission.image, state_dir=mission.state_dir)
        self.setWindowTitle("Kazeni  ·  Continuous integration")
        self.resize(930, 650)
        self.setMinimumSize(760, 520)
        self.launch = None
        self.history = []
        self.selected = None
        self.log_key = None
        layout = column(self, 26, 13)
        layout.addWidget(label("MISSION CONTROL    /    " + mission.repo.name[:50].upper(), "caption"))
        self.plan = button("Plan workflow", self.preview, "primary")
        self.plan.setToolTip("Review and run the workflow committed at the ref")
        self.edit = button("Edit workflows", self.open_editor)
        self.edit.setToolTip("Edit working-tree drafts in .kazeni/workflows/ (Ctrl+E). Nothing runs or commits.")
        G.QShortcut(G.QKeySequence("Ctrl+E"), self, activated=self.open_editor)
        self.filename = W.QLineEdit(DEFAULT_WORKFLOW, maxLength=110)
        self.filename.setToolTip("File in .kazeni/workflows/")
        self.filename.setMaximumWidth(195)
        self.ref = W.QLineEdit("HEAD", maxLength=256)
        self.ref.setMaximumWidth(140)
        self.ref.setToolTip("Local branch, tag or commit")
        self.importer = button("Import…", self.open_import)
        self.importer.setToolTip("Translate a workflow committed in .github/workflows/ and preview the result")
        layout.addLayout(row(label("Continuous integration", "heading"), None, self.importer, self.edit, self.filename, self.ref,
                             self.plan))
        self.info = label("", "muted", True)
        layout.addWidget(self.info)
        self.images = label("", "muted", True)
        layout.addWidget(self.images)
        self.history_list = W.QComboBox()
        self.history_list.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.history_list.currentIndexChanged.connect(self.render)
        self.cancel = button("Cancel run", self.stop)
        self.retention = button("Retention…", self.open_retention)
        self.badge = label()
        self.retry = button("Retry failed", self.retry_failed)
        self.retry.setToolTip("Reuse the successful jobs of this run. The others and jobs that ran after a failure run again.")
        toolbar = row(self.history_list, self.badge, self.retention, self.retry, self.cancel)
        toolbar.setStretch(0, 1)
        layout.addLayout(toolbar)
        self.meta = label("", "muted", True)
        layout.addWidget(self.meta)
        body = W.QHBoxLayout()
        body.setSpacing(12)
        self.jobs = W.QListWidget()
        self.jobs.setFixedWidth(214)
        self.jobs.setStyleSheet("""
            QListWidget {background:#151f21; border:1px solid #293638; border-radius:9px; outline:none; padding:6px}
            QListWidget::item {border-radius:6px; padding:12px 9px}
            QListWidget::item:selected {background:#243335; color:#ffb586}
            QListWidget::item:hover {background:#1d2b2e}
        """)
        self.jobs.currentRowChanged.connect(self.job_details)
        self.log = W.QPlainTextEdit(objectName="code", readOnly=True)
        self.log.setPlaceholderText("Select a job to view its log.")
        body.addWidget(self.jobs)
        body.addWidget(self.log, 1)
        layout.addLayout(body, 1)
        self.artifacts = W.QComboBox()
        self.artifacts.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.save = button("Save artifact…", self.download)
        bottom = row(label("ARTIFACTS", "caption"), self.artifacts, self.save)
        bottom.setStretch(1, 1)
        bottom.addWidget(button("Cache…", self.open_cache))
        self.diagnostics = button("Review failure…", self.show_diagnostics)
        bottom.addWidget(self.diagnostics)
        layout.addLayout(bottom)
        self.timer = C.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh()

    def open_cache(self):
        from . import artifact_cache
        dialog = W.QDialog(self)
        dialog.setWindowTitle("Remote artifact cache")
        dialog.resize(470, 240)
        layout = column(dialog, 22)
        layout.addWidget(label("Remote artifact cache", "heading"))
        usage = label("", "muted", True)
        layout.addWidget(usage)
        layout.addWidget(label("One copy per digest in this project. Reusing an artifact still requires "
                               "access to its source on the worker. Clearing these copies leaves worker "
                               "outputs and saved downloads intact.", wrap=True))

        def update(clear=False):
            try:
                if clear:
                    artifact_cache.inspect(self.engine, clear=True)
                stats = artifact_cache.inspect(self.engine)
                usage.setText(f"{stats['entries']} of {stats['max_entries']} files   ·   "
                              f"{stats['bytes']:,} bytes of {stats['max_bytes'] // 1048576} MiB")
                remove.setEnabled(bool(stats["entries"]))
            except (OSError, ValueError) as exc:
                usage.setText(str(exc))
                remove.setEnabled(False)

        remove = button("Clear cached copies", lambda: update(True))
        remove.setAutoDefault(False)
        close = button("Done", dialog.accept)
        close.setDefault(True)
        layout.addLayout(row(remove, None, close))
        update()
        dialog.exec()
        dialog.deleteLater()

    def open_retention(self):
        from .ci_retention_ui import CIRetentionDialog
        dialog = CIRetentionDialog(self, self.engine)
        dialog.exec()
        dialog.deleteLater()

    def open_editor(self):
        from .pipeline_editor import Editor
        try:
            editor = Editor(self, self.engine.owner.repo, self.filename.text().strip())
        except (OSError, ValueError) as exc:
            self.info.setText(str(exc))
            return
        editor.exec()
        if editor.saved:
            self.filename.setText(editor.saved[-1])
            self.info.setText(f"Saved draft .kazeni/workflows/{editor.saved[-1]} in the working tree. "
                              "Plan workflow runs the committed file at the ref, so commit the draft first.")
        editor.deleteLater()

    def open_import(self):
        from .actions_import_panel import ImportDialog
        dialog = ImportDialog(self, self.engine.owner.repo, self.ref.text().strip())
        dialog.exec()
        if dialog.saved:
            self.filename.setText(dialog.saved)
            self.info.setText(f"Saved .kazeni/workflows/{dialog.saved} in the working tree. Commit it before you "
                              "choose Plan workflow.")
        dialog.deleteLater()

    def preview(self):
        try:
            manifest = plan(self.engine.owner.repo, self.ref.text().strip(), self.filename.text().strip())
            if "manual" not in manifest["workflow"]["triggers"]:
                raise ValueError("This workflow does not accept manual runs.")
            ci_containers.resolve(self.engine.owner.tasks, manifest["workflow"]["jobs"])
            dialog = W.QDialog(self)
            dialog.setWindowTitle("Review workflow")
            dialog.resize(860, 590)
            layout = column(dialog, 22)
            layout.addWidget(label("Review workflow", "heading"))
            layout.addWidget(label("Each job runs in a fresh offline VM. The host can fetch approved dependencies.",
                                   "muted", True))
            layout.addWidget(label(f"Committed .kazeni/workflows/{manifest['filename']} at "
                                   f"{manifest['workflow_commit'][:12]}. Unsaved or uncommitted drafts are not used.",
                                   "muted", True))
            content = W.QPlainTextEdit(objectName="code", readOnly=True)
            content.setPlainText(describe(manifest))
            layout.addWidget(content)
            layout.addLayout(row(None, button("Back", dialog.reject), button("Run workflow", dialog.accept, "primary")))
            if dialog.exec():
                self.start(manifest)
            dialog.deleteLater()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.info.setText(str(exc))

    def start(self, manifest):
        self.launch_cli("run", manifest["filename"], "--ref", manifest["commit"])

    def retry_failed(self):
        try:
            self.launch_cli("retry", self.selected["id"], "--failed")
        except OSError as exc:
            self.info.setText(str(exc))

    def launch_cli(self, *arguments):
        owner = self.engine.owner
        # The CLI resolves the reviewed SHA again. Closing the UI does not
        # interrupt it or leave a pipe with no reader.
        cmd = [sys.executable, "-I", "-c",
               "import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('kazeni',run_name='__main__')",
               str(ROOT), "--repo", str(owner.repo), "ci", "--state-dir", str(owner.tasks.parent),
               *arguments, "--image", str(owner.image)]
        keys = ("KAZENI_MAX_VMS", "OVMF_CODE", "OVMF_VARS", "KAZENI_WINDOWS_IMAGE", "KAZENI_CI_POLICY")
        env = {k: os.environ[k] for k in keys if k in os.environ}
        output = tempfile.TemporaryFile()
        try:
            process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                       start_new_session=True, env=dict(env, PATH=os.defpath), cwd=ROOT)
        except OSError:
            output.close()
            raise
        threading.Thread(target=process.wait, daemon=True).start()
        self.launch = (process, output)
        self.plan.setEnabled(False)
        self.retry.setEnabled(False)
        self.info.setText("Preparing the runner image…")

    def refresh(self):
        try:
            choose = self.history_list.currentData()
            if self.launch:
                proc, output = self.launch
                finished = proc.poll() is not None
                first, newline, _ = os.pread(output.fileno(), 8192, 0).partition(b"\n")
                if newline or finished:
                    self.launch = None
                    output.close()
                    self.plan.setEnabled(True)
                    try:
                        choose = json.loads(first)["id"]
                        self.info.clear()
                    except (ValueError, KeyError, TypeError):
                        self.info.setText(first[:300].decode(errors="replace") or "Workflow launch failed")
            self.show_images()
            runs = self.engine.list()
            if runs != self.history:
                self.history = runs
                self.history_list.blockSignals(True)
                self.history_list.clear()
                for run in runs:
                    prefix = "Patch check  ·  " if (run.get("origin") or {}).get("kind") in ("repair-verification", "objective") else ""
                    self.history_list.addItem(f"{prefix}{run['workflow']['name']}    ·    {run['commit'][:8]}    ·    "
                                              f"{stamp(run['created_at'])}    ·    {run['state']}", run["id"])
                self.history_list.setCurrentIndex(max(0, self.history_list.findData(choose)))
                self.history_list.blockSignals(False)
            self.render()
        except (OSError, ValueError, LookupError) as exc:
            self.info.setText(str(exc))

    def show_images(self):
        colour = MUTED
        try:
            rows = windows_images.listing(self.engine.owner.tasks.parent)
            text, details = describe_images(rows)
            state = next((item["state"] for item in rows if item["active"]), None)
            colour = RED if state in windows_images.REFUSED else PEACH if state == "expiring" else MUTED
        except (OSError, ValueError) as exc:
            text, details, colour = str(exc), "", RED
        if text != self.images.text():
            self.images.setText(text)
        self.images.setToolTip(html.escape(details).replace("\n", "<br>"))
        self.images.setStyleSheet(f"color:{colour}")
        self.images.setVisible(bool(text))

    def render(self):
        index = self.history_list.currentIndex()
        run = self.history[index] if index >= 0 else None
        self.cancel.setVisible(bool(run and run["state"] == "running"))
        # Patch checks can only be repeated from the review that approved them.
        self.retry.setVisible(bool(run and run["state"] in ("failed", "cancelled")
                                   and (run.get("origin") or {}).get("kind") not in ("repair-verification", "objective")))
        self.retry.setEnabled(self.launch is None)
        if not run:
            self.meta.setText("No runs yet. Plan a committed workflow from .kazeni/workflows/ to get started.")
            self.save.setEnabled(False)
            self.diagnostics.hide()
            return
        state = run["state"]
        color = {"success": MINT, "failed": RED, "running": PEACH}.get(state, MUTED)
        self.badge.setText("●  " + state.capitalize())
        self.badge.setStyleSheet(f"color:{color}; padding:6px")
        trigger = run["event"]["event"] if run["event"] else "manual"
        origin = run.get("origin") or {}
        if origin.get("kind") == "objective":
            trigger = "Objective " + origin["patch_sha256"][:12]
            self.meta.setToolTip(f"Lead {origin['task_id']}\nPatch SHA-256 {origin['patch_sha256']}")
        elif origin.get("kind") == "repair-verification":
            trigger = "Patch " + origin["patch_sha256"][:12]
            self.meta.setToolTip(f"Agent {origin['task_id']}\nOriginal run {origin['run_id']}\n"
                                 f"Patch SHA-256 {origin['patch_sha256']}")
        else:
            self.meta.setToolTip("")
        count = len(run["jobs"])
        platforms = ", ".join(run.get("images") or ["linux-x64"])
        self.meta.setText(f"{trigger}    /    {platforms}    /    {run['id']}    /    {count} job{'s' if count != 1 else ''}")
        if run == self.selected:
            if state == "running":
                self.job_details()
            return
        previous = self.jobs.currentRow() if self.selected and self.selected["id"] == run["id"] else 0
        self.selected = run
        self.jobs.blockSignals(True)
        self.jobs.clear()
        for name, item in run["jobs"].items():
            spec = run["workflow"].get("jobs", {}).get(name, {})
            platform = spec.get("runs_on", "linux-x64")
            state = item["state"].capitalize() + ("  ·  Reused" if item.get("reused_from") else "")
            self.jobs.addItem(name + "\n" + platform + "  ·  " + state)
            if item.get("cache"):
                self.jobs.item(self.jobs.count() - 1).setToolTip("\n".join(map(ci_cache.describe, item["cache"])))
        self.jobs.setCurrentRow(max(previous, 0))
        self.jobs.blockSignals(False)
        self.job_details()

    def job_details(self):
        i = self.jobs.currentRow()
        if i < 0:
            self.diagnostics.hide()
            return
        run = self.selected
        name = list(run["jobs"])[i]
        item = run["jobs"][name]
        self.diagnostics.setVisible(item["state"] in FAILURE_STATES)
        key = (run["id"], name, item)
        if key == self.log_key and item["state"] != "running":
            return
        self.log_key = key
        try:
            text = "\n".join(self.engine.logs(run["id"], name))
            if item.get("waiting"):
                text += "\n" + item["waiting"]
            if text != self.log.toPlainText():
                bar = self.log.verticalScrollBar()
                position, follow = bar.value(), bar.value() == bar.maximum()
                self.log.setPlainText(text)
                bar.setValue(bar.maximum() if follow else position)
        except (OSError, ValueError, LookupError) as exc:
            self.log.setPlainText(str(exc))
        self.artifacts.clear()
        if item["state"] == "success":
            for artifact in item["artifacts"]:
                self.artifacts.addItem(f"{artifact['name']}    ·    {artifact['size']:,} bytes    ·    "
                                       f"SHA-256 {artifact['sha256'][:12]}…", artifact["name"])
        self.save.setEnabled(bool(self.artifacts.count()))

    def show_diagnostics(self):
        from .ci_diagnostics_panel import open_review
        if self.log_key is None:
            return
        _, job, item = self.log_key
        if item["state"] in FAILURE_STATES:
            owner = self.engine.owner
            source = open_review(self, owner.repo, owner.tasks, self.selected, job,
                                 on_repair=self._repair)
            if source:
                self.accept()
                self.open_source.emit(*source)

    def _repair(self, proposal):
        self.accept()
        self.repair_requested.emit(proposal)

    def download(self):
        run_id, job, _ = self.log_key
        artifact = self.artifacts.currentData()
        path, _ = W.QFileDialog.getSaveFileName(self, "Save untrusted artifact", artifact)
        if path:
            try:
                content = self.engine.artifact(run_id, job, artifact)
                with open(path, "xb") as target:
                    target.write(content)
                self.info.setText("Saved " + path)
            except (OSError, ValueError, LookupError) as exc:
                self.info.setText(str(exc))

    def stop(self):
        key = self.selected["id"]
        if W.QMessageBox.question(self, "Cancel run", "Cancel all unfinished jobs?",
                                  W.QMessageBox.Yes | W.QMessageBox.No, W.QMessageBox.No) == W.QMessageBox.Yes:
            try:
                self.engine.cancel(key)
            except (OSError, ValueError, LookupError) as exc:
                self.info.setText(str(exc))
