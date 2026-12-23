<#
Updates iphonectl in this folder from its git repository. Called by "iphonectl update".

  iphonectl update          show what is new, ask, and install it
  iphonectl update check    only show what is new
  iphonectl update -Yes     install without asking

The folder becomes a git clone the first time. Phones, pairings and settings are stored elsewhere and
are not touched. If something goes wrong halfway, the previous version is put back.
#>
param([switch]$CheckOnly, [switch]$Yes)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
$Dir = Get-FullDir $PSScriptRoot
$Me = @('-c', 'user.name=iphonectl', '-c', 'user.email=iphonectl@localhost', '-c', 'commit.gpgsign=false')

function Fail([string]$Message) { [Console]::Error.WriteLine("error: $Message"); exit 1 }

# Run git in this folder and return its output. Its own messages stay visible.
function Invoke-Git([string[]]$Arguments, [string]$OnError) {
    $ErrorActionPreference = 'Continue'   # git reports progress on stderr, which is not an error
    $out = & git -C $Dir @Arguments
    if ($LASTEXITCODE -ne 0) { Fail $(if ($OnError) { $OnError } else { "git $($Arguments[0]) failed (see the message above)" }) }
    $out
}
function Test-Git([string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'
    try { & git -C $Dir @Arguments 2>$null | Out-Null } catch { }
    $LASTEXITCODE -eq 0
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Fail 'git is not installed. Run "winget install -e --id Git.Git", open a new terminal, and try again'
}

# ---- The first time, turn the folder into a clone, with the installed version as the starting point.
if (-not (Test-Path -LiteralPath (Join-Path $Dir '.git'))) {
    Write-Host "Connecting this folder to $RepoUrl"
    Invoke-Git @('init', '-q', '-b', 'before-update')
    Invoke-Git @('config', 'iphonectl.managed', 'true')
    Invoke-Git @('remote', 'add', 'origin', $RepoUrl)
}
$branch = "$(Invoke-Git @('symbolic-ref', '--short', 'HEAD') 'this folder is not on a branch. Run: git switch main')"
if ($branch -ne $RepoBranch -and $branch -ne 'before-update') { Fail "this folder is on the git branch '$branch'. Switch to $RepoBranch first" }

if (-not (Test-Git @('fetch', '--quiet', 'origin', "+refs/heads/${RepoBranch}:refs/remotes/origin/$RepoBranch"))) {
    # Once more, visibly, so that git can ask for a sign-in or show what is wrong.
    Invoke-Git @('fetch', 'origin', "+refs/heads/${RepoBranch}:refs/remotes/origin/$RepoBranch") "could not read $RepoUrl. Check that this PC is online and signed in to a GitHub account that can see it, and that something was pushed to its $RepoBranch branch"
}
$new = "origin/$RepoBranch"

if ($branch -eq 'before-update') {
    $existing = @(($ProgramFileNames + $RepoFileNames) | Where-Object { Test-Path -LiteralPath (Join-Path $Dir $_) })
    Invoke-Git (@('add', '-f', '--') + $existing)
    if (-not (Test-Git @('rev-parse', '-q', '--verify', 'HEAD')) -or -not (Test-Git @('diff', '--cached', '--quiet'))) {
        Invoke-Git ($Me + @('commit', '-q', '-m', 'Installed version before the first update'))
    }
}
elseif (@(Invoke-Git @('status', '--porcelain', '--untracked-files=no')).Count -gt 0) {
    Invoke-Git @('status', '--short', '--untracked-files=no')
    Fail 'the files above were changed on this PC. Commit them, or undo the changes with "git restore .", and try again'
}

# ---- What is new?
$old = "$(Invoke-Git @('rev-parse', 'HEAD'))"
if (Test-Git @('merge-base', '--is-ancestor', $new, 'HEAD')) {
    Write-Host "iphonectl is up to date ($(Invoke-Git @('log', '-1', '--format=%h, %cd', '--date=short', $new)))." -ForegroundColor Green
    exit 0
}
if ($branch -eq $RepoBranch -and -not (Test-Git @('merge-base', '--is-ancestor', 'HEAD', $new))) {
    Fail 'this folder has commits that are not in the repository. Push them, or merge by hand'
}
$changed = @(Invoke-Git @('diff', '--name-only', 'HEAD', $new))
if ($branch -eq $RepoBranch) {
    Write-Host 'New in this update:' -ForegroundColor Cyan
    Invoke-Git @('log', '--format=  %h  %cd  %an: %s', '--date=short', "HEAD..$new")
}
else { Write-Host "Latest version: $(Invoke-Git @('log', '-1', '--format=%h, %cd, %an: %s', '--date=short', $new))" -ForegroundColor Cyan }
Write-Host "Files that change: $(if ($changed) { $changed -join ', ' } else { 'none' })"
if ($CheckOnly) { Write-Host 'To install it, run: iphonectl update'; exit 0 }

# ---- Install it.
$dashboards = @()
try {
    $dashboards = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" |
        Where-Object { "$($_.CommandLine)" -like '*dashboard.py*' -and "$($_.CommandLine)".Contains($Dir) })
} catch { }
if ($dashboards.Count -gt 0) { Fail 'the dashboard is running. Stop it with Ctrl+C in its window, and try again' }
if (-not $Yes -and (Read-Host 'Install this update? [y/N]') -notmatch '^\s*y') { Write-Host 'Nothing was changed.'; exit 1 }

Invoke-Git @('checkout', '-q', '-B', $RepoBranch, $new) 'the update could not be installed. The files were not changed'
Test-Git @('branch', '--set-upstream-to', $new, $RepoBranch) | Out-Null

if ($changed -contains 'requirements.txt') {
    Write-Host 'Updating the Python packages...'
    $python = Join-Path $Dir 'venv\Scripts\python.exe'
    $ErrorActionPreference = 'Continue'
    & $python -m pip install --disable-pip-version-check --only-binary ':all:' -q -r (Join-Path $Dir 'requirements.txt') | Out-Host
    $worked = $LASTEXITCODE -eq 0
    $ErrorActionPreference = 'Stop'
    if (-not $worked) {
        Invoke-Git @('checkout', '-q', '-f', '-B', $branch, $old)
        Fail 'the Python packages could not be updated, so the previous version was put back. If iphonectl misbehaves, run setup.cmd'
    }
}
Write-Host "iphonectl was updated to $(Invoke-Git @('log', '-1', '--format=%h')). Phones and pairings were not touched." -ForegroundColor Green
if ($changed -contains 'setup.ps1') { Write-Host 'The setup changed too. Run setup.cmd once.' -ForegroundColor Yellow }
if ($changed -contains 'completion.ps1') { Write-Host 'Open a new terminal for the new tab completion.' }
exit 0
