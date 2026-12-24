#!/usr/bin/env python3
"""Exercise objective publication against live provider endpoints."""
import argparse
import getpass
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni import objective_publish as publication
from kazeni import studio_forgejo as forgejo

FORGEJO_REPO = "tester/publication-trial"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True, timeout=30).strip()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def publish(repo, provider, url, base, parent, credential):
    branch = "kazeni/objective-" + secrets.token_hex(12)
    filename = "kazeni-publication-trial-" + branch.rsplit("-", 1)[1] + ".txt"
    (repo / filename).write_text("Kazeni objective publication trial\n", encoding="utf-8")
    git(repo, "add", "--", filename)
    git(repo, "-c", "user.name=Kazeni trial", "-c", "user.email=trial@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
        "commit", "-m", "Add objective publication trial")
    head = git(repo, "rev-parse", "HEAD")
    tree = git(repo, "rev-parse", "HEAD^{tree}")
    args = (SimpleNamespace(repo=repo), provider, url, base, branch, head, parent,
            "Kazeni objective publication trial", "Disposable integration trial.", credential)
    reviewed = publication.prepare(*args)
    result = publication.publish(*args, reviewed["token"])
    print(f"Created pull request {result['url']}", flush=True)
    return result, tree


def github(args, tmp):
    url = "https://github.com/" + args.repository
    config = publication.destination("github", url, args.base or "main")
    credential = getpass.getpass("GitHub repository token: ") if args.write_pr else ""
    client = publication._GitHub(forgejo.Config("https://api.github.com", config.repository), credential)
    metadata = client.request("GET")
    require(metadata.get("full_name", "").casefold() == config.repository.casefold(),
            "GitHub returned an unexpected repository")
    base = args.base or metadata.get("default_branch")
    publication.destination("github", url, base)
    parent = client.branch(base)
    require(parent, "GitHub did not return the configured base branch")
    data = client.request("GET", "git", "commits", parent)
    require(data.get("sha") == parent and publication._SHA1.fullmatch(data.get("tree", {}).get("sha", "")),
            "GitHub returned an unexpected base commit")
    print(f"GitHub {config.repository} {base} at {parent}", flush=True)
    if args.write_pr:
        repo = tmp / "checkout"
        git(tmp, "clone", "--quiet", "--no-checkout", "--no-local", "--", args.checkout.resolve(), repo)
        git(repo, "checkout", "--detach", parent)
        result, tree = publish(repo, "github", url, base, parent, credential)
        data = client.request("GET", "git", "commits", result["head"])
        require(data.get("tree", {}).get("sha") == tree
                and [item["sha"] for item in data.get("parents", [])] == [parent],
                "GitHub did not retain the reviewed tree and parent")
        pull = client.request("GET", "pulls", str(result["number"]))
        require(pull.get("state") == "open" and pull.get("head", {}).get("sha") == result["head"],
                "GitHub did not retain the open pull request")
        print(f"Verified GitHub tree {tree}, parent and open pull request")


def local_forgejo(binary, tmp):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"https://127.0.0.1:{port}"
    cert, key = tmp / "trial.crt", tmp / "trial.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=Kazeni publication trial", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", key, "-out", cert], check=True, timeout=20,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    config = tmp / "app.ini"
    config.write_text(f"""RUN_MODE = prod
[database]
DB_TYPE = sqlite3
PATH = {tmp}/instance.sqlite
[security]
INSTALL_LOCK = true
SECRET_KEY = {secrets.token_hex(32)}
[server]
PROTOCOL = https
HTTP_ADDR = 127.0.0.1
HTTP_PORT = {port}
ROOT_URL = {url}/
CERT_FILE = {cert}
KEY_FILE = {key}
DISABLE_SSH = true
OFFLINE_MODE = true
[service]
DISABLE_REGISTRATION = true
[repository]
ROOT = {tmp}/repos
[actions]
ENABLED = false
[picture]
DISABLE_GRAVATAR = true
[log]
LEVEL = Error
""", encoding="utf-8")
    env = dict(PATH=os.defpath, HOME=str(tmp), USER=getpass.getuser(), LANG="C.UTF-8")
    cmd = [binary, "-w", tmp, "-c", config]

    def admin(*args):
        return subprocess.check_output([*cmd, *args], env=env, cwd=tmp, timeout=30, text=True)

    admin("migrate")
    admin("admin", "user", "create", "--username", "tester", "--email", "trial@example.invalid",
          "--random-password", "--must-change-password=false")
    credential = admin("admin", "user", "generate-access-token", "-u", "tester",
                       "--scopes", "write:repository,write:user", "--raw").strip()
    client = forgejo.Client(forgejo.Config.make(url, FORGEJO_REPO), credential)

    with patch.dict(os.environ, {"SSL_CERT_FILE": str(cert)}):
        with subprocess.Popen([*cmd, "web"], env=env, cwd=tmp, stdout=subprocess.DEVNULL) as server:
            try:
                for _ in range(120):
                    require(server.poll() is None, "Forgejo stopped during startup")
                    try:
                        version = client._get(url + "/api/v1/version")["version"]
                        break
                    except OSError:
                        time.sleep(.25)
                else:
                    raise TimeoutError("Forgejo did not start")
                print(f"Forgejo {version}", flush=True)
                client._exchange("POST", url + "/api/v1/user/repos",
                                 {"name": "publication-trial", "auto_init": True, "default_branch": "main"})
                bare = tmp / "repos" / (FORGEJO_REPO + ".git")
                repo = tmp / "checkout"
                git(tmp, "clone", "--quiet", "-b", "main", bare, repo)
                parent = git(repo, "rev-parse", "HEAD")
                result, tree = publish(repo, "forgejo", url + "/" + FORGEJO_REPO, "main", parent, credential)
                remote = git(bare, "rev-parse", "refs/heads/" + result["branch"])
                require(remote == result["head"] and git(bare, "rev-parse", remote + "^{tree}") == tree
                        and git(bare, "show", "-s", "--format=%P", remote) == parent
                        and git(bare, "rev-parse", "refs/heads/main") == parent,
                        "Forgejo did not retain the reviewed tree, parent and base")
                pull = client._get(client.config.api("pulls", result["number"]))
                require(pull.get("state") == "open" and pull.get("head", {}).get("sha") == remote,
                        "Forgejo did not retain the open pull request")
                print(f"Verified Forgejo tree {tree}, parent and open pull request")
            finally:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="provider", required=True)
    local = modes.add_parser("forgejo", help="Publish to a disposable loopback Forgejo instance")
    local.add_argument("--binary", type=Path, required=True, help="Trusted local Forgejo binary")
    gh = modes.add_parser("github", help="Read GitHub metadata and the live base branch")
    gh.add_argument("repository", help="GitHub owner/repository")
    gh.add_argument("--base", help="Base branch, defaults to the repository default")
    gh.add_argument("--write-pr", action="store_true", help="Create a pull request in a disposable repository")
    gh.add_argument("--checkout", type=Path, help="Local checkout containing the disposable repository base")
    args = parser.parse_args()
    if args.provider == "github" and args.write_pr != bool(args.checkout):
        parser.error("--write-pr and --checkout must be used together")
    with tempfile.TemporaryDirectory(prefix="kazeni-publication-") as directory:
        tmp = Path(directory)
        if args.provider == "forgejo":
            local_forgejo(args.binary.resolve(strict=True), tmp)
        else:
            github(args, tmp)


if __name__ == "__main__":
    main()
