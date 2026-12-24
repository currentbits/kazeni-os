"""Command line for the independent Kazeni CI engine and Forgejo relay."""
import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import time

from . import ci_services, forgejo
from .ci import CI, DEFAULT_WORKFLOW, plan, revision, workflow_blob
from .controller import IMAGE


def configure(commands):
    ci = commands.add_parser("ci", help="plan and run native workflows in disposable VMs")
    ci.add_argument("--state-dir", type=Path)
    actions = ci.add_subparsers(dest="ci_action", required=True)
    actions.add_parser("list")
    cache = actions.add_parser("artifact-cache", help="manage this project's downloaded remote CI artifacts")
    cache_actions = cache.add_subparsers(dest="cache_action", required=True)
    cache_actions.add_parser("inspect", help="show cache usage and limits")
    cache_actions.add_parser("clear", help="delete cached copies for this project")
    caches = actions.add_parser("caches", help="manage the caches that this project's jobs share between runs")
    caches_actions = caches.add_subparsers(dest="caches_action", required=True)
    caches_actions.add_parser("list", help="show every entry, its size and its last use")
    for name, text in (("show", "show one entry"), ("remove", "delete one entry")):
        caches_actions.add_parser(name, help=text).add_argument("id", help="an entry ID or its first characters")
    caches_actions.add_parser("clear", help="delete every entry that no queued or running job uses")
    images = actions.add_parser("images", help="manage the Windows runner images on this computer")
    image_actions = images.add_subparsers(dest="image_action", required=True)
    image_actions.add_parser("list", help="show each image, its tools and the days its evaluation has left")
    guided = image_actions.add_parser("setup", help="build an image from Windows media that you downloaded, step by step")
    guided.add_argument("--windows-iso", type=Path, metavar="ISO", help="your Windows Server installation media")
    guided.add_argument("--virtio-iso", type=Path, metavar="ISO", help="your virtio-win driver media")
    guided.add_argument("--output", type=Path, metavar="IMAGE.qcow2", help="where to keep the finished image")
    guided.add_argument("--name", default="windows-server-2022", help="name to register (default: %(default)s)")
    guided.add_argument("--tools", help="none, all, or a comma-separated list of build tools to add")
    guided.add_argument("--accept-microsoft-terms", action="store_true",
                        help="you have read and accept Microsoft's licence terms for this Windows edition")
    guided.add_argument("--accept-visual-studio-terms", action="store_true",
                        help="you have read and accept Microsoft's terms for Visual Studio Build Tools (for cpp)")
    add = image_actions.add_parser("add", help="register a prepared image, or register it again after it changed")
    add.add_argument("name")
    add.add_argument("path", type=Path)
    for name, text in (("show", "show one image"), ("default", "use this image for new Windows jobs"),
                       ("remove", "forget an image and keep its file")):
        image_actions.add_parser(name, help=text).add_argument("name")
    containers = actions.add_parser("containers", help="approve container images for the CI jobs of this project")
    container_actions = containers.add_subparsers(dest="container_action", required=True)
    container_actions.add_parser("list", help="show every approved image")
    for name, text in (("show", "show one image and its default command, ports and health check"),
                       ("add", "approve an image from a docker-archive or OCI archive file"),
                       ("pull", "download a public image from its registry and approve it"),
                       ("remove", "forget an image and delete files that nothing else needs")):
        container = container_actions.add_parser(name, help=text)
        container.add_argument("reference", help="for example postgres:17")
        if name == "add":
            container.add_argument("path", type=Path, help="file from docker save, podman save or skopeo copy")
    for action in ("api", "mcp"):
        service = actions.add_parser(action, help="serve repository-scoped CI operations")
        service.add_argument("--allow-run", action="store_true", help="permit run, retry and cancellation")
        service.add_argument("--image", type=Path, default=IMAGE)
        if action == "api":
            service.add_argument("--socket", type=Path)
    analyzer = actions.add_parser("analyze", help="inspect a committed GitHub Actions workflow without executing it")
    analyzer.add_argument("workflow", help="filename under .github/workflows/")
    analyzer.add_argument("--ref", default="HEAD")
    importer = actions.add_parser("import", help="translate a committed GitHub Actions workflow without executing it")
    importer.add_argument("workflow", help="filename under .github/workflows/")
    importer.add_argument("--ref", default="HEAD")
    importer.add_argument("--output", metavar="NAME.yml", help="write a new file in .kazeni/workflows/")
    importer.add_argument("--partial", action="store_true",
                          help="replace parts that cannot be translated with steps that fail")
    importer.add_argument("--json", action="store_true", help="print the YAML and the report as one JSON document")
    for action in ("plan", "run", "forgejo", "status", "logs", "cancel", "wait", "artifact", "retry"):
        cmd = actions.add_parser(action)
        if action in ("plan", "run", "forgejo"):
            cmd.add_argument("workflow", nargs="?", default=DEFAULT_WORKFLOW)
        else:
            cmd.add_argument("id")
        if action in ("plan", "run"):
            cmd.add_argument("--ref", default="HEAD")
        if action in ("run", "forgejo", "retry"):
            cmd.add_argument("--image", type=Path, default=IMAGE)
        if action == "retry":
            cmd.add_argument("--failed", action="store_true",
                             help="reuse successful jobs and rerun the others and those that ran after a failure")
        if action == "logs":
            cmd.add_argument("--job")
            cmd.add_argument("--follow", "-f", action="store_true", help="stream step output until the run closes")
        if action == "artifact":
            cmd.add_argument("job")
            cmd.add_argument("name")
            cmd.add_argument("--output", type=Path, required=True)
        if action == "forgejo":
            cmd.add_argument("--repository", required=True, help="allowlisted owner/repository")
            cmd.add_argument("--workflow-ref", required=True, help="trusted local workflow revision")
            cmd.add_argument("--headers", type=Path, required=True)
            cmd.add_argument("--body", type=Path, required=True)
            cmd.add_argument("--report-url", help="explicit Forgejo base URL for commit statuses")
    send = actions.add_parser("dispatch", help="run a workflow on registered workers")
    send.add_argument("workflow", nargs="?", default=DEFAULT_WORKFLOW)
    send.add_argument("--ref", default="HEAD")
    send.add_argument("--workflow-ref", help="local revision whose workflow definition to expect")
    send.add_argument("--worker", action="append", required=True,
                      help="registered worker; repeat to list eligible workers in preference order")
    send.add_argument("--distributed", action="store_true",
                      help="place individual jobs on eligible workers; --ref must be a reviewed full commit SHA")
    send.add_argument("--wait", action="store_true", help="wait for the remote outcome")
    remote = actions.add_parser("remote", help="inspect and control dispatched runs")
    remote_actions = remote.add_subparsers(dest="remote_action", required=True)
    remote_actions.add_parser("list")
    for name in ("status", "logs", "cancel", "wait", "artifact", "resume"):
        cmd = remote_actions.add_parser(name)
        cmd.add_argument("id")
        if name == "resume":
            cmd.add_argument("--wait", action="store_true", help="wait for the resumed dispatch")
        if name == "logs":
            cmd.add_argument("--job")
        if name == "artifact":
            cmd.add_argument("job")
            cmd.add_argument("name")
            cmd.add_argument("--output", type=Path, required=True)
    # Internal: the coordinator a worker starts for an accepted dispatch.
    internal = actions.add_parser("dispatched")
    internal.add_argument("claim")
    internal.add_argument("--image", type=Path, default=IMAGE)
    scheduler = actions.add_parser("distributed")
    scheduler.add_argument("id")
    scheduler.add_argument("lock_fd", type=int)


def show(value):
    print(json.dumps(value), flush=True)


def summary(run):
    result = dict(id=run["id"], state=run["state"], commit=run["commit"], name=run["workflow"]["name"],
                  jobs={n: job["state"] for n, job in run["jobs"].items()})
    if reused := {n: job["reused_from"] for n, job in run["jobs"].items() if job.get("reused_from")}:
        result["reused"] = reused
    if caches := {n: [dict(key=c["key"], restored=c["entry"]["key"] if c.get("entry") and c["hit"] != "none" else None,
                           save=c["save"]) for c in job["cache"]]
                  for n, job in run["jobs"].items() if job.get("cache")}:
        result["caches"] = caches
    return result


def delivery(engine, args):
    body, headers = forgejo.read_delivery(args.headers, args.body)
    secret = os.environ.get("KAZENI_FORGEJO_SECRET", "").encode()
    try:
        event = forgejo.verify(body, headers, secret, args.repository)
    except forgejo.Ignored as exc:
        show(dict(state="ignored", reason=str(exc)))
        return None
    manifest = plan(engine.owner.repo, event["commit"], args.workflow, workflow_ref=args.workflow_ref)
    if manifest["commit"] != event["commit"]:
        raise ValueError("The mirror does not contain this exact commit")
    if event["event"] not in manifest["workflow"]["triggers"]:
        show(dict(state="ignored", reason="Trigger disabled"))
        return None
    if args.report_url and not os.environ.get("KAZENI_FORGEJO_TOKEN"):
        raise ValueError("Reporting requires KAZENI_FORGEJO_TOKEN")
    claims = engine.runs / "deliveries"
    if not forgejo.claim(claims, event):
        show(dict(state="duplicate", delivery=event["delivery"]))
        return None
    # The signature covers the body, but the delivery ID comes from a header.
    # Bind the accepted payload too so changing that ID cannot replay a job.
    try:
        os.link(claims / (event["delivery"] + ".json"), claims / hashlib.sha256(body).hexdigest())
    except FileExistsError:
        show(dict(state="duplicate", delivery=event["delivery"]))
        return None
    return manifest, event


def execute(engine, manifest, *, event=None, report_url=None, retry_of=None, failed_only=False):
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    def report(state, message):
        if report_url:
            forgejo.post_status(report_url, os.environ["KAZENI_FORGEJO_TOKEN"], event, state, message)

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        report("pending", "Kazeni CI queued")
        try:
            result = engine.run(manifest, event=event, notify=lambda r: show(summary(r)),
                                cancelled=lambda: stopped, retry_of=retry_of, failed_only=failed_only)
        except Exception:
            report("error", "Kazeni CI could not complete the run")
            raise
        state = result["state"]
        report({"success": "success", "failed": "failure", "cancelled": "error"}[state],
               f"Kazeni CI {state} · {result['id']}")
        return 0 if state == "success" else 1
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old)


def images(engine, args):
    from . import windows_images
    base = engine.owner.tasks.parent
    if args.image_action == "list":
        show(windows_images.listing(base))
    elif args.image_action == "setup":
        from . import windows_setup
        try:
            windows_setup.setup(base, name=args.name, windows_iso=args.windows_iso, virtio_iso=args.virtio_iso,
                                output=args.output, tools=args.tools, accept_microsoft=args.accept_microsoft_terms,
                                accept_studio=args.accept_visual_studio_terms)
        except (ValueError, KeyboardInterrupt) as exc:
            print("\n" + (str(exc) or "Setup stopped. Nothing was built."), file=sys.stderr)
            return 1
    elif args.image_action == "add":
        show(windows_images.add(base, args.name, args.path))
    else:
        show(dict(show=windows_images.show, default=windows_images.set_default,
                  remove=windows_images.remove)[args.image_action](base, args.name))
    return 0


def containers(engine, args):
    from . import ci_containers
    project = engine.owner.tasks
    if args.container_action == "list":
        show(ci_containers.listing(project))
        return 0
    engine.list()  # This closes runs whose coordinator is gone, so that they hold no image.
    if args.container_action == "add":
        show(ci_containers.add(project, args.reference, args.path))
    else:
        show(dict(show=ci_containers.show, pull=ci_containers.pull,
                  remove=ci_containers.remove)[args.container_action](project, args.reference))
    return 0


def warn(engine, manifest):
    """Mention an expiring or undescribed image after a run. The first output line is always the run."""
    if any(job["runs_on"] == "windows-x64" for job in manifest["workflow"]["jobs"].values()):
        from . import windows_images
        if (row := windows_images.current(engine.owner.tasks.parent)) and row["message"]:
            print("Warning: " + row["message"], file=sys.stderr)


def main(args):
    action = args.ci_action
    if action == "analyze":
        from .compat import analyze
        commit = revision(args.repo, args.ref)
        raw = workflow_blob(args.repo, commit, ".github/workflows", args.workflow)
        show(dict(commit=commit, filename=args.workflow, **analyze(raw)))
        return 0
    if action == "import":
        from . import actions_import
        result = actions_import.import_committed(args.repo, args.workflow, args.ref, partial=args.partial)
        if not args.json:
            print(actions_import.describe(result), file=sys.stderr)
        if args.output and result["yaml"]:
            result["output"] = actions_import.save(args.repo, args.output, result["yaml"])
            if not args.json:
                print("\nSaved " + result["output"], file=sys.stderr)
        elif result["yaml"] and not args.json:
            print(result["yaml"], end="")
        if args.json:
            show(result)
        return 0 if result["yaml"] else 1
    if action == "plan":
        manifest = plan(args.repo, args.ref, args.workflow)
        from . import ci_containers
        if ci_containers.wanted(manifest["workflow"]["jobs"]):
            ci_containers.resolve(CI(args.repo, state_dir=args.state_dir).owner.tasks, manifest["workflow"]["jobs"])
        show(ci_services.public(manifest))
        return 0
    engine = CI(args.repo, state_dir=args.state_dir, image=getattr(args, "image", IMAGE))
    if action == "artifact-cache":
        from . import artifact_cache
        show(artifact_cache.inspect(engine, clear=args.cache_action == "clear"))
        return 0
    if action == "caches":
        from . import ci_cache
        show(dict(list=lambda: ci_cache.listing(engine.owner), clear=lambda: ci_cache.remove(engine.owner),
                  show=lambda: ci_cache.show(engine.owner, args.id),
                  remove=lambda: ci_cache.remove(engine.owner, args.id))[args.caches_action]())
        return 0
    if action == "images":
        return images(engine, args)
    if action == "containers":
        return containers(engine, args)
    if action in ("dispatch", "remote", "dispatched", "distributed"):
        return remote(engine, args)
    if action in ("api", "mcp"):
        from . import ci_api
        if action == "api":
            ci_api.serve(engine, allow_run=args.allow_run, socket_path=args.socket)
        else:
            ci_api.serve_mcp(engine, allow_run=args.allow_run)
        return 0
    if action == "run":
        manifest = plan(args.repo, args.ref, args.workflow)
        code = execute(engine, manifest)
        warn(engine, manifest)
        return code
    if action == "forgejo":
        verified = delivery(engine, args)
        if not verified:
            return 0
        manifest, event = verified
        return execute(engine, manifest, event=event, report_url=args.report_url)
    if action == "list":
        show([summary(run) for run in engine.list()])
    elif action == "logs":
        read = engine.follow if args.follow else engine.logs
        for line in read(args.id, args.job):
            print(line, flush=True)
    elif action == "artifact":
        data = engine.artifact(args.id, args.job, args.name)
        with args.output.open("xb") as target:
            target.write(data)
    elif action == "retry":
        old = engine.status(args.id)
        if old["state"] == "running":
            raise ValueError("Run is still active")
        manifest = plan(args.repo, old["commit"], old["filename"], workflow_ref=old["workflow_commit"])
        if manifest["workflow_sha256"] != old["workflow_sha256"]:
            raise ValueError("Workflow changed")
        # A local replay cannot publish a check or consume another webhook.
        return execute(engine, manifest, event=old["event"], retry_of=args.id, failed_only=args.failed)
    elif action == "wait":
        while True:
            run = engine.status(args.id)
            if run["state"] != "running":
                show(summary(run))
                return 0 if run["state"] == "success" else 1
            time.sleep(.5)
    elif action == "status":
        show(ci_services.public(engine.status(args.id)))
    elif action == "cancel":
        show(summary(engine.cancel(args.id)))
    return 0


def remote(engine, args):
    from . import ci_dispatch
    from . import ci_distributed

    if args.ci_action == "dispatched":
        return ci_dispatch.run_dispatched(engine, args.claim)
    if args.ci_action == "distributed":
        return ci_distributed.coordinate(engine, args.id, args.lock_fd)
    if args.ci_action == "dispatch":
        if args.distributed and not ci_dispatch.COMMIT.fullmatch(args.ref):
            raise ValueError("Per-job dispatch requires --ref with the reviewed full commit SHA")
        manifest = plan(args.repo, args.ref, args.workflow, workflow_ref=args.workflow_ref)
        if args.distributed:
            if manifest["commit"] != args.ref:
                raise ValueError("The reviewed commit is unavailable in this repository")
            record = ci_distributed.create(engine, manifest, args.worker)
            show(record)
            ci_distributed.resume(engine, record["id"])
        else:
            try:
                record = ci_dispatch.dispatch(engine, manifest, args.worker)
            except ci_dispatch.Ambiguous as exc:
                show(exc.record)
                print(str(exc), file=sys.stderr)
                return 2
            show(record)
        if not args.wait:
            return 0
        args.id = record["id"]
        args.remote_action = "wait"
    action = args.remote_action
    if action == "list":
        show(ci_dispatch.records(engine))
        return 0
    record = ci_dispatch.load(engine, args.id)
    service = ci_distributed if record.get("kind") == "distributed" else ci_dispatch
    if action == "resume":
        ci_distributed.resume(engine, args.id)
        if not args.wait:
            show(ci_distributed.status(engine, args.id))
            return 0
        action = "wait"
    if action == "status":
        show(service.status(engine, args.id))
    elif action == "cancel":
        show(service.cancel(engine, args.id))
    elif action == "wait":
        record = service.wait(engine, args.id)
        show(record)
        if record["state"] in {"blocked", "interrupted"}:
            return 2
        return 0 if record["state"] == "success" else 1
    elif action == "logs":
        for line in service.logs(engine, args.id, args.job):
            print(line, flush=True)
    elif action == "artifact":
        data = service.artifact(engine, args.id, args.job, args.name)
        with args.output.open("xb") as target:
            target.write(data)
    return 0
