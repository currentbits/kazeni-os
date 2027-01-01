"""Optional on-demand CPU inference using a private Unix socket per agent."""
from contextlib import ExitStack, contextmanager
import http.client
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import time

from . import model_install, vm, workload
from .controller import ROOT
from .providers import ProviderError, _UnixHTTP

MODEL = "Qwen3-1.7B"
DIRECTORY = ROOT / "out/local-inference"


def available():
    if not model_install.supported():
        return False
    try:
        return model_install.present(model_install.installed())
    except FileNotFoundError:
        return model_install.present(DIRECTORY)
    except (OSError, ValueError):
        return False


@contextmanager
def model_path():
    try:
        model_install.installed()
    except FileNotFoundError:
        yield DIRECTORY
        return
    with model_install.lock():
        yield model_install.installed()


def verify():
    with model_path() as path:
        model_install.verify(path)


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
    with ExitStack() as stack:
        try:
            bundle = stack.enter_context(model_path())
            model_install.verify(bundle)
        except (OSError, ValueError, tarfile.TarError) as exc:
            raise ProviderError(f"Unable to verify the on-device model: {exc}") from exc
        directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="kazeni-model-", dir="/tmp"))
        path = Path(directory) / "model.sock"

        def prepare():
            vm._die_with_worker(parent)
            workload.background_child()

        args = [bundle / model_install.SERVER, "-m", bundle / model_install.WEIGHTS,
                "--alias", MODEL, "--host", path, "--offline",
                "--no-ui", "--no-agent", "--reasoning", "off", "--temp", "0",
                "-t", str(min(3, os.cpu_count() or 1)), "--poll", "0", "--poll-batch", "0",
                "-np", "1", "-c", "8192"]
        proc = subprocess.Popen(
            workload.command(args, 3072, 3),
            env={"PATH": os.defpath, "HOME": directory}, cwd=directory,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=prepare)
        try:
            deadline = time.monotonic() + 60
            while not ready(path):
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise ProviderError("Could not start the on-device model.")
                time.sleep(0.1)
            yield path
        finally:
            vm.stop(proc)
