"""Run a Git task or a coding session in a disposable local Kazeni desktop."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

if __name__ == "__main__" and sys.argv[1:2] == ["doctor"]:  # The host check must also work without PyYAML.
    sys.dont_write_bytecode = True
    from .doctor import main as doctor
    sys.exit(doctor(sys.argv[2:]))
try:
    from . import ci_cli, clients, coding, compute_pool, discovery, peers, remote, remote_fleet, remote_workflow, shared_model, storage, studio_api, vault, workspace_sync
except ModuleNotFoundError as exc:
    if __name__ != "__main__" or exc.name != "yaml":
        raise
    sys.exit("kazeni: PyYAML is not installed for this Python. Run the host check for help: python3 -m kazeni doctor")
from .controller import Controller, IMAGE


def show(data):
    print(json.dumps(data), flush=True)


def wait(controller, task_id):
    last = None
    while True:
        task = controller.status(task_id)
        if task != last:
            show(task)
            last = task
        if task["state"] == "closed":
            print(f"Artifacts in {controller.path(task_id)}", file=sys.stderr)
            return 0 if task["outcome"] == "success" else 1
        time.sleep(0.3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="approved local Git repository")
    commands = parser.add_subparsers(dest="action", required=True)
    ci_cli.configure(commands)
    for module in (clients, compute_pool, discovery, peers, remote, remote_fleet, remote_workflow, shared_model, storage, studio_api, vault, workspace_sync):
        module.configure(commands)
    commands.add_parser("doctor", help="check what this computer can build and run, without changing it")
    commands.add_parser("list")
    standalone = commands.add_parser("agent-studio", help="open standalone Agent Studio")
    standalone.add_argument("--image", type=Path, default=IMAGE)
    standalone.add_argument("--state-dir", type=Path)
    standalone.add_argument("--choose-project", action="store_true", help="open the project picker")
    mission = commands.add_parser("mission", help="open native Mission Control")
    mission.add_argument("--image", type=Path, default=IMAGE)
    mission.add_argument("--state-dir", type=Path)
    mission.add_argument("--choose-project", action="store_true", help="ask for a Git project before opening")
    mission.add_argument("--open", choices=("centre", "agents", "command", "operations", "dispatch", "dashboard", "connect", "worker-setup", "workspace-sync", "remote-workflow", "discover", "models", "remote-fleet", "quotas", "setup", "schedules", "agent", "desktops", "compare", "graph", "approvals", "fleet",
                                            "workspaces", "workflows", "manual", "t3", "solenta", "codex", "claude", "local-models", "ci", "editor", "usage", "studio", "agent-studio", "orchestrate", "workers"),
                         help="open a view or session setup form")
    for action in ("status", "cancel", "wait", "screenshot", "patch", "suspend", "resume"):
        commands.add_parser(action).add_argument("id")
    for action, fields in coding.ACTIONS.items():
        cmd = commands.add_parser(action)
        cmd.add_argument("id")
        for field in fields:
            cmd.add_argument(field, type=int if field in ("x", "y") else str)
    for action in ("run", "submit", "code", "mcp"):
        start = commands.add_parser(action)
        start.add_argument("--image", type=Path, default=IMAGE)
        start.add_argument("--lease", type=int, default=360, help="seconds including queue and boot")
        start.add_argument("--hold", type=int, default=5, help="seconds to keep desktop after export")
        if action == "mcp":
            start.add_argument("--state-dir", type=Path)
            start.add_argument("--allow-code", action="store_true", help="enable one isolated guest coding session")
            start.add_argument("--allow-input", action="store_true", help="permit desktop input for that session")
            start.add_argument("--task", help="bind the coding client to an existing session")
            start.add_argument("--allow-run", action="store_true", help="permit task submission and cancellation")
        else:
            start.add_argument("--window", action="store_true", help="show interactive local GTK window")
    args = parser.parse_args()
    extensions = {"clients": clients, "pool": compute_pool, "discover": discovery, "peers": peers, "remote": remote,
                  "remote-fleet": remote_fleet, "remote-workflow": remote_workflow,
                  "storage": storage, "studio": studio_api, "workspace-sync": workspace_sync, "shared-model": shared_model, "vault": vault}
    if args.action in extensions:
        return extensions[args.action].main(args)
    if args.action == "ci":
        return ci_cli.main(args)
    if args.action in ("mission", "agent-studio"):
        try:
            from .mission_ui import run
        except ModuleNotFoundError as exc:
            if exc.name != "PySide6":
                raise
            parser.error("Install PySide6 or run make mission-setup and use scripts/kazeni-mission")
        command = "agent-studio" if args.action == "agent-studio" else args.open
        return run(None if args.choose_project else args.repo, args.image, args.state_dir, command)
    mcp = args.action == "mcp"
    if mcp and (args.task or args.allow_input) and not args.allow_code:
        parser.error("--task and --allow-input require --allow-code")
    if mcp and args.task is not None and not args.task:
        parser.error("Expected a nonempty task ID")
    controller = Controller(args.repo, image=getattr(args, "image", IMAGE),
                            lease=getattr(args, "lease", 360), hold=getattr(args, "hold", 5),
                            state_dir=getattr(args, "state_dir", None),
                            window=getattr(args, "window", False),
                            allow_run=not mcp or args.allow_run or args.allow_code,
                            coding=args.action == "code" or (mcp and args.allow_code),
                            allow_input=not mcp or args.allow_input, task_id=getattr(args, "task", None))
    if args.action == "mcp":
        if args.task and controller.status(args.task).get("mode") != "coding":
            parser.error("Expected a coding task")
        from .mcp import serve
        serve(controller)
    elif args.action in coding.ACTIONS:
        reply = coding.action(controller, args.id, args.action,
                              **{k: getattr(args, k) for k in coding.ACTIONS[args.action]})
        show(reply)
        return 0 if reply["ok"] else 1
    elif args.action in ("suspend", "resume"):
        from .hibernate import request
        request(controller, args.id, resume=args.action == "resume")
        show({"requested": args.action, "id": args.id})
    elif args.action == "list":
        show(controller.list_tasks())
    elif args.action == "wait":
        return wait(controller, args.id)
    elif args.action in ("status", "cancel"):
        show(getattr(controller, args.action)(args.id))
    elif args.action == "screenshot":
        if sys.stdout.isatty():
            parser.error("Redirect PNG output to a file")
        sys.stdout.buffer.write(controller.screenshot(args.id))
    elif args.action == "patch":
        task = controller.status(args.id)
        if task["state"] != "closed" or task["outcome"] != "success":
            parser.error("No completed patch for this task")
        if task.get("mode") == "coding" and sys.stdout.isatty():
            parser.error("Redirect the guest patch to a file for review")
        sys.stdout.buffer.write((controller.path(args.id) / "report.patch").read_bytes())
    else:
        task = controller.submit()
        if args.action in ("submit", "code"):
            show(task)
        else:
            try:
                return wait(controller, task["id"])
            except KeyboardInterrupt:
                controller.cancel(task["id"])
                return wait(controller, task["id"])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, LookupError, subprocess.SubprocessError) as exc:
        sys.exit(f"kazeni: {exc}")
