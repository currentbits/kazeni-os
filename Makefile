.PHONY: test iso boot-test live task-test coding-test

ISO = out/kazeni-0.60.0-x86_64.iso

# Check what this computer can build and run. It changes nothing.
.PHONY: doctor
doctor:
	@python3 -m kazeni doctor

test:
	python3 -m unittest discover -s tests -v

iso:
	./scripts/build-iso

.PHONY: release-check
release-check:
	python3 scripts/release-check.py --iso $(ISO) --inventory out/licences

boot-test:
	python3 scripts/boot-test.py $(ISO) --output out/boot-$$(date +%s)

live:
	python3 scripts/boot-test.py $(ISO) --interactive --output out/live-$$(date +%s)

task-test:
	python3 scripts/task-test.py

coding-test:
	python3 scripts/task-test.py --coding

.PHONY: mission-setup mission mission-test install-mission
mission-setup:
	python3 -m venv out/mission-venv
	out/mission-venv/bin/python -m pip install PySide6-Essentials==6.12.1 PyYAML==6.0.2

mission:
	./scripts/kazeni-mission

mission-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python -m unittest discover -s tests -v
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python -m unittest -v tests.mission_connect_profiles

install-mission:
	./scripts/install-mission

.PHONY: mission-live-test
mission-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/mission-test.py

.PHONY: model-setup agent-live-test
model-setup:
	./scripts/setup-model

agent-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/agent-test.py --device

.PHONY: delegation-live-test
delegation-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/delegation-test.py

.PHONY: fleet-live-test fleet-sequence-test fleet-workflow-test fleet-planner-test
fleet-planner-test:
	python3 scripts/fleet-test.py --strategy planned

fleet-workflow-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/fleet-test.py --strategy workflow

fleet-sequence-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/fleet-test.py --strategy sequence

fleet-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/fleet-test.py

.PHONY: ci-live-test ci-matrix-live-test ci-workflow-live-test ci-services-live-test forgejo-live-test studio-live-test
ci-live-test:
	out/mission-venv/bin/python scripts/ci-test.py

ci-matrix-live-test:
	out/mission-venv/bin/python scripts/ci-matrix-test.py

ci-workflow-live-test:
	out/mission-venv/bin/python scripts/ci-workflow-test.py

.PHONY: ci-values-live-test
ci-values-live-test:
	out/mission-venv/bin/python scripts/ci-values-test.py

.PHONY: ci-cache-live-test
ci-cache-live-test:
	out/mission-venv/bin/python scripts/ci-cache-test.py

ci-services-live-test:
	out/mission-venv/bin/python scripts/ci-services-test.py

.PHONY: ci-container-live-test
ci-container-live-test:
	out/mission-venv/bin/python scripts/ci-container-test.py

.PHONY: actions-import-live-test
actions-import-live-test:
	out/mission-venv/bin/python scripts/actions-import-test.py

forgejo-live-test:
	out/mission-venv/bin/python scripts/forgejo-test.py "$(FORGEJO)"

studio-live-test:
	python3 scripts/forgejo-test.py "$(FORGEJO)" --studio-only

.PHONY: remote-live-test
remote-live-test:
	out/mission-venv/bin/python scripts/remote-test.py

.PHONY: install-live-test update-container-test update-live-test dispatch-live-test
install-live-test:
	python3 scripts/install-test.py $(ISO) --output out/installation-$$(date +%s)

update-container-test:
	python3 scripts/update-container-test.py

update-live-test:
	python3 scripts/update-test.py $(ISO) --output out/update-$$(date +%s)

dispatch-live-test:
	out/mission-venv/bin/python scripts/dispatch-test.py

.PHONY: recovery-live-test
recovery-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/recovery-test.py

.PHONY: managed-suspend-live-test
managed-suspend-live-test:
	python3 scripts/managed-suspend-test.py

.PHONY: suspend-live-test
suspend-live-test:
	python3 scripts/suspend-test.py

.PHONY: suspend-stall-live-test objective-remote-live-test
suspend-stall-live-test:
	python3 scripts/suspend-test.py --stall 20

objective-remote-live-test:
	python3 scripts/objective-remote-test.py
	python3 scripts/objective-remote-test.py --conflict

.PHONY: background-live-test
background-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/recovery-test.py --background

.PHONY: reboot-live-test
reboot-live-test:
	python3 scripts/reboot-test.py --output out/reboot-$$(date +%s)

.PHONY: distributed-live-test studio-agent-live-test studio-publish-live-test
distributed-live-test:
	out/mission-venv/bin/python scripts/dispatch-test.py --distributed

studio-agent-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/forgejo-test.py "$(FORGEJO)" --studio-agent

studio-publish-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/forgejo-test.py "$(FORGEJO)" --studio-publish

.PHONY: agent-recovery-live-test
agent-recovery-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/agent-recovery-test.py

.PHONY: repair-live-test
repair-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/repair-test.py

.PHONY: verification-live-test agent-dispatch-live-test
verification-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/repair-test.py --verify

agent-dispatch-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/repair-test.py --dispatch

.PHONY: pool-live-test
pool-live-test:
	out/mission-venv/bin/python scripts/pool-live-test.py

.PHONY: remote-fleet-live-test remote-workflow-live-test shared-model-live-test
remote-fleet-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/remote-fleet-test.py

remote-workflow-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/remote-fleet-test.py --workflow

shared-model-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/remote-fleet-test.py --shared

.PHONY: studio-ops-live-test
studio-ops-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/studio-ops-test.py

.PHONY: connect-live-test
connect-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/connect-test.py

.PHONY: studio-split-live-test
studio-split-live-test:
	QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/studio-split-test.py

.PHONY: studio-workbench-live-test
studio-workbench-live-test:
	python3 scripts/studio-workbench-test.py

.PHONY: objective-live-test
objective-live-test:
	out/mission-venv/bin/python scripts/objective-test.py

.PHONY: windows-verify-live-test
windows-verify-live-test:
	out/mission-venv/bin/python scripts/windows-verify-test.py "$(WINDOWS_IMAGE)"

.PHONY: reliability-test
reliability-test:
	systemd-run --user --scope -p MemoryMax=16G python3 scripts/reliability.py

.PHONY: backlog-live-test
backlog-live-test:
	python3 scripts/backlog-test.py

.PHONY: site site-check
site:
	python3 site/build.py

site-check: site
	python3 site/check.py
