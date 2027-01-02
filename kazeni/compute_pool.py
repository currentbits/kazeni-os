"""Project approvals, placement forecasts and compute pool commands."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from . import agent_dispatch, gpu, host_pressure, peers, pool_placement, scheduler
from ._owner_store import DIR_FLAGS, check_private, read_json, write_json
from .studio_store import Store

POLICY = "compute-pool.json"
PENDING = "compute-pool-review.json"
MAX_WORKERS = 4
FRESH_SECONDS = 15
CONTROLLER_DISK_MIB = 512
TERMS = agent_dispatch.POOL_TERMS


@contextmanager
def _directory(mission):
    directory = mission._owner.tasks
    if directory.resolve().is_relative_to(mission.repo):
        raise PermissionError("Keep compute pool policy outside the checkout")
    fd = os.open(directory, DIR_FLAGS)
    try:
        check_private(fd, "directory", stat.S_ISDIR)
        yield fd
    finally:
        os.close(fd)


def _read(fd, name):
    try:
        data = read_json(fd, name, 65536)
    except FileNotFoundError:
        return None
    if (not isinstance(data, dict) or set(data) != {"version", "review", "commit", "workers", "local"}
            or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["review"], str) or not re.fullmatch(r"[a-f0-9]{32}", data["review"])
            or not isinstance(data.get("commit"), str) or not agent_dispatch.COMMIT.fullmatch(data["commit"])
            or not isinstance(data.get("workers"), list) or len(data["workers"]) > MAX_WORKERS
            or (not data["workers"] and data["local"] is None)):
        raise ValueError("Invalid compute pool policy. Disable it and review workers again.")
    local = data["local"]
    if local is not None and (not isinstance(local, dict) or local != _local(
            local.get("provider"), local.get("model"), local.get("model_destination"),
            local.get("max_turns"), local.get("lease"), data["commit"])):
        raise ValueError("Invalid local model policy")
    names = set()
    for row in data["workers"]:
        if (not isinstance(row, dict) or set(row) != set(TERMS)
                or not isinstance(row["worker"], str) or row["worker"] in names
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", row["worker"])
                or not isinstance(row["endpoint"], list) or len(row["endpoint"]) != 3
                or not isinstance(row["endpoint"][0], str) or type(row["endpoint"][2]) is not bool
                or type(row["endpoint"][1]) is not int or not 1 <= row["endpoint"][1] <= 65535
                or type(row["pool_version"]) is not int or row["pool_version"] != agent_dispatch.POOL_VERSION
                or not isinstance(row["grant_sha256"], str)
                or not agent_dispatch.FINGERPRINT.fullmatch(row["grant_sha256"])
                or not isinstance(row["model_destination"], str)
                or not isinstance(row["fingerprint"], str)
                or not agent_dispatch.FINGERPRINT.fullmatch(row["fingerprint"])):
            raise ValueError("Invalid reviewed worker. Disable the pool and review workers again.")
        destination = row["model_destination"]
        agent_dispatch.validate_grant(row["provider"], row["model"], [data["commit"]],
                                      endpoint=destination, max_agents=row["max_agents"],
                                      max_turns=row["max_turns"], lease=row["lease"])
        if agent_dispatch._model_destination(row["provider"], row["model"], destination) != destination:
            raise ValueError("Invalid reviewed model destination")
        names.add(row["worker"])
    return data


def _head(mission):
    commit = agent_dispatch._head(mission.repo)
    if not commit:
        raise ValueError("Review a project with a checked-out Git commit")
    return commit


def _terms(row):
    return {key: row[key] for key in TERMS}


def _probe(mission, expected, commit):
    start = time.monotonic()
    rows = agent_dispatch.pool_capacity(mission, list(expected), expected=expected)
    if _head(mission) != commit:
        raise ValueError("Project changed during the capacity check. Preview again.")
    # Bound age by the entire batch, including scheduling and TLS connection time.
    age = time.monotonic() - start
    for row in rows:
        row.update(age_s=round(age, 3), stale=age >= FRESH_SECONDS)
        row.pop("commits", None)
    return rows


def _local(provider, model, endpoint, max_turns, lease, commit):
    agent_dispatch.validate_grant(provider, model, [commit], endpoint=endpoint,
                                  max_turns=max_turns, lease=lease)
    destination = agent_dispatch._model_destination(provider, model, endpoint)
    if not destination:
        raise ValueError("Choose a supported local model destination")
    return dict(provider=provider, model=model, model_destination=destination,
                max_turns=max_turns, lease=lease)


def review(mission, workers, *, local_model=None, provider="local", endpoint="http://127.0.0.1:11434/v1",
           max_turns=16, lease=3600):
    """Probe only named registrations and save a pending review, never an approval."""
    if (not workers and local_model is None) or len(workers) > MAX_WORKERS or len(set(workers)) != len(workers):
        raise ValueError(f"Select 1 to {MAX_WORKERS} distinct registered workers")
    commit = _head(mission)
    local = None if local_model is None else _local(provider, local_model, endpoint, max_turns, lease, commit)
    expected = {name: peers.destination(mission, name) for name in workers}
    rows = _probe(mission, expected, commit)
    for row in rows:
        if not row["compatible"] or row["stale"]:
            reason = "Worker capacity is stale" if row["stale"] else row["reason"]
            raise ValueError(f"Cannot approve {row['worker']}: {reason}")
    policy = dict(version=1, local=local, review=secrets.token_hex(16), commit=commit,
                  workers=[_terms(row) for row in rows])
    with _directory(mission) as fd, peers._lock(peers._directory(mission)):
        write_json(fd, PENDING, policy)
    return policy


def _destinations(policy):
    return {row["worker"]: (row["fingerprint"], tuple(row["endpoint"])) for row in policy["workers"]}


def enable(mission, review_id):
    """Consume the exact owner review. Every forecast rechecks its model policy."""
    with _directory(mission) as fd, peers._lock(peers._directory(mission)):
        policy = _read(fd, PENDING)
        if not policy or policy["review"] != review_id or _head(mission) != policy["commit"]:
            raise ValueError("Review the current commit and workers again")
        for name, pin in _destinations(policy).items():
            if peers.destination(mission, name) != pin:
                raise ValueError("Registration changed. Review workers again.")
        os.replace(PENDING, POLICY, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    return dict(enabled=True, **policy)


def disable(mission):
    with _directory(mission) as fd, peers._lock(peers._directory(mission)):
        for name in (PENDING, POLICY):
            try:
                os.unlink(name, dir_fd=fd)
            except FileNotFoundError:
                pass
        os.fsync(fd)
    return dict(enabled=False)


def status(mission):
    with _directory(mission) as fd:
        policy = _read(fd, POLICY)
    return dict(enabled=True, **policy) if policy else dict(enabled=False)


def _controller_hold(local):
    """Keep enough headroom to journal and supervise newly offloaded work."""
    memory = local.get("available_mib", scheduler.CONTROLLER_MIB)
    if memory < scheduler.CONTROLLER_MIB:
        return host_pressure.REASONS["headroom"]
    if local["reason"] == host_pressure.REASONS["severe_memory"]:
        return local["reason"]
    disk = local.get("disk_free_mib", CONTROLLER_DISK_MIB)
    if disk is None or disk < CONTROLLER_DISK_MIB:
        return f"Waiting for {CONTROLLER_DISK_MIB} MiB free disk space for pool supervision"
    return None


def _worker_capacity(mission, policy, commit):
    rows = _probe(mission, _destinations(policy), commit)
    if status(mission) != policy:
        raise ValueError("Pool settings changed during the capacity check. Preview again.")
    for row, approved in zip(rows, policy["workers"], strict=True):
        row["approved"] = True
        if row["compatible"] and _terms(row) != approved:
            row.update(compatible=False, approved=False, accepting=False, available=0,
                       reason="Worker policy changed. Review again.")
    return rows


def preview(mission, *, committed_only=False, local_only=False, device_model=False,
            gpu_policy="any", min_vram_mib=0):
    """An advisory forecast for one coding VM. Never accepts a prompt or starts work."""
    commit = _head(mission)
    dirty = bool(Store(mission.repo).status())
    options = dict(gpu_policy=gpu_policy, min_vram_mib=min_vram_mib)
    policy = None if local_only else status(mission)
    if policy and policy.get("local"):
        device_model = device_model or policy["local"]["provider"] == "device"
    local = pool_placement.local_capacity(mission, device_model=device_model, **options)
    enabled = bool(policy and policy["enabled"])
    context = dict(commit=commit, dirty=dirty, enabled=enabled, local=local)
    if dirty and not committed_only:
        return dict(context, decision="blocked", worker=None, workers=[],
                    reason="Uncommitted changes would be omitted. Review HEAD and use --committed-only.")
    rows = []
    if enabled and not local["blocked"]:
        if policy["commit"] != commit:
            return dict(context, decision="blocked", worker=None, workers=[],
                        reason="Project commit changed. Review the pool again or use --local-only.")
        if policy["workers"]:
            hold = _controller_hold(local)
            if not local["available"] and hold:
                return dict(context, decision="wait", worker=None, workers=[], reason=hold)
            if not hold:
                rows = _worker_capacity(mission, policy, commit)
    return dict(context, **pool_placement.choose(local, rows, **options))


def configure(commands):
    parser = commands.add_parser("pool", help="review a compute pool or place a coding VM")
    parser.add_argument("--state-dir", type=Path)
    actions = parser.add_subparsers(dest="pool_action", required=True)
    check = actions.add_parser("review", help="probe named workers and review their model destinations")
    check.add_argument("--worker", action="append", default=[])
    check.add_argument("--local-model", help="enable task submissions with this controller model")
    check.add_argument("--provider", choices=("local", "device", "openai", "anthropic"), default="local")
    check.add_argument("--endpoint", default="http://127.0.0.1:11434/v1")
    check.add_argument("--max-turns", type=int, default=16)
    check.add_argument("--lease", type=int, default=3600)
    actions.add_parser("enable", help="approve a review for this project and commit").add_argument("review")
    actions.add_parser("disable", help="forget pool approval and pending review")
    actions.add_parser("status", help="show local approval without contacting workers")
    show = actions.add_parser("preview", help="forecast one task without reserving capacity")
    show.add_argument("--committed-only", action="store_true", help="acknowledge that local edits are omitted")
    show.add_argument("--local-only", action="store_true", help="do not contact any workers")
    show.add_argument("--device-model", action="store_true", help="include local inference in the host budget")
    gpu.arguments(show)
    server = actions.add_parser("mcp", help="serve the project on stdio, read-only by default")
    server.add_argument("--tasks", action="store_true", help="allow explicit assignments and patch retrieval")
    client = actions.add_parser("check-client", help="test and print project MCP settings for T3 Code")
    client.add_argument("--tasks", action="store_true", help="include task tools for a reviewed project")
    submit = actions.add_parser("submit", help="place one coding assignment")
    submit.add_argument("request_id", help="32 lowercase hexadecimal characters, reuse on retry")
    submit.add_argument("--commit", required=True)
    submit.add_argument("--title", default="")
    submit.add_argument("--timeout", type=int, default=600, help="placement deadline in seconds")
    submit.add_argument("--local-only", action="store_true")
    submit.add_argument("--committed-only", action="store_true")
    submit.add_argument("--prompt", required=True)
    gpu.arguments(submit)
    actions.add_parser("list", help="show project assignments")
    for action in ("show", "cancel", "patch"):
        actions.add_parser(action).add_argument("request_id")


def main(args):
    from .mission import Mission

    mission = Mission(args.repo, state_dir=args.state_dir)
    action = args.pool_action
    if action == "mcp":
        from .pool_mcp import serve_stdio
        return serve_stdio(mission, tasks=args.tasks)
    if action == "check-client":
        from .clients import check_pool_client
        result = check_pool_client(mission, tasks=args.tasks)
    elif action == "review":
        result = review(mission, args.worker, local_model=args.local_model, provider=args.provider,
                        endpoint=args.endpoint, max_turns=args.max_turns, lease=args.lease)
    elif action == "enable":
        result = enable(mission, args.review)
    elif action == "disable":
        result = disable(mission)
    elif action == "status":
        result = status(mission)
    elif action == "preview":
        result = preview(mission, committed_only=args.committed_only, local_only=args.local_only,
                         device_model=args.device_model, gpu_policy=args.gpu, min_vram_mib=args.min_vram_mib)
    else:
        from . import pool_jobs
        if action == "submit":
            result = pool_jobs.submit(mission, args.request_id, args.prompt, commit=args.commit,
                                      title=args.title, timeout=args.timeout, local_only=args.local_only,
                                      committed_only=args.committed_only, gpu_policy=args.gpu,
                                      min_vram_mib=args.min_vram_mib)
        elif action == "list":
            result = pool_jobs.records(mission)
        else:
            method = {"show": pool_jobs.status, "cancel": pool_jobs.cancel, "patch": pool_jobs.patch}[action]
            result = method(mission, args.request_id)
    print(json.dumps(result, indent=2))
    return 0
