# Shared by setup.ps1, update.ps1 and uninstall.ps1.
$RepoUrl = if ($env:IPHONECTL_REPO) { $env:IPHONECTL_REPO } else { 'https://github.com/NullbyteAED/iphonectl' }
$RepoBranch = 'main'
$RepoFileNames = '.gitignore', '.gitattributes', '.github'
$OldScript = 'iphonectl.ps1'   # name used before; PowerShell would run it instead of iphonectl.cmd
$ProgramFileNames = 'iphonectl-main.ps1', 'iphonectl.cmd', 'setup.ps1', 'setup.cmd', 'update.ps1', 'uninstall.ps1', 'uninstall.cmd', 'lib.ps1', 'appstate.py', 'pairing.py', 'device.py', 'phone.py', 'helper.py', 'remove.py', 'adding.py', 'network.py', 'touch.py', 'live.py', 'restart.py', 'remove_wda.py', 'images.py', 'signing.py', 'dashboard.py', 'dashboard.html', 'completion.ps1', 'requirements.txt', 'README.txt'
$SleepNote = 'sleep-before-setup.txt'
$PolicyNote = 'script-policy-changed.txt'

function Get-FullDir([string]$Dir) { [IO.Path]::GetFullPath($Dir).TrimEnd('\', '/') }

# Read and write the user's PATH without expanding entries such as %USERPROFILE%.
function Get-UserPath {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
    try { return "$($key.GetValue('Path', '', 'DoNotExpandEnvironmentNames'))" } finally { $key.Close() }
}
function Set-UserPath([string]$Text) {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
    try { $key.SetValue('Path', $Text, 'ExpandString') } finally { $key.Close() }
    # Clearing a variable that does not exist makes Windows announce the change to new programs.
    [Environment]::SetEnvironmentVariable('IPHONECTL_REFRESH', $null, 'User')
}
function Test-UserPath([string]$Dir) {
    @((Get-UserPath) -split ';' | Where-Object { $_.TrimEnd('\') -eq $Dir }).Count -gt 0
}
function Add-UserPath([string]$Dir) {
    if (Test-UserPath $Dir) { return }
    Set-UserPath ((@((Get-UserPath) -split ';' | Where-Object { $_ }) + $Dir) -join ';')
}
function Remove-UserPath([string]$Dir) {
    if (-not (Test-UserPath $Dir)) { return }
    Set-UserPath (@((Get-UserPath) -split ';' | Where-Object { $_ -and $_.TrimEnd('\') -ne $Dir }) -join ';')
}

# Tab completion is one marked line in the PowerShell profile. Windows PowerShell and PowerShell 7 have one each.
$CompletionMark = '# iphonectl tab completion'
function Get-ProfileFile([string]$Edition) {
    Join-Path (Join-Path ([Environment]::GetFolderPath('MyDocuments')) $Edition) 'profile.ps1'
}
function Get-CompletionLine([string]$Dir) {
    $file = (Join-Path $Dir 'completion.ps1').Replace("'", "''")
    "if (Test-Path -LiteralPath '$file') { . '$file' } $CompletionMark"
}
# Keep the encoding of an existing profile, so that accents in it survive.
function Get-ProfileEncoding([string]$File) {
    if (-not (Test-Path -LiteralPath $File)) { return (New-Object Text.UTF8Encoding $true) }
    $bytes = [IO.File]::ReadAllBytes($File)
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) { return (New-Object Text.UTF8Encoding $true) }
    if ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) { return [Text.Encoding]::Unicode }
    try { [void](New-Object Text.UTF8Encoding $false, $true).GetString($bytes); return (New-Object Text.UTF8Encoding $false) }
    catch { return [Text.Encoding]::Default }
}
function Read-Profile([string]$File) {
    if (Test-Path -LiteralPath $File) { [IO.File]::ReadAllText($File, (Get-ProfileEncoding $File)) } else { '' }
}
function Write-Profile([string]$File, [string]$Text) { [IO.File]::WriteAllText($File, $Text, (Get-ProfileEncoding $File)) }

function Test-Completion([string]$Edition, [string]$Dir) {
    (Read-Profile (Get-ProfileFile $Edition)).Contains((Get-CompletionLine $Dir))
}
function Add-Completion([string]$Edition, [string]$Dir) {
    if (Test-Completion $Edition $Dir) { return }
    $file = Get-ProfileFile $Edition
    New-Item -ItemType Directory -Force -Path (Split-Path $file) | Out-Null
    $text = Read-Profile $file
    if ($text -and -not $text.EndsWith("`n")) { $text += "`r`n" }
    Write-Profile $file ($text + (Get-CompletionLine $Dir) + "`r`n")
}
function Remove-Completion([string]$Dir) {
    foreach ($edition in 'WindowsPowerShell', 'PowerShell') {
        if (-not (Test-Completion $edition $Dir)) { continue }
        $file = Get-ProfileFile $edition
        $line = Get-CompletionLine $Dir
        $text = (Read-Profile $file).Replace("$line`r`n", '').Replace($line, '')
        if ($text.Trim()) { Write-Profile $file $text } else { Remove-Item -LiteralPath $file -Force }
    }
}

# True if "iphonectl update" made this folder a clone and it holds no work of your own.
function Test-DisposableClone([string]$Dir) {
    $config = Join-Path $Dir '.git/config'
    if (-not (Test-Path -LiteralPath $config) -or -not (Select-String -LiteralPath $config -SimpleMatch '[iphonectl]' -Quiet)) { return $false }
    $ErrorActionPreference = 'Continue'
    try { $own = & git -C $Dir rev-list --count HEAD --not --remotes 2>$null; $branch = & git -C $Dir symbolic-ref --short HEAD 2>$null } catch { return $false }
    return ($branch -eq 'before-update' -or "$own" -eq '0')
}

# Delete only what setup put in the folder. Anything else (such as screenshots) stays.
function Remove-Program([string]$Dir, [string[]]$Keep = @()) {
    if (Test-DisposableClone $Dir) { Remove-Item -LiteralPath (Join-Path $Dir '.git') -Recurse -Force }
    $venv = Join-Path $Dir 'venv'
    if (Test-Path (Join-Path $venv 'pyvenv.cfg')) { Remove-Item -LiteralPath $venv -Recurse -Force }
    foreach ($f in ($ProgramFileNames + $RepoFileNames + $OldScript + $SleepNote + $PolicyNote)) {
        $path = Join-Path $Dir $f
        if ($Keep -notcontains $f -and (Test-Path -LiteralPath $path)) { Remove-Item -LiteralPath $path -Recurse -Force }
    }
    Remove-UserPath $Dir
    Remove-Completion $Dir
    if ((Test-Path -LiteralPath $Dir) -and -not (Get-ChildItem -LiteralPath $Dir -Force)) {
        try { Remove-Item -LiteralPath $Dir -Force } catch { }   # in use by an open window
    }
}
