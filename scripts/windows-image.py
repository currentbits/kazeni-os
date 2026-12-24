#!/usr/bin/env python3
"""Build a Windows CI image from installation media that you supply and are licensed to use.

Usage: python3 scripts/windows-image.py WINDOWS_SERVER_ISO VIRTIO_WIN_ISO OUTPUT.qcow2 --accept-eula
           [--tools all --accept-visual-studio-terms]
       python3 scripts/windows-image.py --from IMAGE.qcow2 OUTPUT.qcow2 --accept-eula --tools rust,go
       python3 scripts/windows-image.py --describe IMAGE.qcow2

The second form adds tools to a copy of an image that this script built. The third form describes
an existing image. It starts the image once, offline and on a temporary overlay, and asks Windows
for its edition, tools and evaluation expiry. The answers go into IMAGE.qcow2.json beside the image,
which is never changed. A build does the same when it finishes.

Never downloads Windows. --tools downloads the pinned versions in windows-tools.json, and node adds
the locked packages in windows-js. The C++ tools are Visual Studio Build Tools, which need a Visual
Studio licence for many uses. Setup runs unattended in a VM with the hardware of Kazeni's Windows
runner plus a temporary network device, which an evaluation edition needs to activate. The
finished jobs have no network. Tested with the Windows Server 2022 evaluation.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kazeni import vm, windows, windows_images

TOOLS = json.loads(Path(__file__).with_name("windows-tools.json").read_text())
JS = Path(__file__).with_name("windows-js")

START = (r"for %d in (D E F G) do if exist %d:\kazeni-setup.ps1 powershell.exe -NoProfile "
         r"-ExecutionPolicy Bypass -File %d:\kazeni-setup.ps1")

ANSWERS = """<?xml version="1.0" encoding="utf-8"?>
<unattend xmlns="urn:schemas-microsoft-com:unattend" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
 <settings pass="windowsPE">
  <component name="Microsoft-Windows-International-Core-WinPE" {x64}>
   <SetupUILanguage><UILanguage>en-US</UILanguage></SetupUILanguage>
   <InputLocale>en-US</InputLocale><SystemLocale>en-US</SystemLocale>
   <UILanguage>en-US</UILanguage><UserLocale>en-US</UserLocale>
  </component>
  <component name="Microsoft-Windows-Setup" {x64}>
   <DiskConfiguration><WillShowUI>OnError</WillShowUI><Disk wcm:action="add">
    <DiskID>0</DiskID><WillWipeDisk>true</WillWipeDisk>
    <CreatePartitions>
     <CreatePartition wcm:action="add"><Order>1</Order><Type>EFI</Type><Size>260</Size></CreatePartition>
     <CreatePartition wcm:action="add"><Order>2</Order><Type>MSR</Type><Size>16</Size></CreatePartition>
     <CreatePartition wcm:action="add"><Order>3</Order><Type>Primary</Type><Extend>true</Extend></CreatePartition>
    </CreatePartitions>
    <ModifyPartitions>
     <ModifyPartition wcm:action="add"><Order>1</Order><PartitionID>1</PartitionID><Format>FAT32</Format></ModifyPartition>
     <ModifyPartition wcm:action="add"><Order>2</Order><PartitionID>3</PartitionID><Format>NTFS</Format><Letter>C</Letter></ModifyPartition>
    </ModifyPartitions>
   </Disk></DiskConfiguration>
   <ImageInstall><OSImage>
    <InstallFrom><MetaData wcm:action="add"><Key>/IMAGE/INDEX</Key><Value>{index}</Value></MetaData></InstallFrom>
    <InstallTo><DiskID>0</DiskID><PartitionID>3</PartitionID></InstallTo>
   </OSImage></ImageInstall>
   <UserData><AcceptEula>true</AcceptEula></UserData>
  </component>
 </settings>
 <settings pass="oobeSystem">
  <component name="Microsoft-Windows-International-Core" {x64}>
   <InputLocale>en-US</InputLocale><SystemLocale>en-US</SystemLocale>
   <UILanguage>en-US</UILanguage><UserLocale>en-US</UserLocale>
  </component>
  <component name="Microsoft-Windows-Shell-Setup" {x64}>
   <OOBE><HideEULAPage>true</HideEULAPage><ProtectYourPC>3</ProtectYourPC></OOBE>
   <TimeZone>UTC</TimeZone>
   <UserAccounts><AdministratorPassword><Value>{password}</Value><PlainText>true</PlainText></AdministratorPassword></UserAccounts>
   <AutoLogon><Enabled>true</Enabled><LogonCount>1</LogonCount><Username>Administrator</Username>
    <Password><Value>{password}</Value><PlainText>true</PlainText></Password></AutoLogon>
   <FirstLogonCommands><SynchronousCommand wcm:action="add"><Order>1</Order>
    <CommandLine>cmd.exe /c {start}</CommandLine>
   </SynchronousCommand></FirstLogonCommands>
  </component>
 </settings>
</unattend>
""".replace("{x64}", 'processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" '
                     'versionScope="nonSxS"').replace("{start}", START)

SETUP = r"""
$ErrorActionPreference = 'Stop'
$port = New-Object System.IO.Ports.SerialPort COM1, 115200
$port.Open()
function Say($text) { $port.WriteLine("KAZENI $text") }
function Set-Machine($name, $value) {
    [Environment]::SetEnvironmentVariable($name, $value, 'Machine')
    Set-Item "Env:$name" $value
}
function Invoke-Checked($command) {
    $output = cmd.exe /c "$command 2>&1"
    if ($LASTEXITCODE) { throw "$command exited with ${LASTEXITCODE}: $($output | Select-Object -Last 15)" }
    "$output"
}
function Run($file, $arguments) {
    $result = Start-Process -FilePath $file -ArgumentList $arguments -Wait -PassThru
    if ($result.ExitCode -notin 0, 259, 3010) { throw "$file exited with $($result.ExitCode)" }
}
try {
    Say (Get-CimInstance Win32_OperatingSystem).Caption
    if (Test-Path "$PSScriptRoot\add-only") {
        # A new network device needs a moment to get an address.
        foreach ($attempt in 1..60) {
            if (Resolve-DnsName registry.npmjs.org -ErrorAction SilentlyContinue) { break }
            Start-Sleep -Seconds 2
        }
        Say 'Adding tools to an existing image'
    } else {
        $media = 'D','E','F','G' | Where-Object { Test-Path "${_}:\vioserial" } | Select-Object -First 1
        if (-not $media) { throw 'virtio-win media not found' }
        $agent = "${media}:\guest-agent\qemu-ga-x86_64.msi"
        Say "Agent signature $((Get-AuthenticodeSignature $agent).Status)"
        Run pnputil.exe "/add-driver ${media}:\vioserial\__DRIVER__\amd64\*.inf /install"
        Run msiexec.exe "/i $agent /qn /norestart"
        Set-Service -Name QEMU-GA -StartupType Automatic
        Say "Agent service $((Get-Service QEMU-GA).Status)"
        powercfg.exe /change standby-timeout-ac 0
        powercfg.exe /hibernate off
        # Jobs are offline and disposable, so background updates only slow them down.
        Set-Service -Name wuauserv -StartupType Disabled
        $licence = Get-CimInstance SoftwareLicensingProduct -Filter "PartialProductKey IS NOT NULL"
        if ($licence.Description -match 'EVAL') {
            foreach ($attempt in 1..6) {
                cscript.exe //nologo C:\Windows\System32\slmgr.vbs /ato | Out-Null
                $licence = Get-CimInstance SoftwareLicensingProduct -Filter "PartialProductKey IS NOT NULL"
                if ($licence.LicenseStatus -eq 1) { break }
                Start-Sleep -Seconds 10
            }
            if ($licence.LicenseStatus -ne 1) { throw "Evaluation did not activate (status $($licence.LicenseStatus))" }
        }
        Say "Licence status $($licence.LicenseStatus) with $([int]($licence.GracePeriodRemaining / 1440)) days remaining"
    }
    # Tools collect usage data by default. A CI guest should not try to send any.
    foreach ($name in 'DOTNET_CLI_TELEMETRY_OPTOUT', 'DOTNET_NOLOGO', 'DOTNET_SKIP_FIRST_TIME_EXPERIENCE',
                      'VSCMD_SKIP_SENDTELEMETRY') { Set-Machine $name '1' }
    New-Item -Force 'HKLM:\SOFTWARE\Policies\Microsoft\VisualStudio\SQM' |
        New-ItemProperty -Name OptIn -Value 0 -PropertyType DWord | Out-Null
    if (Test-Path "$PSScriptRoot\tools.json") {
        $entries = Get-Content -Raw "$PSScriptRoot\tools.json" | ConvertFrom-Json
        foreach ($entry in $entries) {
            # An image given with --from may have this version already. Some installers refuse to run twice.
            $found = "$(cmd.exe /c "$($entry.check) 2>&1")"
            if ($LASTEXITCODE -eq 0 -and $found.Contains($entry.expect)) { Say "Already installed $($entry.name) $found"; continue }
            $file = "$PSScriptRoot\$($entry.file)"
            $signature = Get-AuthenticodeSignature $file
            # Every installer matched its pinned checksum on the host. Some projects do not sign theirs.
            if ($signature.Status -ne 'Valid' -and -not $entry.unsigned) { throw "$($entry.name) installer signature is $($signature.Status)" }
            if ($file.EndsWith('.msi')) { Run msiexec.exe "/i $file $($entry.arguments)" }
            else { Run $file $entry.arguments }
            $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine')
            if ($entry.path) { Set-Machine 'Path' (($env:Path.TrimEnd(';'), $entry.path | ForEach-Object { $_ }) -join ';') }
            $found = Invoke-Checked $entry.check
            if (-not $found.Contains($entry.expect)) { throw "$($entry.name) reported $found" }
            Say "Installed $($entry.name) $found"
        }
        if ($entries.name -contains 'node') {
            # npm checks every package against the hash in the lock file.
            if (Test-Path C:\kazeni-tools\js) { throw 'The JavaScript tools are already installed' }
            New-Item -ItemType Directory C:\kazeni-tools\js | Out-Null
            Copy-Item "$PSScriptRoot\js\*.json" C:\kazeni-tools\js
            Set-ItemProperty C:\kazeni-tools\js\*.json IsReadOnly $false
            Set-Location C:\kazeni-tools\js
            Invoke-Checked 'npm ci --no-audit --no-fund' | Out-Null
            Set-Machine 'Path' "$($env:Path);C:\kazeni-tools\js\node_modules\.bin"
            # Native addons need the Node.js headers, which node-gyp would otherwise download in a job.
            Set-Machine 'npm_package_config_node_gyp_devdir' 'C:\kazeni-tools\node-gyp'
            Invoke-Checked 'node-gyp install' | Out-Null
            Set-Location C:\
            Set-Machine 'npm_config_offline' 'true'
            Set-Machine 'npm_config_update_notifier' 'false'
            $versions = 'pnpm', 'yarn', 'tsc', 'eslint', 'prettier', 'node-gyp' |
                ForEach-Object { "$_ $(Invoke-Checked "$_ --version")" }
            Say "Installed JavaScript tools: $($versions -join ', ')"
        }
        if (($entries.name -contains 'go' -or $entries.name -contains 'gcc') -and (Get-Command go -ErrorAction SilentlyContinue)) {
            # Go cannot use the Microsoft compiler for cgo or the race detector.
            $settings = @('GOTOOLCHAIN=local')
            if (Test-Path C:\w64devkit\bin\gcc.exe) {
                $settings += 'CGO_ENABLED=1', 'CC=C:\w64devkit\bin\gcc.exe', 'CXX=C:\w64devkit\bin\g++.exe'
            }
            $file = "$(Invoke-Checked 'go env GOROOT')\go.env"
            $lines = @(Get-Content $file | Where-Object { $_ -notmatch '^(GOTOOLCHAIN|CGO_ENABLED|CC|CXX)=' }) + $settings
            [IO.File]::WriteAllText($file, ($lines -join "`n") + "`n")  # Go rejects Windows line endings here.
            Say "Go uses $(Invoke-Checked 'go env GOTOOLCHAIN CGO_ENABLED CC')"
        }
        if ($entries.name -contains 'rust') { Set-Machine 'CARGO_NET_OFFLINE' 'true' }
        Say "Free space $([int]((Get-PSDrive C).Free / 1GB)) GiB"
    }
    foreach ($tool in 'tar.exe', 'cmd.exe', 'WindowsPowerShell\v1.0\powershell.exe') {
        if (-not (Test-Path "C:\Windows\System32\$tool")) { throw "Missing $tool" }
    }
    # The answer files and the logon settings hold the temporary password.
    Remove-Item -Force -ErrorAction SilentlyContinue C:\Windows\Panther\unattend.xml, C:\Windows\Panther\Unattend\unattend.xml
    $logon = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
    Set-ItemProperty $logon AutoAdminLogon 0
    Remove-ItemProperty $logon DefaultPassword -ErrorAction SilentlyContinue
    Say 'READY'
} catch {
    Say "FAILED $_"
}
$port.Close()
Stop-Computer -Force
"""


def fetch(name, cache):
    """Return a verified installer, downloading it once."""
    tool = TOOLS[name]
    algorithm = "sha512" if "sha512" in tool else "sha256"
    path = cache / tool["url"].rpartition("/")[2]
    if not path.exists():
        print("Downloading", tool["url"], flush=True)
        cache.mkdir(exist_ok=True)
        partial = path.with_name(path.name + ".partial")
        with urllib.request.urlopen(tool["url"], timeout=60) as reply, partial.open("wb") as stream:
            if not reply.url.startswith("https://"):
                raise ValueError(f"{name} was redirected away from HTTPS")
            shutil.copyfileobj(reply, stream)
        partial.rename(path)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, algorithm).hexdigest() != tool[algorithm]:
            raise ValueError(f"{path} does not match its pinned {algorithm}. Remove it and try again")
    return path


def press(work, key):
    """Send one key over QMP."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(5)
        sock.connect(str(work / "monitor"))
        with sock.makefile("rw") as stream:
            stream.readline()
            for request in (dict(execute="qmp_capabilities"),
                            dict(execute="send-key", arguments=dict(keys=[dict(type="qcode", data=key)]))):
                stream.write(json.dumps(request) + "\n")
                stream.flush()
                while "event" in json.loads(stream.readline()):
                    pass


def arguments(code, media, drivers):
    # Setup writes many gigabytes, which would otherwise fill the host's memory with cached writes.
    args = windows.arguments(code, False, windows.DIRECT)
    args.remove("-no-reboot")
    args[args.index("-nic") + 1] = "user,model=e1000e"
    args[args.index("-serial") + 1] = "file:serial"
    for index, image in enumerate(filter(None, (media, drivers, "answers.iso")), 1):
        args += ["-drive", f"if=none,id=cd{index},media=cdrom,readonly=on,format=raw,file={vm.drive_file(image)}",
                 "-device", f"ide-cd,bus=ide.{index},drive=cd{index},bootindex={index}"]
    return args


def start_setup(work, guest, end):
    """Run the setup script in an image that has already been installed."""
    def check():
        if guest.poll() is not None or time.monotonic() > end:
            raise RuntimeError("The image did not start. " + (work / "qemu.log").read_text()[-500:])

    while not (work / "qga").exists():
        check()
        time.sleep(0.1)
    with vm.channel(work, "qga") as connection:
        agent = windows.Agent(connection, check)
        windows.handshake(agent, 600)
        windows.inspect(agent)
        agent.call("guest-exec", path="C:\\Windows\\System32\\cmd.exe", arg=["/c", START])


def build(media, drivers, base, output, index, driver, size, minutes, tools, work):
    code, template = vm.find_firmware()
    (work / "vars.fd").write_bytes(template.read_bytes())
    answers = work / "answers"
    answers.mkdir()
    if base:
        (answers / "add-only").touch()
    else:
        (answers / "autounattend.xml").write_text(
            ANSWERS.replace("{index}", str(index)).replace("{password}", "Kz1-" + secrets.token_hex(16)))
    (answers / "kazeni-setup.ps1").write_text(SETUP.replace("__DRIVER__", driver).replace("\n", "\r\n"))
    entries = []
    for number, (name, installer) in enumerate(tools.items()):
        file = f"tool{number}{installer.suffix}"
        os.link(installer, answers / file)  # Both are in the output directory's file system.
        # Git reports 2.56.1.windows.2 for release 2.56.1.2.
        expect = ".".join(TOOLS[name]["version"].split(".")[:3])
        entries.append(dict(dict(expect=expect), **TOOLS[name], name=name, file=file))
    if entries:
        (answers / "tools.json").write_text(json.dumps(entries))
    if "node" in tools:
        shutil.copytree(JS, answers / "js")
    subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-J", "-r", "-V", "KAZENI", "-o", work / "answers.iso",
                    answers], check=True)
    if base:
        subprocess.run(["qemu-img", "convert", "-t", "none", "-T", "none", "-f", "qcow2", "-O", "qcow2", base,
                        work / "disk.qcow2"], check=True)
    else:
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "disk.qcow2", f"{size}G"], cwd=work, check=True)
    end, seen = time.monotonic() + minutes * 60, 0
    with (work / "qemu.log").open("wb") as log:
        guest = subprocess.Popen(arguments(code, media, drivers), cwd=work, stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=log)
        try:
            if base:
                start_setup(work, guest, end)
            for _ in range(0 if base else 20):  # The media asks for a key before it boots.
                time.sleep(1)
                if (work / "monitor").exists():
                    press(work, "ret")
            while guest.poll() is None:
                if time.monotonic() > end:
                    (output.parent / "windows-image-timeout.png").write_bytes(vm.capture(work))
                    raise TimeoutError(f"Windows setup did not finish. See {output.parent}/windows-image-timeout.png")
                time.sleep(2)
                lines = (work / "serial").read_text(errors="replace").splitlines()
                for line in lines[seen:]:
                    if "KAZENI " in line:
                        print(line.partition("KAZENI ")[2], flush=True)
                seen = len(lines)
        finally:
            if guest.poll() is None:
                guest.kill()
                guest.wait()
    if "KAZENI READY" not in (work / "serial").read_text(errors="replace"):
        raise RuntimeError("Windows setup failed. " + (work / "qemu.log").read_text()[-500:])
    # Windows trims deleted files, so a second, smaller copy is not worth the disk space.
    disk = work / "disk.qcow2"
    subprocess.run(["qemu-img", "check", "-q", disk], check=True)
    windows.check_image(disk)
    disk.chmod(0o400)
    os.link(disk, output)  # never replaces an existing image


def describe(image, expires_at=None):
    """Write the description beside an image and print what it says."""
    print("Starting the image offline to describe it", flush=True)
    with tempfile.TemporaryDirectory(dir=image.parent, prefix=".windows-image-") as directory:
        value = windows_images.describe(image, TOOLS, Path(directory), expires_at=expires_at)
    print(f"{value['edition']} {value['build']}")
    print("Tools: " + (", ".join(f"{tool['name']} {tool['version']}" for tool in value["tools"]) or "none found"))
    if value["expires_at"] is not None:
        print(f"Evaluation expires on {time.strftime('%Y-%m-%d', time.gmtime(value['expires_at']))}")
    print(f"Wrote {windows_images.description_path(image)}", flush=True)


def original_expiry(base):
    """The expiry in the description of the image that --from copies, if there is one."""
    try:
        found = windows_images.read_description(base)
    except ValueError as exc:
        print(f"Ignoring the description of {base}: {exc}", file=sys.stderr)
        return None
    info = base.stat()
    return found["expires_at"] if found and (found["size"], found["mtime_ns"]) == (info.st_size, info.st_mtime_ns) else None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", type=Path, nargs="*", metavar="PATH",
                        help="WINDOWS_ISO VIRTIO_ISO OUTPUT, or only OUTPUT with --from")
    parser.add_argument("--from", dest="base", type=Path, help="finished image to copy and add tools to")
    parser.add_argument("--describe", type=Path, metavar="IMAGE", help="describe an existing image and exit")
    parser.add_argument("--accept-eula", action="store_true",
                        help="you accept Microsoft's licence terms for this edition (needed to build)")
    parser.add_argument("--tools", default="", help="all, or a comma-separated list of: " + ", ".join(TOOLS))
    parser.add_argument("--accept-visual-studio-terms", action="store_true",
                        help="you accept Microsoft's licence terms for Visual Studio Build Tools (needed for cpp)")
    parser.add_argument("--index", type=int, default=1, help="edition number on the media (default: 1)")
    parser.add_argument("--driver", default="2k22", help="Windows version directory on the virtio-win media")
    parser.add_argument("--size", type=int, default=64, help="virtual disk size in GiB")
    parser.add_argument("--minutes", type=int, default=120)
    parser.add_argument("--registering", action="store_true", help=argparse.SUPPRESS)  # ci images setup does the rest
    args = parser.parse_args()
    if args.describe:
        if args.paths or args.base or args.tools:
            parser.error("--describe takes only the image to describe")
        describe(args.describe.resolve(strict=True))
        sys.exit()
    if not args.accept_eula:
        parser.error("building an image needs --accept-eula")
    if len(args.paths) != (1 if args.base else 3):
        parser.error("expected WINDOWS_ISO VIRTIO_ISO OUTPUT, or --from IMAGE OUTPUT")
    if args.base and not args.tools:
        parser.error("--from needs --tools")
    *sources, target = [path.absolute() for path in args.paths]
    media, drivers = sources or (None, None)
    if target.exists():
        parser.error(f"{target} already exists")
    names = list(TOOLS) if args.tools == "all" else [name for name in args.tools.split(",") if name]
    if unknown := set(names) - set(TOOLS):
        parser.error("unknown tools: " + ", ".join(sorted(unknown)))
    if "cpp" in names and not args.accept_visual_studio_terms:
        parser.error("cpp installs Visual Studio Build Tools. Read Microsoft's terms, then add "
                     "--accept-visual-studio-terms")
    for path in filter(None, (media, drivers, args.base)):
        path.resolve(strict=True)
    if args.base:
        windows.check_image(args.base.absolute())
    installers = {name: fetch(name, target.parent / "tools") for name in dict.fromkeys(names)}
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".windows-image-") as directory:
        build(media, drivers, args.base and args.base.absolute(), target, args.index, args.driver, args.size,
              args.minutes, installers, Path(directory))
    print(f"Created {target}", flush=True)
    try:
        describe(target.resolve(), args.base and original_expiry(args.base.resolve()))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"The image is complete but could not be described: {exc}\n"
              f"Try again with python3 {Path(__file__).resolve()} --describe {target}", file=sys.stderr)
    if not args.registering:
        print(f"Register it with python3 -m kazeni ci images add NAME {target}")
