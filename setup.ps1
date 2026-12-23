<#
Sets up iphonectl in the folder this file is in, on a 64-bit Windows 10/11 PC.
Safe to run again at any time, for example after moving the folder.

  setup.cmd               check everything, offer to install what is missing
  setup.cmd -CheckOnly    only report, change nothing
  setup.cmd -Yes          answer yes to every question

It never touches a phone.
#>
param([switch]$CheckOnly, [switch]$Yes)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
. (Join-Path $PSScriptRoot 'lib.ps1')
$InstallDir = Get-FullDir $PSScriptRoot
$PmdVersion = if ((Get-Content (Join-Path $InstallDir 'requirements.txt') -Raw) -match '(?m)^pymobiledevice3==([0-9.]+)') { $Matches[1] } else { 'unknown' }
$Problems = New-Object System.Collections.Generic.List[string]

function Ok([string]$m)   { Write-Host "  [ OK ] $m" -ForegroundColor Green }
function Warn([string]$m) { Write-Host "  [WARN] $m" -ForegroundColor Yellow }
function Bad([string]$m)  { Write-Host "  [FAIL] $m" -ForegroundColor Red; $Problems.Add($m) }
function Step([string]$m) { Write-Host "`n$m" -ForegroundColor Cyan }

function Ask([string]$Question) {
    if ($CheckOnly) { return $false }
    if ($Yes) { return $true }
    return ((Read-Host "  $Question [y/N]") -match '^\s*y')
}

function Finish {
    Write-Host ''
    if ($Problems.Count -eq 0) {
        Write-Host 'Everything is ready.' -ForegroundColor Green
        Write-Host 'Open a NEW terminal, plug in one unlocked iPhone, and run:'
        Write-Host '  iphonectl add test1 <phone-ip>'
        exit 0
    }
    Write-Host "$($Problems.Count) problem(s) left:" -ForegroundColor Red
    $Problems | ForEach-Object { Write-Host "  - $_" }
    Write-Host 'Fix these and run setup.cmd again.'
    exit 1
}

# Run a program quietly. Returns its output, or $null if it is missing or fails.
function Try-Run([string]$Exe, [string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'   # PowerShell 5.1 treats stderr as an error otherwise
    try {
        $out = & $Exe @Arguments 2>$null
        if ($LASTEXITCODE -eq 0) { return ($out -join "`n") }
    } catch { }
    return $null
}

function Install-WithWinget([string]$Id, [string]$Label, [string]$Manual) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Warn "winget is not available. Install by hand: $Manual"
        return
    }
    if (-not (Ask "Install $Label with winget? This accepts its license terms.")) { return }
    $ErrorActionPreference = 'Continue'
    & winget install -e --id $Id --source winget --accept-source-agreements --accept-package-agreements | Out-Host
    # winget's exit code is not reliable for "already installed", so the caller checks again.
}

# Find a 64-bit Python 3.10-3.14, trying 3.13 first. Returns its path and version.
function Find-Python {
    $probe = "import sys,sysconfig; print('%d.%d.%d|%s|%s' % (sys.version_info[:3] + (sysconfig.get_platform(), sys.executable)))"
    $tries = New-Object System.Collections.ArrayList
    foreach ($v in '3.13', '3.12', '3.14', '3.11', '3.10') {
        [void]$tries.Add(@('py', "-$v"))
        $n = $v.Replace('.', '')
        foreach ($root in "$env:LOCALAPPDATA\Programs\Python", $env:ProgramFiles) {
            [void]$tries.Add(@("$root\Python$n\python.exe"))
        }
    }
    [void]$tries.Add(@('python'))
    $script:Rejected = @()
    foreach ($t in $tries) {
        $cmd = Get-Command $t[0] -CommandType Application, Function -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $cmd) { continue }
        # This one is only a shortcut that opens the Microsoft Store.
        if ("$($cmd.Source)" -like '*\WindowsApps\python*.exe') { continue }
        $pre = @($t | Select-Object -Skip 1)
        $out = Try-Run $t[0] ($pre + @('-c', $probe))
        if ("$out" -notmatch '^(\d+)\.(\d+)\.(\d+)\|([^|]+)\|(.+)$') { continue }
        $major = [int]$Matches[1]; $minor = [int]$Matches[2]
        $found = [pscustomobject]@{ Version = "$major.$minor.$($Matches[3])"; Platform = $Matches[4]; Path = $Matches[5].Trim() }
        if ($major -eq 3 -and $minor -ge 10 -and $minor -le 14 -and $found.Platform -eq 'win-amd64') { return $found }
        $script:Rejected += "$($found.Version) ($($found.Platform))"
    }
    return $null
}

function Test-Host([string]$HostName) {
    $client = New-Object System.Net.Sockets.TcpClient
    try { return ($client.ConnectAsync($HostName, 443).Wait(5000) -and $client.Connected) }
    catch { return $false }
    finally { $client.Dispose() }
}

Write-Host "iphonectl setup$(if ($CheckOnly) { ' (check only, nothing will be changed)' })"

Write-Host "folder: $InstallDir"

# Double-clicking setup.cmd inside a zip runs it from a temporary folder that Windows deletes later.
if ($env:TEMP -and "$InstallDir\".StartsWith("$($env:TEMP.TrimEnd('\'))\", [StringComparison]::OrdinalIgnoreCase)) {
    Bad 'this is a temporary folder. Extract the whole zip to a permanent folder and run setup.cmd from there'
    Finish
}

# ---------------------------------------------------------------- Windows
Step '1. Windows'
$arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
if ($arch -ne 'AMD64') { Bad "this PC is $arch; an Intel/AMD 64-bit PC is needed"; Finish }
$build = [Environment]::OSVersion.Version.Build
if ([Environment]::OSVersion.Version.Major -lt 10) { Bad 'Windows 10 or 11 is needed'; Finish }
Ok "64-bit Windows, build $build"
$me = New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())
if ($me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Warn "running as administrator ($env:USERNAME). Pairing belongs to one Windows user, so always use this same account"
} else { Ok "user: $env:USERNAME (always use this account for iphonectl)" }

# ---------------------------------------------------------------- Internet
Step '2. Internet'
foreach ($h in 'pypi.org', 'files.pythonhosted.org', 'raw.githubusercontent.com') {
    if (Test-Host $h) { Ok $h }
    elseif ($h -like 'raw*') { Bad "cannot reach $h (needed to download the iOS developer image)" }
    else { Bad "cannot reach $h (needed to install Python packages)" }
}

# ---------------------------------------------------------------- Python
Step '3. Python (64-bit, 3.10 to 3.14)'
$python = Find-Python
if (-not $python) {
    if ($Rejected) { Warn "found, but not usable: $(($Rejected | Select-Object -Unique) -join ', ')" }
    Install-WithWinget 'Python.Python.3.13' 'Python 3.13' 'https://www.python.org/downloads/windows/ (64-bit installer, 3.13)'
    $python = Find-Python
}
if ($python) { Ok "Python $($python.Version) at $($python.Path)" } else { Bad 'no suitable Python installed' }

# ---------------------------------------------------------------- Apple driver
Step '4. Apple USB driver (from iTunes)'
$serviceName = 'Apple Mobile Device Service'
$service = Get-Service -Name $serviceName -ErrorAction SilentlyContinue
if (-not $service) {
    Install-WithWinget 'Apple.iTunes' 'iTunes' 'https://www.apple.com/itunes/ (the Windows installer, not the Microsoft Store one)'
    $service = Get-Service -Name $serviceName -ErrorAction SilentlyContinue
}
if (-not $service) { Bad "$serviceName is not installed" }
else {
    if ($service.Status -ne 'Running' -and (Ask "$serviceName is stopped. Start it?")) {
        try { Start-Service -Name $serviceName } catch { Warn 'could not start it; open services.msc as administrator, or reboot' }
        $service = Get-Service -Name $serviceName
    }
    if ($service.Status -eq 'Running') { Ok "$serviceName is running" } else { Bad "$serviceName is not running" }
    Warn 'keep iTunes closed, and NEVER click Restore or Update in it: Restore wipes the phone and its keys'
}

# ---------------------------------------------------------------- iphonectl
Step "5. iphonectl in $InstallDir"
$venvPython = Join-Path $InstallDir 'venv\Scripts\python.exe'

$missing = @($ProgramFileNames | Where-Object { -not (Test-Path -LiteralPath (Join-Path $InstallDir $_)) })
if ($missing) { Bad "missing files: $($missing -join ', '). Extract the whole zip again" }
else {
    if (-not $CheckOnly) { $ProgramFileNames | ForEach-Object { Unblock-File -LiteralPath (Join-Path $InstallDir $_) } }
    $old = Join-Path $InstallDir $OldScript
    if (Test-Path -LiteralPath $old) {
        if ($CheckOnly) { Warn "$OldScript is from an earlier version and gets in the way; run setup.cmd to remove it" }
        else { Remove-Item -LiteralPath $old -Force; Ok "removed $OldScript from an earlier version" }
    }
    Ok 'files are in place'
}

function Get-PmdVersion {
    if (-not (Test-Path $venvPython)) { return $null }
    Try-Run $venvPython @('-c', "import importlib.metadata as m; print(m.version('pymobiledevice3'))")
}

$have = Get-PmdVersion
if ($have -ne $PmdVersion -and $python -and -not $CheckOnly) {
    Write-Host '  Installing Python packages (about 100, this takes a few minutes)...'
    $ErrorActionPreference = 'Continue'
    & $python.Path -m venv --clear (Join-Path $InstallDir 'venv') | Out-Host
    if ($LASTEXITCODE -eq 0) {
        & $venvPython -m pip install --disable-pip-version-check --only-binary ':all:' -q -r (Join-Path $InstallDir 'requirements.txt') | Out-Host
    }
    $ErrorActionPreference = 'Stop'
    $have = Get-PmdVersion
}
if ($have -ne $PmdVersion) { Bad "pymobiledevice3 $PmdVersion is not installed (found: $(if ($have) { $have } else { 'none' }))" }
elseif ("$(Try-Run $venvPython @('-m', 'pymobiledevice3', 'version'))" -notmatch [regex]::Escape($PmdVersion)) {
    Bad "pymobiledevice3 is installed but does not start; run: $venvPython -m pymobiledevice3 version"
}
else { Ok "pymobiledevice3 $have starts correctly" }

if (Test-UserPath $InstallDir) { Ok 'iphonectl is on your PATH' }
elseif ($CheckOnly) { Warn "$InstallDir is not on your PATH" }
else { Add-UserPath $InstallDir; Ok 'added iphonectl to your PATH (applies to new terminals)' }

# Another copy on the PATH, such as C:\iphonectl from the first version of setup, could run instead of this one.
$others = @((Get-UserPath) -split ';' | Where-Object { $_ } | ForEach-Object { $_.TrimEnd('\') } |
    Where-Object { $_ -ne $InstallDir -and (Test-Path -LiteralPath (Join-Path $_ 'iphonectl.cmd')) } | Select-Object -Unique)
foreach ($o in $others) {
    if ($have -eq $PmdVersion -and (Ask "Another copy is in $o. Remove it? Your phones stay paired.")) {
        try { Remove-Program $o; Ok "removed the other copy in $o" }
        catch { Bad "could not fully remove $o (close programs using it): $($_.Exception.Message)" }
    }
    elseif ($CheckOnly) { Warn "another copy is on your PATH: $o" }
    else { Remove-UserPath $o; Warn "kept the other copy in $o, but took it off your PATH" }
}

# ---------------------------------------------------------------- Sleep
Step '6. Sleep'
function Get-SleepSeconds {
    # The last two hex numbers are the plugged-in and battery values, in every Windows language.
    $hex = [regex]::Matches("$(Try-Run 'powercfg' @('/query', 'SCHEME_CURRENT', 'SUB_SLEEP', 'STANDBYIDLE'))", '0x[0-9a-fA-F]{8}')
    if ($hex.Count -lt 2) { return $null }
    [Convert]::ToInt64($hex[$hex.Count - 2].Value, 16)
}
$sleep = Get-SleepSeconds
if ($sleep -gt 0 -and (Ask "This PC sleeps after $($sleep / 60) min when plugged in. Turn that off?")) {
    Set-Content -LiteralPath (Join-Path $InstallDir $SleepNote) -Value ([string]($sleep / 60))
    [void](Try-Run 'powercfg' @('/change', 'standby-timeout-ac', '0'))
    $sleep = Get-SleepSeconds
}
if ($null -eq $sleep) { Warn 'could not read the sleep setting; check it in Settings > System > Power' }
elseif ($sleep -eq 0) { Ok 'the PC does not sleep when plugged in' }
else { Warn "the PC sleeps after $($sleep / 60) min; the phones cannot be controlled while it sleeps" }

# ---------------------------------------------------------------- Tab completion
Step '7. Tab completion in PowerShell'
# The policy that new Windows PowerShell windows get. This one runs with a temporary "Bypass".
function Get-ScriptPolicy {
    $set = Get-ExecutionPolicy -List | Where-Object { "$($_.Scope)" -ne 'Process' -and "$($_.ExecutionPolicy)" -ne 'Undefined' } | Select-Object -First 1
    if ($set) { "$($set.ExecutionPolicy)" } else { 'Restricted' }
}
# Open a real new PowerShell, with the profile and normal policy, and ask it to complete "iphonectl b".
function Test-NewWindow([string]$Edition) {
    $exe = if ($Edition -eq 'PowerShell') { 'pwsh' } else { 'powershell' }
    $path = $env:Path; $policy = $env:PSExecutionPolicyPreference
    try {
        $env:Path = "$InstallDir;$path"
        $env:PSExecutionPolicyPreference = $null   # setup.cmd's temporary "Bypass" would be inherited
        $out = Try-Run $exe @('-NoLogo', '-Command', "(TabExpansion2 'iphonectl b' 11).CompletionMatches | ForEach-Object { 'match:' + `$_.CompletionText }")
    }
    finally { $env:Path = $path; $env:PSExecutionPolicyPreference = $policy }
    if ("$out" -match 'match:battery') { Ok "tested in a new $Edition window: works" }
    else { Bad "tab completion does not work in a new $Edition window. Policy: $(Get-ScriptPolicy). Profile: $(Get-ProfileFile $Edition)" }
}
$editions = @('WindowsPowerShell')
if (Get-Command pwsh -ErrorAction SilentlyContinue) { $editions += 'PowerShell' }
$todo = @($editions | Where-Object { -not (Test-Completion $_ $InstallDir) })
if ($todo.Count -eq 0) { Ok 'installed' }
elseif (-not (Ask 'Add tab completion to your PowerShell profile?')) { Warn 'not installed (optional)' }
else {
    foreach ($edition in $todo) {
        # PowerShell 7 allows local scripts by default. Windows PowerShell does not, and would show an error in every new window.
        if ($edition -eq 'WindowsPowerShell' -and (Get-ScriptPolicy) -in 'Restricted', 'AllSigned') {
            if ((Get-ScriptPolicy) -eq 'Restricted' -and (Ask 'Windows blocks profile scripts. Allow local scripts for your user (policy RemoteSigned)?')) {
                # Reports an error because of the temporary policy even when it works, so check the result instead.
                try { Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned -Force } catch { }
                if ((Get-ScriptPolicy) -eq 'RemoteSigned') { Set-Content -LiteralPath (Join-Path $InstallDir $PolicyNote) -Value 'RemoteSigned set by setup' }
            }
            if ((Get-ScriptPolicy) -in 'Restricted', 'AllSigned') { Warn 'skipped for Windows PowerShell, because scripts are blocked'; continue }
        }
        Add-Completion $edition $InstallDir
        Ok "added for $edition (applies to new windows)"
    }
}

foreach ($edition in $editions) { if (Test-Completion $edition $InstallDir) { Test-NewWindow $edition } }

Finish
