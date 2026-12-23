<#
Removes iphonectl from this PC.

  uninstall.cmd         ask before each step
  uninstall.cmd -Yes    remove everything, including pairings and the phone list

It never erases a phone or touches its passcode, apps or keys.
Python and iTunes stay, because other programs may use them.
#>
param([switch]$Yes)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
. (Join-Path $PSScriptRoot 'lib.ps1')

$Dir        = Get-FullDir $PSScriptRoot
$Conf       = Join-Path $HOME '.iphonectl'
$Phones     = Join-Path $Conf 'phones.csv'
$PmdHome    = Join-Path $HOME '.pymobiledevice3'
$VenvPython = Join-Path $Dir 'venv\Scripts\python.exe'

function Ask([string]$Question) {
    if ($Yes) { return $true }
    return ((Read-Host "$Question [y/N]") -match '^\s*y')
}

Write-Host "This removes iphonectl from $Dir"
if (-not (Ask 'Continue?')) { Write-Host 'Nothing was changed.'; exit 1 }

$list = @()
if (Test-Path $Phones) { $list = @(Import-Csv $Phones) }

if ($list.Count -gt 0) {
    Write-Host "`nSaved phones: $(($list | ForEach-Object { $_.Name }) -join ', ')"
    if (Ask 'Also forget these phones, and the signing key of install-wda if there is one? You would have to pair them again over USB to use them later.') {
        foreach ($p in $list) {
            $done = $false
            if (Test-Path $VenvPython) {
                $ErrorActionPreference = 'Continue'
                & $VenvPython -m pymobiledevice3 lockdown unpair --mobdev2-host $p.Ip --udid $p.Udid | Out-Host
                $done = ($LASTEXITCODE -eq 0)
                $ErrorActionPreference = 'Stop'
            }
            if ($done) { Write-Host "  $($p.Name): unpaired" }
            else { Write-Host "  $($p.Name): not reachable, so the phone still lists this PC as trusted" -ForegroundColor Yellow }
            $record = Join-Path $PmdHome "$($p.Udid).plist"
            if (Test-Path -LiteralPath $record) { Remove-Item -LiteralPath $record -Force }
        }
        Remove-Item -LiteralPath $Conf -Recurse -Force
        Write-Host '  phone list and pairing files deleted'
    }
    else { Write-Host '  kept, so a later setup will find them again' }
}
elseif (Test-Path $Conf) { Remove-Item -LiteralPath $Conf -Recurse -Force }

$key = Join-Path $Conf 'dashboard-key.txt'
if (Test-Path -LiteralPath $key) { Remove-Item -LiteralPath $key -Force }

# Developer images that were downloaded for the phones.
$images = Join-Path $PmdHome 'Xcode.app'
if (Test-Path $images) { Remove-Item -LiteralPath $images -Recurse -Force }
if ((Test-Path $PmdHome) -and -not (Get-ChildItem -LiteralPath $PmdHome -Force)) { Remove-Item -LiteralPath $PmdHome -Force }

$note = Join-Path $Dir $SleepNote
if (Test-Path $note) {
    $minutes = (Get-Content $note -TotalCount 1).Trim()
    if ($minutes -match '^\d+$' -and (Ask "`nSetup turned off sleep. Set it back to $minutes minutes?")) {
        & powercfg /change standby-timeout-ac $minutes
    }
}

if ((Test-Path (Join-Path $Dir $PolicyNote)) -and (Ask "`nSetup allowed local PowerShell scripts for your user. Block them again? Say no if you use other scripts.")) {
    try { Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy Undefined -Force } catch { }
}

# uninstall.cmd is still running, so it deletes itself at the end.
Set-Location ([IO.Path]::GetTempPath())
Remove-Program $Dir -Keep 'uninstall.cmd'

Write-Host "`niphonectl was removed." -ForegroundColor Green
$left = @(Get-ChildItem -LiteralPath $Dir -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -ne 'uninstall.cmd' })
if ($left.Count -gt 0) { Write-Host "Left in ${Dir} because setup did not create it: $(($left | ForEach-Object { $_.Name }) -join ', ')" }
Write-Host 'Python and iTunes were kept. If nothing else needs them, remove them in Settings > Apps.'
exit 0
