"""Optional on-demand CPU inference using a private Unix socket per agent."""
from contextlib import contextmanager
import http.client
import os
from pathlib import Path
import subprocess
import tempfile
import time

from . import vm
from .controller import ROOT
from .providers import ProviderError, _UnixHTTP

MODEL = "Qwen3-1.7B"
DIRECTORY = ROOT / "out/local-inference"
SERVER = DIRECTORY / "llama-b13547/llama-server"
WEIGHTS = DIRECTORY / "qwen.gguf"


def available():
    return os.access(SERVER, os.X_OK) and WEIGHTS.is_file()


def ready(path):
    if not path.is_socket():
        return False
    conn = _UnixHTTP(path, 2)
    try:
        conn.request("GET", "/health")
        with conn.getresponse() as response:
            return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


@contextmanager
def serve():
    # The agent process is single-threaded here. The runtime has no built-in
    # tools and no TCP listener. Only Kazeni dispatches calls into the VM.
    parent = os.getpid()
    with tempfile.TemporaryDirectory(prefix="kazeni-model-", dir="/tmp") as directory:
        path = Path(directory) / "model.sock"
        proc = subprocess.Popen(
            [SERVER, "-m", WEIGHTS, "--alias", MODEL, "--host", path, "--offline",
             "--no-ui", "--no-agent", "--reasoning", "off", "--temp", "0",
             "-t", str(min(3, os.cpu_count() or 1)), "--poll", "0", "--poll-batch", "0",
             "-np", "1", "-c", "8192"],
            env={"PATH": os.defpath, "HOME": directory}, cwd=directory,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=lambda: vm._die_with_worker(parent))
        try:
            deadline = time.monotonic() + 60
            while not ready(path):
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise ProviderError("Could not start the on-device model.")
                time.sleep(0.1)
            yield path
        finally:
            vm.stop(proc)
