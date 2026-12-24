#!/usr/bin/env python3
"""Run one workflow with a Windows job and a Linux job through the local CI scheduler.

Usage: KAZENI_WINDOWS_IMAGE=/absolute/path/windows.qcow2 python3 scripts/ci-windows-test.py [--tools]

--tools also uses every tool that windows-image.py --tools all installs.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kazeni.ci import CI, plan

SAMPLE = r"""version: 1
name: Windows smoke
triggers: [manual]
jobs:
  windows:
    runs_on: windows-x64
    timeout_minutes: 40
    steps:
      - name: Compile
        run: |
          Write-Output "Streaming before completion"
          Start-Sleep -Seconds 15
          & "$env:SystemRoot\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /out:hello.exe hello.cs
      - name: Run
        run: .\hello.exe
TOOL_STEPS    artifacts:
      - name: hello.exe
        path: hello.exe
  linux:
    needs: [windows]
    runs_on: linux-x64
    steps:
      - run: |
          test ! -e hello.exe
          echo "Linux job on $(uname -s)"
"""
TOOL_STEPS = """\
      - name: Git
        run: |
          git init -q work
          git -C work -c user.name=CI -c user.email=ci@example.invalid commit -q --allow-empty -m first
          if ((git -C work log --oneline | Measure-Object).Count -ne 1) { throw 'No commit' }
      - name: Node
        run: node -e "console.log('Node ' + [1,2,3].map(x => x * 2).join())"
      - name: Python
        run: python -c "import sqlite3, ssl; print('Python', sum(range(10)))"
      - name: .NET
        run: |
          dotnet new console -o app
          if ($LASTEXITCODE) { exit $LASTEXITCODE }
          dotnet run --project app
      - name: JavaScript tools
        run: |
          prettier --check ts/app.ts; if ($LASTEXITCODE) { exit 1 }
          eslint --no-config-lookup --rule "no-undef: error" addon/check.js --global "require,console"; if ($LASTEXITCODE) { exit 1 }
          tsc --outDir ts/out ts/app.ts; if ($LASTEXITCODE) { exit 1 }
          node ts/out/app.js
          pnpm --version; if ($LASTEXITCODE) { exit 1 }
          yarn --version
      - name: Native Node addon
        run: |
          Set-Location addon
          npm install --foreground-scripts; if ($LASTEXITCODE) { exit 1 }
          node check.js
      - name: C++ with CMake
        run: |
          cmake -S cpp -B cpp/build; if ($LASTEXITCODE) { exit 1 }
          cmake --build cpp/build --config Release; if ($LASTEXITCODE) { exit 1 }
          ctest --test-dir cpp/build -C Release --output-on-failure; if ($LASTEXITCODE) { exit 1 }
          cpp/build/Release/app.exe
      - name: C++ in a developer shell
        run: |
          & "$(vswhere -products * -property installationPath)\\Common7\\Tools\\Launch-VsDevShell.ps1" -Arch amd64 -SkipAutomaticLocation
          cmake -G Ninja -S cpp -B cpp/ninja; if ($LASTEXITCODE) { exit 1 }
          cmake --build cpp/ninja; if ($LASTEXITCODE) { exit 1 }
          cl /nologo /EHsc /std:c++20 cpp/main.cpp /Fe:direct.exe; if ($LASTEXITCODE) { exit 1 }
          .\\direct.exe
      - name: Go
        run: |
          Set-Location go
          go vet ./...; if ($LASTEXITCODE) { exit 1 }
          go test -race ./...; if ($LASTEXITCODE) { exit 1 }
          go run .
      - name: Rust
        run: |
          Set-Location rust
          cargo fmt --check; if ($LASTEXITCODE) { exit 1 }
          cargo clippy -- -D warnings; if ($LASTEXITCODE) { exit 1 }
          cargo test; if ($LASTEXITCODE) { exit 1 }
          cargo run --release
"""
TOOL_FILES = {
    "ts/app.ts": 'const total: number = [1, 2, 3].reduce((a, b) => a + b);\nconsole.log("TypeScript " + total);\n',
    "addon/package.json": '{"name": "addon", "version": "1.0.0", "private": true}\n',
    "addon/binding.gyp": '{"targets": [{"target_name": "addon", "sources": ["addon.c"]}]}\n',
    "addon/addon.c": """#include <node_api.h>
static napi_value init(napi_env env, napi_value exports) {
    napi_value value;
    napi_create_int32(env, 45, &value);
    napi_set_named_property(env, exports, "value", value);
    return exports;
}
NAPI_MODULE(NODE_GYP_MODULE_NAME, init)
""",
    "addon/check.js": 'console.log("Addon " + require("./build/Release/addon.node").value);\n',
    "cpp/CMakeLists.txt": """cmake_minimum_required(VERSION 3.20)
project(app CXX)
set(CMAKE_CXX_STANDARD 20)
add_executable(app main.cpp)
enable_testing()
add_test(NAME app COMMAND app)
""",
    "cpp/main.cpp": """#include <iostream>
#include <numeric>
#include <vector>
#include <windows.h>
int main() {
    std::vector<int> values(10);
    std::iota(values.begin(), values.end(), 0);
    std::cout << "MSVC " << _MSC_VER / 100 << " sum " << std::accumulate(values.begin(), values.end(), 0) << std::endl;
}
""",
    "go/go.mod": "module example.invalid/app\n\ngo 1.27\n",
    "go/main.go": """package main

// int twice(int value) { return value * 2; }
import "C"

import "fmt"

func total() int { return int(C.twice(21)) }

func main() { fmt.Println("Go", total()) }
""",
    "go/main_test.go": """package main

import "testing"

func TestTotal(t *testing.T) {
	done := make(chan int)
	go func() { done <- total() }()
	if <-done != 42 {
		t.Fatal("wrong total")
	}
}
""",
    "rust/Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2024"\n',
    "rust/src/main.rs": """fn total() -> u32 {
    (0..10).sum()
}

fn main() {
    println!("Rust {}", total());
}

#[test]
fn adds() {
    assert_eq!(total(), 45);
}
""",
}
TOOL_OUTPUT = ("Node 2,4,6", "Python 45", "Hello, World!", "TypeScript 6", "Addon 45", "sum 45", "Go 42", "Rust 45")
SOURCE = """class Hello { static void Main() {
    System.Console.WriteLine("Built and ran on " + System.Environment.OSVersion.Platform);
} }
"""


def exercise(repo, tools):
    workflow = repo / ".kazeni/workflows/verify.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(SAMPLE.replace("TOOL_STEPS", TOOL_STEPS if tools else ""))
    (repo / "hello.cs").write_text(SOURCE)
    for name, text in TOOL_FILES.items() if tools else ():
        (repo / name).parent.mkdir(exist_ok=True, parents=True)
        (repo / name).write_text(text)
    git = ["git", "-C", repo, "-c", "user.name=Kazeni", "-c", "user.email=ci@example.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "Windows smoke test"], check=True)
    engine, observed, shown = CI(repo), False, None

    def update(run):
        nonlocal observed, shown
        states = {name: job["state"] for name, job in run["jobs"].items()}
        if states != shown:
            shown = states
            print(states, flush=True)
        steps = run["jobs"]["windows"].get("steps", [])
        if not observed and steps and "exit_code" not in steps[0]:
            observed = "Streaming" in "\n".join(engine.logs(run["id"], "windows"))
            if observed:
                print("Observed live Windows log", flush=True)

    result = engine.run(plan(repo), notify=update)
    logs = "\n".join(engine.logs(result["id"]))
    print(logs, flush=True)
    if (result["state"] != "success" or not observed or "Built and ran on Win32NT" not in logs
            or "Linux job on Linux" not in logs
            or tools and any(text not in logs for text in TOOL_OUTPUT)):
        raise RuntimeError(json.dumps(result, indent=2))
    if not engine.artifact(result["id"], "windows", "hello.exe").startswith(b"MZ"):
        raise RuntimeError("The Windows artifact is not an executable")
    for job in result["jobs"].values():
        if job["cleanup"] != "complete" or (engine.owner.path(job["task_id"]) / "vm").exists():
            raise RuntimeError("Worker did not clean up")
    task = json.loads((engine.owner.path(result["jobs"]["windows"]["task_id"]) / "status.json").read_text())
    print("Runner", task["runner"]["os"], "with", task["confinement"], "confinement")
    if (repo / "hello.exe").exists():
        raise RuntimeError("Host checkout modified")
    print("Windows and Linux CI integration passed")


if __name__ == "__main__":
    if "KAZENI_WINDOWS_IMAGE" not in os.environ:
        raise SystemExit("Set KAZENI_WINDOWS_IMAGE to an absolute pre-provisioned Windows qcow2 path")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["XDG_STATE_HOME"] = tmp + "/state"
        exercise(Path(tmp) / "smoke", "--tools" in sys.argv)
