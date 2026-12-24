"""Private, project-scoped browser gateway and worker operations."""
import base64
from contextlib import closing, contextmanager, suppress
import hashlib
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import secrets
import socket
from socketserver import ThreadingUnixStreamServer
import sqlite3
import subprocess
import threading
import time

from . import ci, coding, desktop_stream, peers, remote_models, remote_projects
from .ci_api import _pairs
from .controller import ROOT, TASK_ID, Controller, reserve
from .mission import Mission

READ_SECONDS = 20  # for the headers and body of one browser request
SCOPE = {"status": "status", "frame": "view", "cancel": "manage", "launch": "manage",
         "approve": "approve", "deny": "approve", "take": "control", "release": "control",
         "key": "control", "click": "control", "type": "control"}
FIELDS = {"status": (), "launch": ("mode", "commit"), "frame": ("task",), "cancel": ("task",),
          "take": ("task",), "release": ("task",), "key": ("task", "key"),
          "click": ("task", "x", "y"), "type": ("task", "text"),
          "approve": ("task", "package", "request_id"), "deny": ("task", "package", "request_id")}
STUDIO_SCOPES = ("studio", "reply", "agent", "files", "edit", "terminal", "review", "apply",
                 "git", "index", "commit", "objectives", "branch", "publish", "backlog", "budget", "recover",
                 "resources")
BODY_LIMITS = {"studio_plan_publish": 262144, "studio_publish": 262144,
               "studio_plan_objective": 65536, "studio_start_objective": 65536,
               "studio_git_diff": 32768, "studio_git_update_index": 32768,
               "studio_git_review_commit": 65536, "studio_git_commit": 65536,
               "studio_save_file": 1024 * 1024, "studio_reply": 32768, "studio_terminal": 32768,
               "studio_plan_agent": 65536, "studio_create_agent": 65536, "studio_read_file": 32768}
ASSETS = {"/objectives.css": ("objectives.css", "text/css"), "/objectives.js": ("objectives.js", "text/javascript"),
          "/hub.css": ("hub.css", "text/css"), "/hub.js": ("hub.js", "text/javascript"),
          "/workbench.js": ("workbench.js", "text/javascript"),
          "/workbench.css": ("workbench.css", "text/css"),
          "/studio": ("studio.html", "text/html; charset=utf-8"),
          "/studio.css": ("studio.css", "text/css"), "/studio.js": ("studio.js", "text/javascript"),
          "/studio-desktop.js": ("studio-desktop.js", "text/javascript"),
          "/studio-desktop.css": ("studio-desktop.css", "text/css"),
          "/": ("index.html", "text/html; charset=utf-8"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript"), "/fox.webp": ("fox.webp", "image/webp"),
          "/kazeni.svg": ("kazeni.svg", "image/svg+xml"), "/manrope.woff2": ("manrope.woff2", "font/woff2")}


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def audit(mission, actor, action, target, result):
    # No request bodies, login headers, credentials, frames, key names or text.
    event = dict(at=int(time.time()), actor=actor, op=action, target=target, result=result)
    with (mission._owner.tasks / "access.jsonl").open("ab") as stream:
        stream.write(json.dumps(event).encode() + b"\n")


def validate(request, scopes):
    if not isinstance(request, dict) or not isinstance(request.get("op"), str):
        raise ValueError("Invalid request")
    op = request["op"]
    if op not in SCOPE or SCOPE[op] not in scopes:
        raise PermissionError("Insufficient scope")
    if set(request) != {"op", *FIELDS[op]}:
        raise ValueError("Unexpected arguments")
    if "task" in request and not (isinstance(request["task"], str) and TASK_ID.fullmatch(request["task"])):
        raise ValueError("Invalid task")
    if op in ("approve", "deny"):
        if (request["package"] not in coding.PACKAGES or not isinstance(request["request_id"], str)
                or not re.fullmatch("[a-f0-9]{32}", request["request_id"])):
            raise ValueError("Invalid package request")
    if op in coding.INPUT:
        coding.validate(op, {k: v for k, v in request.items() if k not in ("op", "task")})
    return op


def standalone(item):
    return not any(item.get(k) for k in ("fleet_id", "parent_id", "children", "delegated_from"))


def control_state(item, actor):
    holder = item.get("operator")
    return "mine" if holder == actor else "busy" if holder else "free"


def validate_stream(request, scopes):
    if "view" not in scopes:
        raise PermissionError("The worker owner needs to grant this controller desktop viewing.")
    if (set(request) != {"op", "task", "_task", "_device"} or request["op"] != desktop_stream.OP
            or request["task"] != request["_task"]
            or not all(isinstance(request[key], str) and TASK_ID.fullmatch(request[key])
                       for key in ("task", "_device"))):
        raise ValueError("Invalid desktop stream request")
    return request["task"], request["_device"]


def desktop_status(mission, task, actor, scopes):
    item = mission._owner.status(task)
    if item.get("mode") != "coding" or not standalone(item):
        raise ValueError("This session is unavailable as a standalone coding desktop.")
    if item.get("state") != "running":
        raise ValueError("The coding desktop is no longer running.")
    return {"can_control": "control" in scopes, "control": control_state(item, actor)}


def snapshot(mission, actor, bound, scopes):
    tasks = []
    for item in mission._owner.list_tasks():
        if item.get("mode") == "ci" or (bound and item["id"] != bound):
            continue
        row = {k: item.get(k) for k in ("id", "state", "outcome", "mode", "commit", "expires_at",
                                        "paused", "pending_package", "request_id", "waiting")}
        row["standalone"] = standalone(item)
        row["control"] = control_state(item, actor)
        tasks.append(row)
        if len(tasks) == 40:
            break
    runs = [] if bound else [dict(id=r["id"], name=r["workflow"]["name"], commit=r["commit"],
                                  state=r["state"]) for r in mission.ci_runs()[:10]]
    return dict(repo=mission.repo.name, commit=ci.revision(mission.repo, "HEAD"),
                resources=mission.resources(), tasks=tasks, runs=runs, scopes=sorted(scopes),
                desktop_stream=desktop_stream.VERSION)


def operate(mission, request, scopes, actor, *, live_until=None):
    """Only these operations cross a machine boundary. Never relay an inbound RPC."""
    request = dict(request)
    device = request.pop("_device", "")
    bound = request.pop("_task", None)
    if device:
        if not isinstance(device, str) or not TASK_ID.fullmatch(device):
            raise ValueError("Invalid device")
        actor += "/" + device
    if bound is not None and (not isinstance(bound, str) or not TASK_ID.fullmatch(bound)):
        raise ValueError("Invalid session")
    op = validate(request, scopes)
    task = request.get("task")
    if bound and op != "status" and task != bound:
        raise PermissionError("Outside grant")
    if op == "status":
        return snapshot(mission, actor, bound, scopes)
    if task:
        status = mission._owner.status(task)
        if status["mode"] not in ("report", "coding"):
            raise PermissionError("Not a desktop")
    if live_until is not None:
        desktop_status(mission, task, actor, scopes)
    if op == "frame":
        if status["state"] != "running":
            raise ValueError("Desktop no longer live")
        frame = mission.screenshot(task)
        if not frame or len(frame) > 4 * 1024 * 1024 or not frame.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Frame unavailable")
        return {"png": base64.b64encode(frame).decode("ascii")}

    audit(mission, actor, op, task or "HEAD", "requested")
    try:
        if op == "launch":
            if request["mode"] not in ("report", "coding"):
                raise ValueError("Invalid mode")
            # Submit precisely the revision displayed for review, even if HEAD moves.
            controller = Controller(mission.repo, image=mission.image, state_dir=mission.state_dir,
                                    coding=request["mode"] == "coding", lease=900)
            commit = controller.prepare()
            if commit != request["commit"]:
                raise ValueError("Project revision changed")
            with reserve(controller.tasks.parent) as slot:
                task = controller._start(commit, slot)["id"]
            result = {"id": task}
        elif op == "cancel":
            if status.get("children") or status.get("fleet_id"):
                raise PermissionError("Use the local fleet owner")
            mission.cancel(task)
            result = {"ok": True}
        else:
            params = {k: v for k, v in request.items() if k not in ("op", "task")}
            if live_until is not None:
                params["live_until"] = live_until
            result = coding.operator_action(mission._owner, task, actor, op, **params)
    except Exception:
        audit(mission, actor, op, task, "failed")
        raise
    audit(mission, actor, op, task, "accepted" if result.get("ok", True) else "rejected")
    return result


def _public(result):
    """Host pressure has its own browser scope, so ordinary project summaries leave it out."""
    for row in (result, *(result.get("projects") or ())):
        if isinstance(row, dict) and isinstance(row.get("resources"), dict):
            row["resources"].pop("pressure", None)
    return result


class Unauthorized(PermissionError):
    pass


class WrongClient(ValueError):
    """Keep the one-time invitation usable on its intended page."""


class Gateway:
    def __init__(self, mission):
        from .remote_studio import BrowserStudio
        self.studio = BrowserStudio()
        self.mission = mission
        if mission._owner.tasks.resolve().is_relative_to(mission.repo):
            raise PermissionError("Keep the device registry outside the checkout")
        self.db = mission._owner.tasks / "access.sqlite"
        with self.connect() as db:
            self.db.chmod(0o600)
            db.execute("BEGIN IMMEDIATE")
            remote_projects.initialize(db)
            db.execute("""CREATE TABLE IF NOT EXISTS browser_models (
                       device TEXT PRIMARY KEY, model TEXT NOT NULL, endpoint TEXT NOT NULL)""")
            if "provider" not in {r["name"] for r in db.execute("PRAGMA table_info(browser_models)")}:
                db.execute("ALTER TABLE browser_models ADD COLUMN provider TEXT NOT NULL DEFAULT 'local'")
            db.execute("""CREATE TABLE IF NOT EXISTS browser_remember (
                device TEXT PRIMARY KEY, until INTEGER NOT NULL, secret TEXT UNIQUE, host TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS grants (
                id TEXT PRIMARY KEY, login TEXT, worker TEXT, pin TEXT, scopes TEXT, task TEXT,
                challenge TEXT UNIQUE, deadline INTEGER, token TEXT UNIQUE, expires INTEGER)""")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def invite(self, login, worker="local", scopes=(), minutes=30, task=None, *, projects=(),
               model=None, endpoint=None, provider=None, remember_days=None):
        if not re.fullmatch(r"[!-~]{1,254}", login) or not 1 <= minutes <= 480:
            raise ValueError("Supply the exact Tailscale login and a duration of 1–480 minutes")
        if task is not None and not TASK_ID.fullmatch(task):
            raise ValueError("Supply a valid task ID")
        scopes = set(scopes) | {"status"}
        if (scopes.intersection(STUDIO_SCOPES) or projects) and "studio" not in scopes:
            raise ValueError("These permissions require Studio access")
        if "studio" in scopes and (worker != "local" or "approve" in scopes or (task and projects)):
            raise ValueError("Studio requires local projects. A task grant covers only the base project.")
        if not scopes <= set(peers.SCOPES + STUDIO_SCOPES) or ("control" in scopes and "view" not in scopes):
            raise ValueError("Only supported permissions are allowed. Control also requires view")
        if task and scopes.intersection({"agent", "files", "edit", "apply", "git", "index", "commit",
                                         "resources"}):
            raise ValueError("A task invitation cannot grant project access")
        if scopes.intersection({"backlog", "budget", "recover"}) and "objectives" not in scopes:
            raise ValueError("Backlog, objective spending and recovery require objectives")
        if "publish" in scopes and "branch" not in scopes:
            raise ValueError("Publishing requires branch access")
        if "branch" in scopes and "objectives" not in scopes:
            raise ValueError("Branch creation requires objectives")
        if "objectives" in scopes and not {"agent", "review"} <= scopes:
            raise ValueError("Objectives require agent and review permissions")
        if "edit" in scopes and "files" not in scopes:
            raise ValueError("Editing requires files")
        if "apply" in scopes and "review" not in scopes:
            raise ValueError("Applying requires review")
        if scopes.intersection({"index", "commit"}) and "git" not in scopes:
            raise ValueError("Index and commit permissions require Git access")
        if remember_days is not None and ("studio" not in scopes or type(remember_days) is not int
                                          or not 1 <= remember_days <= 30):
            raise ValueError("Remember Studio devices for 1–30 days")
        if "agent" in scopes:
            provider = "local" if provider is None else provider
            endpoint = remote_models.validate(provider, model, endpoint)
        elif model is not None or endpoint is not None or provider is not None:
            raise ValueError("Model settings require agent launch permission")
        pin = None if worker == "local" else peers.fingerprint(self.mission, worker)
        records = remote_projects.prepare(self.mission, projects) if "studio" in scopes else []
        now, device, code = int(time.time()), secrets.token_hex(12), secrets.token_urlsafe(24)
        with self.connect() as db:
            db.execute("INSERT INTO grants VALUES(?,?,?,?,?,?,?,?,NULL,?)",
                       (device, login, worker, pin, json.dumps(sorted(scopes)), task,
                        digest(code), now + 120, now + minutes * 60))
            remote_projects.save(db, device, records)
            if "agent" in scopes:
                db.execute("INSERT INTO browser_models(device,model,endpoint,provider) VALUES(?,?,?,?)",
                           (device, model, endpoint or "", provider))
            if remember_days:
                db.execute("INSERT INTO browser_remember(device,until) VALUES(?,?)",
                           (device, now + remember_days * 86400))
        audit(self.mission, device, "invite", worker, "created")
        return dict(id=device, code=code, valid_seconds=min(120, minutes*60))

    def grants(self):
        with self.connect() as db:
            rows = db.execute("""SELECT id, login, worker, scopes, task, expires,
                    (SELECT model FROM browser_models WHERE device=grants.id) AS model,
                    (SELECT provider FROM browser_models WHERE device=grants.id) AS provider,
                    (SELECT until FROM browser_remember WHERE device=grants.id) AS remember_until,
                    EXISTS(SELECT 1 FROM browser_remember WHERE device=grants.id AND secret IS NOT NULL) AS remembered,
                    token IS NOT NULL AS paired, deadline FROM grants
                    WHERE expires > ? AND (token IS NOT NULL OR deadline > ?)""", (time.time(), time.time()))
            grants = [dict(row, scopes=json.loads(row["scopes"])) for row in rows]
            for grant in grants:
                if "studio" in grant["scopes"]:
                    grant["projects"] = remote_projects.projects(db, grant["id"])
            return grants

    def revoke(self, device):
        with self.connect() as db:
            if not db.execute("DELETE FROM grants WHERE id=?", (device,)).rowcount:
                raise LookupError("Unknown device")
            remote_projects.remove(db, device)
            db.execute("DELETE FROM browser_models WHERE device=?", (device,))
            db.execute("DELETE FROM browser_remember WHERE device=?", (device,))
        self.studio.revoke(device)
        audit(self.mission, device, "revoke", None, "revoked")

    @staticmethod
    def _session(db, row, token, until):
        model = db.execute("SELECT model,provider FROM browser_models WHERE device=?", (row["id"],)).fetchone()
        return dict(token=token, worker=row["worker"], scopes=json.loads(row["scopes"]),
                    expires=until or row["expires"], task=row["task"], model=model["model"] if model else None,
                    provider=model["provider"] if model else None, remembered=until is not None, remember_until=until)

    def exchange(self, login, code, client=None):
        return self._exchange(login, code, client)[0]

    def _exchange(self, login, code, client, *, remember=False, host=None):
        if type(remember) is not bool or (remember and (client != "studio" or not host)):
            raise ValueError("Invalid remember option")
        if not isinstance(code, str) or not code:
            raise Unauthorized
        token = secrets.token_urlsafe(32)
        with self.connect() as db:
            now = time.time()
            row = db.execute("""UPDATE grants SET token=?, challenge=NULL WHERE challenge=? AND login=?
                AND deadline>? AND expires>? RETURNING id,worker,scopes,expires,task""",
                             (digest(token), digest(code), login, now, now)).fetchone()
            if not row:
                raise Unauthorized
            expected = "studio" if "studio" in json.loads(row["scopes"]) else "mission"
            if client is not None and client != expected:
                page = "Agent Studio" if expected == "studio" else "Remote Mission Control"
                raise WrongClient(f"Use this code on the {page} page.")
            secret = until = None
            if remember:
                candidate = secrets.token_urlsafe(32)
                saved = db.execute("""UPDATE browser_remember SET secret=?, host=?
                    WHERE device=? AND until>? RETURNING until""",
                                   (digest(candidate), host, row["id"], now)).fetchone()
                if saved:
                    secret, until = candidate, saved["until"]
                    db.execute("UPDATE grants SET expires=? WHERE id=?", (until, row["id"]))
            if not secret:
                db.execute("DELETE FROM browser_remember WHERE device=?", (row["id"],))
            result = self._session(db, row, token, until)
        audit(self.mission, row["id"], "pair", row["worker"], "remembered" if secret else "paired")
        return result, secret

    def resume(self, login, host, secret):
        # Rotate both credentials atomically. A stale tab cannot replay a saved review.
        token, replacement = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.connect() as db:
            now = time.time()
            saved = db.execute("""UPDATE browser_remember SET secret=?
                WHERE secret=? AND host=? AND until>? AND device IN
                    (SELECT id FROM grants WHERE login=? AND expires>? AND token IS NOT NULL)
                RETURNING device,until""", (digest(replacement), digest(secret), host, now, login, now)).fetchone()
            if not saved:
                raise Unauthorized
            row = db.execute("""UPDATE grants SET token=? WHERE id=?
                RETURNING id,worker,scopes,expires,task""", (digest(token), saved["device"])).fetchone()
            result = self._session(db, row, token, saved["until"])
        self.studio.revoke(row["id"])
        audit(self.mission, row["id"], "resume", row["worker"], "rotated")
        return result, replacement

    def grant(self, login, token):
        if not token:
            raise Unauthorized
        with self.connect() as db:
            row = db.execute("SELECT * FROM grants WHERE token=? AND login=? AND expires>?",
                             (digest(token), login, time.time())).fetchone()
        if not row:
            raise Unauthorized
        return row

    def call(self, login, token, body):
        if not isinstance(body, dict):
            raise ValueError("Expected object")
        if body.get("op") == "pair" and set(body) == {"op", "code"}:
            return self.exchange(login, body["code"])
        if body.get("op") == "pair" and set(body) == {"op", "code", "client"}:
            if body["client"] not in ("studio", "mission"):
                raise ValueError("Invalid client")
            return self.exchange(login, body["code"], body["client"])
        row = self.grant(login, token)
        if body == {"op": "logout"}:
            self.revoke(row["id"])
            return {"ok": True}
        scopes = set(json.loads(row["scopes"]))
        try:
            if "studio" in scopes:
                authorize = lambda: self.grant(login, token)
                result = self.studio.call(self, row, scopes, body, authorize)
                authorize()
                return _public(result)
            op = validate(body, scopes)
            if row["task"] and op != "status" and body.get("task") != row["task"]:
                raise PermissionError("Outside grant")
        except PermissionError:
            audit(self.mission, row["id"], "access", row["worker"], "denied")
            raise
        request = dict(body, _device=row["id"], _task=row["task"])
        if row["worker"] == "local":
            result = operate(self.mission, request, scopes, "browser")
        else:
            result = peers.call(self.mission, row["worker"], request, expected_fingerprint=row["pin"])
        self.grant(login, token)  # discard a frame if access ended while waiting for the worker
        if op == "status":
            result.pop("scopes", None)
            result.pop("desktop_stream", None)
        return _public(result)


class Handler(BaseHTTPRequestHandler):
    def handle(self):
        # The socket timeout restarts with every byte. This one limits the whole request.
        self.reading = threading.Timer(READ_SECONDS, self.expire)
        self.reading.daemon = True
        self.expired = False
        self.reading.start()
        try:
            super().handle()
        finally:
            self.reading.cancel()

    def expire(self):
        self.expired = True
        with suppress(OSError):
            self.connection.shutdown(socket.SHUT_RDWR)

    def log_message(self, *args):
        pass

    def saved_secret(self, name):
        headers = self.headers.get_all("Cookie", [])
        if len(headers) != 1:
            raise Unauthorized
        values = [part.strip().partition("=")[2] for part in headers[0].split(";")
                  if part.strip().partition("=")[0] == name]
        if len(values) != 1 or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", values[0]):
            raise Unauthorized
        return values[0]

    def send(self, code, body, mime="application/json", cookie=None):
        if isinstance(body, dict):
            body = json.dumps(body, allow_nan=False).encode()
        self.send_response(code)
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def authorized_origin(self):
        return (self.headers.get_all("Host") == [self.server.host]
                and len(self.headers.get_all("Tailscale-User-Login", [])) == 1
                and bool(self.headers["Tailscale-User-Login"]))

    def do_GET(self):
        self.reading.cancel()
        if not self.authorized_origin():
            return self.send(403, {"error": "Tailscale login required"})
        if self.path not in ASSETS:
            return self.send(404, {"error": "Unknown asset"})
        name, mime = ASSETS[self.path]
        root = ROOT / ("design/assets" if name.endswith((".webp", ".svg", ".woff2")) else "kazeni/remote_web")
        self.send(200, (root / name).read_bytes(), mime)

    def do_POST(self):
        if (self.path != "/api" or not self.authorized_origin()
                or self.headers.get_all("Origin") != ["https://" + self.server.host]):
            return self.send(403, {"error": "Origin or Tailscale identity rejected"})
        if (self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers
                or len(self.headers.get_all("Content-Length", [])) != 1
                or len(self.headers.get_all("Authorization", [])) > 1):
            return self.send(400, {"error": "Expected JSON"})
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length <= max(BODY_LIMITS.values()):
                raise ValueError
            data = self.rfile.read(length)
            self.reading.cancel()
            if self.expired or len(data) != length:
                raise ValueError
            body = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs)
            if not isinstance(body, dict) or length > BODY_LIMITS.get(body.get("op"), 4096):
                raise ValueError
            header = self.headers.get("Authorization", "")
            token = header[7:] if header.startswith("Bearer ") else ""
            gateway, host = self.server.gateway, self.server.host
            login = self.headers["Tailscale-User-Login"]
            name = "__Host-kazeni-" + digest(host)[:16]
            cookie = secret = None
            if body == {"op": "resume", "client": "studio"}:
                result, secret = gateway.resume(login, host, self.saved_secret(name))
            elif (body.get("op") == "pair" and body.get("client") == "studio"
                  and set(body) == {"op", "client", "code", "remember"}):
                result, secret = gateway._exchange(login, body["code"], "studio",
                                                   remember=body["remember"], host=host)
            else:
                if body == {"op": "logout"} and "studio" in json.loads(gateway.grant(login, token)["scopes"]):
                    secret = ""
                result = gateway.call(login, token, body)
            if secret is not None:
                seconds = max(0, int(result["remember_until"] - time.time())) if secret else 0
                cookie = f"{name}={secret}; Path=/; Max-Age={seconds}; Secure; HttpOnly; SameSite=Strict"
        except Unauthorized:
            return self.send(401, {"error": "Pairing or session expired. Request a new code."})
        except WrongClient as exc:
            return self.send(409, {"error": str(exc)})
        except PermissionError:
            return self.send(403, {"error": "Access denied for this device"})
        except (ValueError, RecursionError, LookupError, TypeError):
            return self.send(400, {"error": "Invalid request or session no longer available"})
        except (OSError, sqlite3.Error, subprocess.SubprocessError, RuntimeError):
            return self.send(503, {"error": "Worker unavailable. Check status before retrying."})
        self.send(409 if result.get("ok") is False else 200, result, cookie=cookie)


class BrowserServer(ThreadingUnixStreamServer):
    request_queue_size = 16  # A full queue refuses a local client at once instead of letting it wait.
    daemon_threads = True

    def __init__(self, path, host, gateway):
        self.host, self.gateway = host, gateway
        self.limit = threading.BoundedSemaphore(16)
        super().__init__(str(path), Handler)

    def process_request(self, request, address):
        if not self.limit.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            request.settimeout(8)
            super().process_request(request, address)
        except Exception:
            self.limit.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.limit.release()

    def handle_error(self, request, client_address):
        # Never log a traceback containing authentication or request data.
        pass


@contextmanager
def server(gateway, host):
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.ts\.net(?::[0-9]{1,5})?", host):
        raise ValueError("A Tailscale HTTPS hostname is required")
    base = gateway.mission._owner.tasks
    path = base.parent / ("gateway-" + base.name[:16] + ".sock")
    if len(os.fsencode(path)) > 107:
        raise ValueError("Choose a shorter private state directory for the gateway")
    with BrowserServer(path, host, gateway) as service:
        info = path.stat()
        try:
            path.chmod(0o600)
            yield service
        finally:
            if path.exists() and os.path.samestat(info, path.lstat()):
                path.unlink()


def serve(gateway, port, publish):
    if not 1 <= port <= 65535:
        raise ValueError("Choose an HTTPS port")
    state = json.loads(subprocess.check_output(["tailscale", "status", "--json"], timeout=10))
    if state.get("BackendState") != "Running":
        raise ValueError("Sign in to Tailscale before starting remote access")
    host = state["Self"]["DNSName"].rstrip(".").lower() + ("" if port == 443 else f":{port}")
    with server(gateway, host) as listener:
        args = ["tailscale", "serve", f"--https={port}", "unix:" + listener.server_address]
        print("Gateway origin https://" + host, flush=True)
        print("Agent Studio https://" + host + "/studio", flush=True)
        if not publish:
            print("Private socket only. To enable tailnet access, run", *args, flush=True)
            listener.serve_forever()
        else:
            thread = threading.Thread(target=listener.serve_forever, daemon=True)
            thread.start()
            try:
                subprocess.run(args, check=True)
            finally:
                listener.shutdown()
                thread.join()


def configure(commands):
    remote = commands.add_parser("remote", help="pair, revoke and manage private browser access")
    remote.add_argument("--state-dir", type=Path)
    actions = remote.add_subparsers(dest="remote_action", required=True)
    start = actions.add_parser("serve")
    start.add_argument("--port", type=int, default=8443)
    start.add_argument("--publish", action="store_true", help="run foreground Tailscale Serve")
    invite = actions.add_parser("invite")
    invite.add_argument("login")
    invite.add_argument("--worker", default="local")
    invite.add_argument("--scope", action="append", choices=peers.SCOPES + STUDIO_SCOPES, default=[])
    invite.add_argument("--project", action="append", type=Path, default=[],
                        help="additional trusted Git root for this Studio invitation (repeatable)")
    invite.add_argument("--remember-days", type=int, help="allow the Studio browser to stay paired for 1–30 days")
    invite.add_argument("--provider", choices=("local", "openai", "anthropic"))
    invite.add_argument("--model", help="fixed model for Studio agent launches")
    invite.add_argument("--endpoint", help="owner-selected HTTP loopback model endpoint")
    invite.add_argument("--minutes", type=int, default=30)
    invite.add_argument("--task", help="restrict access to a single desktop")
    actions.add_parser("queue-worker", help="resume queued objectives in this state directory")
    publish = actions.add_parser("publisher-set", help="configure an encrypted project publication destination")
    publish.add_argument("provider", choices=("github", "forgejo"))
    publish.add_argument("repository")
    publish.add_argument("--base", default="main")
    publish.add_argument("--stdin", action="store_true", help="read the credential from standard input")
    actions.add_parser("publisher-clear")
    actions.add_parser("list")
    actions.add_parser("revoke").add_argument("id")


def main(args):
    try:
        if args.remote_action == "queue-worker":
            from .objective_queue import serve as serve_queue
            return serve_queue(args.state_dir)
        mission = Mission(args.repo, state_dir=args.state_dir)
        if args.remote_action in ("publisher-set", "publisher-clear"):
            from . import objective_delivery
            if args.remote_action == "publisher-clear":
                objective_delivery.clear(mission)
            else:
                import getpass
                import sys
                token = sys.stdin.readline().rstrip("\r\n") if args.stdin else getpass.getpass("Repository write token: ")
                objective_delivery.configure(mission, args.provider, args.repository, args.base, token)
            return 0
        gateway = Gateway(mission)
        if args.remote_action == "serve":
            serve(gateway, args.port, args.publish)
        elif args.remote_action == "invite":
            print(json.dumps(gateway.invite(args.login, args.worker, args.scope, args.minutes, args.task,
                                            projects=args.project, model=args.model, endpoint=args.endpoint,
                                            provider=args.provider, remember_days=args.remember_days)))
        elif args.remote_action == "list":
            print(json.dumps(gateway.grants(), indent=2))
        elif args.remote_action == "revoke":
            gateway.revoke(args.id)
    except KeyboardInterrupt:
        return 0
    except sqlite3.Error:
        raise OSError("Unable to access the private device registry") from None
    return 0
