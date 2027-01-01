"""Owner controls for one project's VM, CPU and memory quota."""
from PySide6 import QtCore as C, QtWidgets as W

from . import quotas, scheduler


def _project(mission):
    tasks = mission._owner.tasks
    return tasks.parent, tasks.name


def status(mission):
    """This project's quota, live usage and waiting jobs (see ``scheduler.project_status``)."""
    base, project = _project(mission)
    return scheduler.project_status(base, project)


def queue_detail(job, queued):
    """Position, wait time and current admission reason for one live ticket."""
    minutes = job["waited"] // 60
    waited = f"{minutes} min" if minutes else "under a minute"
    position = f"#{job['position']} of {queued}, waiting {waited}"
    held = "Backfill limit reached" if job["protected"] else None
    reason = job["reason"] or "Ready on the next admission check"
    return " · ".join(filter(None, (position, reason, held)))


def describe(data):
    """Owner-facing lines for a ``project_status`` result."""
    quota, used = data["quota"], data["usage"]

    def part(field, unit):
        limit = quota.get(field)
        return f"{used[field]} of {limit} {unit}" if limit else f"{used[field]} {unit} (no limit)"

    lines = ["Project quota: " + " · ".join(
        (part("vms", "VMs"), part("cpus", "CPU threads"), part("mib", "MiB")))]
    for job in data["waiting"]:
        lines.append(f"Queued {job['kind']} {queue_detail(job, data['queued'])}")
    return lines


class QuotaDialog(W.QDialog):
    def __init__(self, parent, mission):
        super().__init__(parent, windowTitle="Project quota")
        self.mission = mission
        self.saved = False
        self.resize(520, 380)
        self.base, self.project = _project(mission)

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.addWidget(W.QLabel("Project quota", objectName="heading"))
        repo = W.QLabel(str(mission.repo), objectName="muted", wordWrap=True)
        repo.setTextFormat(C.Qt.PlainText)
        layout.addWidget(repo)
        layout.addWidget(W.QLabel(
            "Limit what this project's agents and CI jobs may hold at once. Jobs over the quota "
            "stay queued with a reason. Running guests are never stopped. Zero means no limit.",
            objectName="muted", wordWrap=True))

        form = W.QFormLayout()
        self.vms = W.QSpinBox(minimum=0, maximum=quotas.MAXIMUM["vms"], specialValueText="No limit")
        self.cpus = W.QSpinBox(minimum=0, maximum=quotas.MAXIMUM["cpus"], specialValueText="No limit",
                               suffix=" threads")
        self.mib = W.QSpinBox(minimum=0, maximum=quotas.MAXIMUM["mib"], singleStep=1024,
                              specialValueText="No limit", suffix=" MiB")
        self.vms.setAccessibleName("Active VM quota")
        self.cpus.setAccessibleName("CPU thread quota")
        self.mib.setAccessibleName("Memory quota in MiB")
        form.addRow("Active VMs", self.vms)
        form.addRow("CPU threads", self.cpus)
        form.addRow("Memory", self.mib)
        layout.addLayout(form)

        self.usage = W.QLabel("", objectName="muted", wordWrap=True)
        self.usage.setTextFormat(C.Qt.PlainText)
        layout.addWidget(self.usage)
        self.notice = W.QLabel("", wordWrap=True)
        self.notice.setTextFormat(C.Qt.PlainText)
        layout.addWidget(self.notice)
        layout.addStretch(1)

        buttons = W.QHBoxLayout()
        buttons.addStretch(1)
        cancel = W.QPushButton("Cancel", clicked=self.reject)
        self.save_button = W.QPushButton("Save quota", objectName="primary", clicked=self._save)
        buttons.addWidget(cancel)
        buttons.addWidget(self.save_button)
        layout.addLayout(buttons)

        try:
            data = status(mission)
        except (OSError, ValueError) as exc:
            self.notice.setText(str(exc))
            self.save_button.setEnabled(False)
            return
        self.vms.setValue(data["quota"].get("vms", 0))
        self.cpus.setValue(data["quota"].get("cpus", 0))
        self.mib.setValue(data["quota"].get("mib", 0))
        self.usage.setText("\n".join(describe(data)))
        for box in (self.vms, self.cpus, self.mib):
            box.valueChanged.connect(self._changed)
        self._changed()

    def values(self):
        return {"vms": self.vms.value(), "cpus": self.cpus.value(), "mib": self.mib.value()}

    def _changed(self):
        values = self.values()
        smallest = {"cpus": scheduler.VM_CPUS, "mib": scheduler.VM_MIB}
        low = [field for field, minimum in smallest.items() if 0 < values[field] < minimum]
        if 0 < values["mib"] < quotas.MINIMUM["mib"]:
            self.notice.setText(f"Memory quotas start at {quotas.MINIMUM['mib']} MiB.")
            self.save_button.setEnabled(False)
            return
        self.save_button.setEnabled(True)
        self.notice.setText(
            "A Linux guest needs 2 threads and 3072 MiB; Windows 4096 MiB; an on-device model adds "
            "3 threads and 3072 MiB. " + ("These limits are below one Linux guest, so jobs will wait "
                                           "until you raise them." if low else ""))

    def _save(self):
        try:
            scheduler.set_quota(self.base, self.project, **self.values())
        except (OSError, ValueError) as exc:
            self.notice.setText(str(exc))
        else:
            self.saved = True
            self.accept()
