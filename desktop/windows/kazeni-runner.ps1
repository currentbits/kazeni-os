# Kazeni Windows CI guest runner (Windows PowerShell 5.1 or later).
#
# Do not install this file in the base image. For every job the Kazeni host
# copies it into a fresh disposable guest at C:\kazeni-ci\runner.ps1 through
# the QEMU guest agent and calls it with fixed actions and integers only. It
# reads host-written files under C:\kazeni-ci\in and writes below C:\kazeni-ci.
# Workflow text never appears on a command line. All output is untrusted by
# the host, which bounds and verifies it.
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('prepare', 'inputs', 'step', 'artifact')]
    [string]$Action,
    [Parameter(Position = 1)][int]$Index = 0,
    [Parameter(Position = 2)][long]$Limit = 0
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Root = 'C:\kazeni-ci'
$In = Join-Path $Root 'in'
$Out = Join-Path $Root 'out'
$Checkout = Join-Path $Root 'src'
$System = Join-Path $env:SystemRoot 'System32'
$PowerShell = Join-Path $System 'WindowsPowerShell\v1.0\powershell.exe'
$Cmd = Join-Path $System 'cmd.exe'
$Tar = Join-Path $System 'tar.exe'
$LiveLimit = 32KB + 1  # One byte more than the host keeps, so that it can tell the log was cut.
$TimedOut = 124
$Reserved = '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$'

function Fail([string]$Message) {
    [Console]::Out.WriteLine('KAZENI-ERROR ' + $Message)
    exit 3
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Test-Component([string]$Part) {
    if ($Part -eq '' -or $Part -eq '.' -or $Part -eq '..') { return $false }
    if ($Part -match '[\\:*?"<>|\x00-\x1f\x7f]') { return $false }
    if ($Part.EndsWith('.') -or $Part.EndsWith(' ')) { return $false }
    if ($Part.Split('.')[0] -match $Reserved) { return $false }
    return $true
}

# Paths below are fixed and contain no spaces or quotes, so no quoting is needed.
# The guest agent cannot open a log that is still being written, so a running step's
# new output is also published as finished files named LOG.0, LOG.1 and so on.
function Publish-Output([string]$Log, [long]$Offset, [int]$Part) {
    $share = [System.IO.FileShare]::ReadWrite -bor [System.IO.FileShare]::Delete
    $stream = New-Object System.IO.FileStream $Log, 'Open', 'Read', $share
    try {
        [void]$stream.Seek($Offset, [System.IO.SeekOrigin]::Begin)
        $buffer = New-Object byte[] ($LiveLimit - $Offset)
        $count = $stream.Read($buffer, 0, $buffer.Length)
    } finally { $stream.Dispose() }
    if ($count -gt 0) {
        $target = [System.IO.File]::Create($Log + '.tmp')
        try { $target.Write($buffer, 0, $count) } finally { $target.Dispose() }
        [System.IO.File]::Move($Log + '.tmp', $Log + '.' + $Part)
    }
    return $count
}

# Join a new job object before a step starts, so that everything the step starts belongs to
# it as well, including processes whose parent has already ended. Stopping the job ends this
# runner too, and the given code becomes its exit status.
function Enter-Job {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class KazeniJob {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateJobObject(IntPtr attributes, string name);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool TerminateJobObject(IntPtr job, uint code);
    [DllImport("kernel32.dll")]
    private static extern IntPtr GetCurrentProcess();
    private static IntPtr job;
    public static bool Enter() {
        job = CreateJobObject(IntPtr.Zero, null);
        return job != IntPtr.Zero && AssignProcessToJobObject(job, GetCurrentProcess());
    }
    public static bool Stop(int code) { return TerminateJobObject(job, (uint)code); }
}
'@
    if (-not [KazeniJob]::Enter()) { throw 'Windows could not limit the running time of this step' }
}

function Invoke-Redirected([string]$CommandLine, [string]$Log, [string]$Directory, [switch]$Live, [long]$Seconds = 0) {
    if ($Seconds -gt 0) { Enter-Job }
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $Cmd
    $info.Arguments = '/d /c ' + $CommandLine + ' <NUL >' + $Log + ' 2>&1'
    $info.WorkingDirectory = $Directory
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $process = [System.Diagnostics.Process]::Start($info)
    $offset = [long]0
    $part = 0
    while (-not $process.WaitForExit(500)) {
        if ($Seconds -gt 0 -and $watch.Elapsed.TotalSeconds -ge $Seconds) { [void][KazeniJob]::Stop($TimedOut) }
        if (-not $Live -or $offset -ge $LiveLimit) { continue }
        try {
            $count = Publish-Output $Log $offset $part
            if ($count -gt 0) { $offset += $count; $part++ }
        } catch { }  # The complete log is still read when the step ends.
    }
    $process.WaitForExit()
    return $process.ExitCode
}

function Test-FileIntegrity([string]$Path, $Size, $Sha256) {
    $item = Get-Item -LiteralPath $Path -Force
    return ($item.Length -eq [long]$Size) -and ((Get-Sha256 $Path) -eq [string]$Sha256)
}

# Return a directory below the checkout, or nothing if it is missing or a link is on the way.
function Find-Directory([string[]]$Parts, [switch]$Create) {
    $current = $Checkout
    foreach ($part in $Parts) {
        if (-not (Test-Component $part)) { return $null }
        $current = Join-Path $current $part
        $item = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if ($null -eq $item -and $Create) { $item = [System.IO.Directory]::CreateDirectory($current) }
        if (-not ($item -is [System.IO.DirectoryInfo])) { return $null }
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { return $null }
    }
    return $current
}

function Invoke-Inputs {
    $manifest = [System.IO.File]::ReadAllText((Join-Path $In 'inputs.json')) | ConvertFrom-Json
    $entries = @($manifest.entries)
    if ($entries.Count -ne $Index) { Fail 'Inconsistent input manifest' }
    for ($i = 0; $i -lt $entries.Count; $i++) {
        $label = 'Input ' + ($i + 1) + ': '
        $file = Join-Path $In ('input-' + $i + '.bin')
        if (-not (Test-FileIntegrity $file $entries[$i].size $entries[$i].sha256)) {
            Fail ($label + 'it failed its integrity check in the guest')
        }
        $parts = @(([string]$entries[$i].path).Split('/'))
        $name = $parts[$parts.Count - 1]
        if (-not (Test-Component $name)) { Fail ($label + 'unsafe path') }
        $directory = Find-Directory @($parts | Select-Object -First ($parts.Count - 1)) -Create
        if ($null -eq $directory) { Fail ($label + 'its path follows a link or a file') }
        $target = Join-Path $directory $name
        if ($null -ne (Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue)) {
            Fail ($label + 'its path already exists in the checkout')
        }
        [System.IO.File]::Move($file, $target)  # Move never replaces an existing file.
    }
    [Console]::Out.WriteLine('KAZENI-INPUTS ' + $entries.Count)
}

function Invoke-Prepare {
    $manifest = [System.IO.File]::ReadAllText((Join-Path $In 'manifest.json')) | ConvertFrom-Json
    if ($manifest.version -ne 1) { Fail 'Unsupported manifest version' }
    $source = Join-Path $In 'source.tar'
    if (-not (Test-FileIntegrity $source $manifest.source.size $manifest.source.sha256)) {
        Fail 'Source archive integrity check failed'
    }
    if (-not (Test-Path -LiteralPath $Tar -PathType Leaf)) { Fail 'tar.exe is missing from System32' }
    New-Item -ItemType Directory -Path $Checkout | Out-Null
    $code = Invoke-Redirected ($Tar + ' -x -f ' + $source + ' -C ' + $Checkout) (Join-Path $Out 'extract.log') $Root
    if ($code -ne 0) { Fail ('tar.exe could not extract the source archive (exit ' + $code + ')') }

    $count = [int]$manifest.dependency_count
    if ($count -gt 0) {
        $entries = @($manifest.dependencies)
        if ($entries.Count -ne $count) { Fail 'Inconsistent dependency manifest' }
        $target = Join-Path $Checkout '.kazeni-deps'
        if (Test-Path -LiteralPath $target) { Fail 'The source tree already contains .kazeni-deps' }
        New-Item -ItemType Directory -Path $target | Out-Null
        $seen = @{}
        for ($i = 0; $i -lt $count; $i++) {
            $name = [string]$entries[$i].name
            if ($name -cnotmatch '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$' -or -not (Test-Component $name)) {
                Fail 'Unsupported dependency filename'
            }
            $key = $name.ToLowerInvariant()
            if ($seen.ContainsKey($key)) { Fail 'Dependency filenames collide' }
            $seen[$key] = $true
            $file = Join-Path $In ('dep-' + $i + '.bin')
            if (-not (Test-FileIntegrity $file $entries[$i].size $entries[$i].sha256)) {
                Fail 'Dependency integrity check failed'
            }
            Move-Item -LiteralPath $file -Destination (Join-Path $target $name)
        }
    }
    [Console]::Out.WriteLine('KAZENI-PREPARED ' + $count)
}

function Invoke-Step {
    $script = Join-Path $In ('step-' + $Index + '.ps1')
    if (-not (Test-Path -LiteralPath $script -PathType Leaf)) { Fail 'Missing step script' }
    $log = Join-Path $Out ('step-' + $Index + '.log')
    $directory = $Checkout
    $file = Join-Path $In ('step-' + $Index + '.dir')
    try {
        if (Test-Path -LiteralPath $file -PathType Leaf) {
            $strict = New-Object System.Text.UTF8Encoding $false, $true
            $directory = Find-Directory ([System.IO.File]::ReadAllText($file, $strict).Split('/'))
            if ($null -eq $directory) { throw 'Its working directory is missing, is not a directory or follows a link' }
        }
        $line = $PowerShell + ' -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File ' + $script
        $code = Invoke-Redirected $line $log $directory -Live -Seconds $Limit
    } catch {
        # Nobody reads this process's output during a step, so explain the failure in its log.
        [System.IO.File]::WriteAllText($log, 'Kazeni could not start this step. ' + $_.Exception.Message + "`r`n")
        $code = 1
    }
    exit $code
}

function Invoke-Artifact {
    $strict = New-Object System.Text.UTF8Encoding $false, $true
    $relative = [System.IO.File]::ReadAllText((Join-Path $In ('artifact-' + $Index + '.txt')), $strict)
    $parts = $relative.Split('/')
    $current = $Checkout
    $item = $null
    for ($i = 0; $i -lt $parts.Length; $i++) {
        if (-not (Test-Component $parts[$i])) { Fail 'Unsafe artifact path' }
        $current = Join-Path $current $parts[$i]
        $item = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if ($null -eq $item) { Fail 'Missing or unreadable regular artifact file' }
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            Fail 'Artifact paths cannot traverse links or junctions'
        }
        $last = ($i -eq $parts.Length - 1)
        if ($last -and -not ($item -is [System.IO.FileInfo])) { Fail 'Missing or unreadable regular artifact file' }
        if (-not $last -and -not ($item -is [System.IO.DirectoryInfo])) {
            Fail 'Missing or unreadable regular artifact file'
        }
    }
    if ($item.Length -gt $Limit) { Fail 'Artifact exceeds size limit' }
    $bytes = [System.IO.File]::ReadAllBytes($current)
    if ($bytes.Length -gt $Limit) { Fail 'Artifact exceeds size limit' }
    [System.IO.File]::WriteAllBytes((Join-Path $Out ('artifact-' + $Index + '.bin')), $bytes)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $hash = -join ($sha.ComputeHash($bytes) | ForEach-Object { $_.ToString('x2') })
    [Console]::Out.WriteLine('KAZENI-ARTIFACT ' + $bytes.Length + ' ' + $hash)
}

try {
    if ($env:SystemRoot -match '\s') { Fail 'SystemRoot must not contain spaces' }
    switch ($Action) {
        'prepare' { Invoke-Prepare }
        'inputs' { Invoke-Inputs }
        'step' { Invoke-Step }
        'artifact' { Invoke-Artifact }
    }
} catch {
    Fail ('Runner error: ' + $_.Exception.Message)
}
exit 0
