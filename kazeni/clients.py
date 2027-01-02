"""Export and check owner-local stdio MCP settings for coding clients."""
import json
import os
from pathlib import Path
import selectors
import shutil
import subprocess
import sys
import time
import tomllib

from . import mcp
from .controller import ROOT
from .mission import Mission


# Only the desktop clients support persistent Studio connection profiles.
CLIENTS = ("t3", "solenta")
TERMINAL_CLIENTS = ("codex", "claude")
NAMES = {"t3": "T3 Code", "solenta": "Solenta", "codex": "Codex", "claude": "Claude Code"}
DOWNLOADS = {"t3": "https://t3.codes/download", "solenta": "https://solenta.app/#download",
             "codex": "https://developers.openai.com/codex/cli/",
             "claude": "https://code.claude.com/docs/en/setup"}
SETTINGS = {"t3": "Settings → Tools → project MCP servers",
            "solenta": "Settings → Skills & MCP → MCP servers"}
SETUP = {
    "codex": "Merge the TOML tables into ~/.codex/config.toml without replacing other settings. "
             "Restart Codex and check /mcp. Remove the tables when done. They apply across projects.",
    "claude": "Save the JSON outside your checkout. From a trusted directory run "
              "claude --strict-mcp-config --mcp-config /absolute/path/kazeni-mcp.json and check /mcp.",
    "t3": "In Settings → Tools, select this project and add a local command server for each "
          "MCP entry. Use its exported command and args. Start a new MCP-capable agent session.",
    "solenta": "In Settings → Skills & MCP, add a local command server for each MCP entry. "
               "Use its name and command, paste args including the brackets, then review and trust "
               "the command. Start a new MCP-capable local thread.",
}
DESKTOP_FILES = {"t3": ("t3-code.desktop", "t3code.desktop"),
                 "solenta": ("solenta.desktop",)}
OPEN_STATES = ("queued", "provisioning", "running")
CI_TOOLS = {"ci_plan", "ci_import", "ci_list", "ci_images", "ci_caches", "ci_containers", "ci_status", "ci_logs",
            "ci_artifact"}


class PreflightError(ValueError):
    """A local MCP check failed with a message suitable for Mission Control."""


def terminal_launcher(executable):
    terminal = shutil.which("foot") or shutil.which("x-terminal-emulator")
    return (terminal, ("-e", str(Path(executable).absolute()))) if terminal else None


def launcher(client):
    """Find a registered desktop application or a known local executable."""
    if client in TERMINAL_CLIENTS:
        executable = shutil.which(client)
        return terminal_launcher(executable) if executable else None
    config_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    system_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    gio = shutil.which("gio")
    if gio:
        for directory in (config_home, *system_dirs.split(":")):
            if not Path(directory).is_absolute():
                continue
            for filename in DESKTOP_FILES[client]:
                entry = Path(directory) / "applications" / filename
                if entry.is_file():
                    return gio, ("launch", str(entry))
    commands = ("t3code-desktop", "t3-code") if client == "t3" else (
        "solenta", str(Path.home() / "solenta/solenta"))
    for name in commands:
        executable = shutil.which(name)
        if executable:
            return str(Path(executable).absolute()), ()
    return None


def _project_server(mission, name, *options):
    # Start Kazeni from its own source tree, even if the client starts in the
    # selected project's directory. Paths are positional arguments to bash.
    args = ["--repo", str(mission.repo), name]
    if mission.state_dir is not None:
        args.extend(["--state-dir", str(mission.state_dir)])
    return {
        "command": "/bin/bash",
        "args": ["-c", 'cd -- "$1" && shift && exec "$@"', "kazeni-" + name,
                 str(ROOT), sys.executable, "-m", "kazeni", *args, "mcp", *options],
    }


def config(mission, task_id, client, allow_input=False, *, with_ci=False):
    """Render a task-scoped coding connection and optional read-only CI access."""
    if client not in NAMES:
        raise ValueError(f"Unknown coding client: {client}")
    servers = json.loads(mission.mcp_config(task_id, allow_input))["mcpServers"]
    if with_ci:
        servers["kazeni-ci"] = _project_server(mission, "ci")
    if client == "codex":
        # JSON string/array literals also work in TOML with literal Unicode and escaped DEL.
        def literal(value):
            return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")

        return "\n\n".join(f"[mcp_servers.{name}]\ncommand = {literal(server['command'])}\n"
                            f"args = {literal(server['args'])}" for name, server in servers.items())
    if client == "solenta":
        return json.dumps([{"name": name, "transport": "stdio", **server}
                           for name, server in servers.items()], indent=2)
    return json.dumps({"mcpServers": servers}, indent=2)


def handoff(task_id):
    return (
        f"Use the kazeni MCP server for task {task_id}. Call list_tasks and stop if it returns "
        "anything other than this task. Once its state is running, call guest_exec with "
        "`git status --short` to check the guest checkout. Use Kazeni's guest tools for project "
        "files, changes, and tests."
    )


def _inspect_server(name, spec, task_id, timeout):
    # Forward the local path and state lookup inputs, without model or relay credentials.
    env = {key: os.environ[key] for key in ("PATH", "HOME", "XDG_STATE_HOME") if key in os.environ}
    try:
        process = subprocess.Popen(
            [spec["command"], *spec["args"]], cwd=Path.home(), env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise PreflightError("Could not start the exported command.") from exc

    deadline = time.monotonic() + timeout
    pending = bytearray()
    with process, selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)

        def send(method, request_id=None, **params):
            message = {"jsonrpc": "2.0", "method": method}
            if request_id is not None:
                message["id"] = request_id
            if params:
                message["params"] = params
            process.stdin.write(json.dumps(message).encode() + b"\n")
            process.stdin.flush()

        def reply(request_id):
            while b"\n" not in pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise PreflightError("The exported command timed out.")
                data = os.read(process.stdout.fileno(), 4096)
                if not data:
                    raise PreflightError("The exported command exited before responding.")
                pending.extend(data)
                if len(pending) > mcp.MAX_MESSAGE_BYTES:
                    raise PreflightError("The exported command sent an oversized response.")
            line, _, rest = pending.partition(b"\n")
            pending[:] = rest
            message = json.loads(line.decode())
            if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                    or message.get("id") != request_id or not isinstance(message.get("result"), dict)):
                raise PreflightError("The exported command returned an invalid MCP response.")
            return message["result"]

        try:
            send("initialize", 1, protocolVersion=mcp.PROTOCOL_VERSIONS[0], capabilities={},
                 clientInfo={"name": "Kazeni Mission Control", "version": "0.62.0"})
            initialized = reply(1)
            info = initialized.get("serverInfo")
            if (initialized.get("protocolVersion") != mcp.PROTOCOL_VERSIONS[0]
                    or not isinstance(info, dict) or info.get("name") != name):
                raise PreflightError("The exported command returned an unexpected MCP identity.")
            send("notifications/initialized")
            send("tools/list", 2)
            tools = {tool["name"] for tool in reply(2)["tools"]}
            tasks = None
            if task_id is not None:
                send("tools/call", 3, name="list_tasks", arguments={})
                tasks = reply(3)["structuredContent"]["tasks"]
            return tools, tasks
        except OSError as exc:
            raise PreflightError("Communication with the exported command failed.") from exc
        except PreflightError:
            raise
        except (KeyError, TypeError, ValueError, RecursionError) as exc:
            raise PreflightError("The exported command returned an invalid MCP response.") from exc
        finally:
            try:
                process.stdin.close()
                process.wait(timeout=0.5)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()


def check_pool_client(mission, *, tasks=False, timeout=5):
    """Test tool discovery only. Even listing existing tasks can resume work."""
    from . import compute_pool
    from .studio_store import Store

    options = ["--tasks"] if tasks else []
    spec = _project_server(mission, "pool", *options)
    expected = {"kazeni_pool_preview"}
    if tasks:
        expected.update({"kazeni_pool_" + action for action in ("submit", "status", "list", "cancel", "patch")})
    tools, _ = _inspect_server("kazeni", spec, None, timeout)
    if tools != expected:
        raise PreflightError("The pool connection returned unexpected tool permissions.")

    commit = compute_pool._head(mission)
    policy = compute_pool.status(mission)
    current = policy.get("commit") == commit
    if tasks and not (current and policy.get("local")):
        raise PreflightError("Review and enable a controller model for this commit in Fleet → Compute pool "
                             "before exporting task tools.")
    steps = []
    if policy["enabled"] and not current:
        steps.append("The approved commit changed. Review this project again in Fleet → Compute pool.")
    elif not policy.get("workers"):
        steps.append("This project has no approved remote workers. Placement stays local.")
    if Store(mission.repo).status():
        steps.append("Review uncommitted changes. Only committed files can go to a worker.")
    if tasks:
        steps.append("Task tools can start billable work and read patches. Use only with a trusted client.")
    steps.extend([SETUP["t3"], "In a new session, call kazeni_pool_preview and verify the commit before submitting work."])
    return {"commit": commit, "tools": sorted(tools), "next_steps": steps,
            "configuration": {"mcpServers": {"kazeni-pool": spec}}}


def preflight(mission, task_id, client, *, allow_input=False, with_ci=False, timeout=5):
    """Run the generated commands and verify the selected MCP task and tool grants."""
    rendered = config(mission, task_id, client, allow_input, with_ci=with_ci)
    if client == "codex":
        servers = tomllib.loads(rendered)["mcp_servers"]
    elif client == "solenta":
        servers = {item["name"]: item for item in json.loads(rendered)}
    else:
        servers = json.loads(rendered)["mcpServers"]
    expected = {"kazeni", "kazeni-ci"} if with_ci else {"kazeni"}
    if servers.keys() != expected:
        raise PreflightError("The export contains unexpected MCP servers.")
    try:
        tools, tasks = _inspect_server("kazeni", servers["kazeni"], task_id, timeout)
        expected_tools = {tool["name"] for tool in (*mcp.TOOLS, *mcp.coding_tools(allow_input))}
        if tools != expected_tools:
            raise PreflightError("The exported tools do not match the selected permissions.")
        if (not isinstance(tasks, list) or len(tasks) != 1 or not isinstance(tasks[0], dict)
                or tasks[0].get("id") != task_id or tasks[0].get("mode") != "coding"):
            raise PreflightError("The connection did not return only the selected coding session.")
        state = tasks[0].get("state")
        if state not in OPEN_STATES:
            raise PreflightError("The selected VM is no longer open. Choose an active session.")
    except PreflightError as exc:
        raise PreflightError(f"Kazeni MCP · {exc}") from exc
    if with_ci:
        try:
            ci_tools, _ = _inspect_server("kazeni-ci", servers["kazeni-ci"], None, timeout)
            if ci_tools != CI_TOOLS:
                raise PreflightError("The exported tools do not match read-only CI access.")
        except PreflightError as exc:
            raise PreflightError(f"Kazeni CI MCP · {exc}") from exc
    return state


def configure(commands):
    clients = commands.add_parser("clients", help="export task-scoped MCP settings for coding clients")
    clients.add_argument("client", choices=NAMES)
    clients.add_argument("task", help="existing coding task ID")
    clients.add_argument("--state-dir", type=Path)
    clients.add_argument("--allow-input", action="store_true", help="enable guest keyboard and mouse tools")
    clients.add_argument("--with-ci", action="store_true", help="include read-only CI MCP tools")


def main(args):
    try:
        mission = Mission(args.repo, state_dir=args.state_dir)
        rendered = config(mission, args.task, args.client, args.allow_input, with_ci=args.with_ci)
    except (ValueError, LookupError, OSError) as exc:
        print(f"kazeni clients: {exc}", file=sys.stderr)
        return 1
    print(rendered)
    return 0
