<#
iphonectl - open/close apps on iPhones over the network (iOS 12 to 16, and 17.4 or later).
Windows version. Works in Windows PowerShell 5.1 and PowerShell 7.

Run setup.cmd first: it installs everything this script needs.

  iphonectl add   <name> <ip>        one time, phone on USB and unlocked
  iphonectl check <name>             can we reach it over the network?
  iphonectl apps  <name>             list user-installed bundle IDs
  iphonectl open  <name> <bundle>    open an app (brings it forward if running)
  iphonectl close <name> <bundle>    kill an app
  iphonectl status <name>            list the apps that are running
  iphonectl status <name> <bundle>   is this app running? (exit code 0 = yes, 2 = no)
  iphonectl front <name>             which app is on screen now?
  iphonectl watch <name>             print app changes as they happen (Ctrl+C stops)
  iphonectl battery [name]           charge level and charging state (no name = all phones)
  iphonectl network <name>           Wi-Fi or Ethernet, and the Wi-Fi name if iOS reveals it
  iphonectl dashboard [port]         watch and control the phones in a browser (port 8377 if you give none)
  iphonectl shot  <name> [file.png]  save a screenshot of the phone
  iphonectl tap   <name> <x> <y>     tap: 50 50 is the middle, 0 0 the top left, 100 100 the bottom right
  iphonectl swipe <name> <x> <y> <x2> <y2>   swipe between two points, in the same percentages
  iphonectl type  <name> "<text>"    type into the text field that is selected on the phone
  iphonectl home  <name>             go to the home screen
  iphonectl recent <name>            show the open apps
  iphonectl udids [file.txt]         save the phones as a list that Apple's device registration accepts
  iphonectl signing [request|file]   set up signing for install-wda, one time (see README.txt)
  iphonectl install-wda <name>       iOS 15 and 16: install WebDriverAgent, which tap, swipe and type need
  iphonectl mount <name>             remount the developer image (after a reboot)
  iphonectl restart <name>           restart a phone (asks you to type its name)
  iphonectl setip <name> <ip>        change a phone's saved IP
  iphonectl remove <name>            unpair and forget a phone (asks you to type its name)
  iphonectl update [check]           install the latest version from GitHub (check = only look)
  iphonectl list                     show saved phones

Options:
  -Listen <ip>    dashboard: let other devices open it too, at this address of the PC. "all" means every address
  -KeepReady      dashboard: iOS 15 and 16: keep WebDriverAgent running, so control does not depend on starting it
  -NoBrowser      dashboard: only print the link, do not open the browser
  -ShowDetails    dashboard, status, front, watch, network: extra output to diagnose problems
                  (iOS 17 and later: also check, open, close, shot, mount)
  -Yes            update: install without asking

It never erases, restores, updates, or changes the passcode of a phone.
#>
param(
    [Parameter(Position = 0)][string]$Command,
    [Parameter(Position = 1)][string]$Name,
    [Parameter(Position = 2)][string]$Value,
    [Parameter(Position = 3, ValueFromRemainingArguments = $true)][string[]]$More,   # tap and swipe
    [switch]$Yes,          # update: do not ask
    [string]$Listen,       # dashboard: address of this PC to listen on, or all. Without it, only this PC can connect
    [switch]$KeepReady,    # dashboard: keep WebDriverAgent running all the time
    [switch]$NoBrowser,    # dashboard: only print the link
    [switch]$ShowDetails   # extra output for dashboard, status, front, watch and network, to diagnose problems
)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false

# Uses the private Python environment that setup.cmd creates next to this script.
$VenvPython = Join-Path $PSScriptRoot 'venv\Scripts\python.exe'
if ($env:IPHONECTL_PMD) { $Exe = $env:IPHONECTL_PMD; $Pre = @() }
elseif (Test-Path $VenvPython) { $Exe = $VenvPython; $Pre = @('-m', 'pymobiledevice3') }
else { [Console]::Error.WriteLine('error: not set up yet, run setup.cmd first'); exit 1 }

$Records = Join-Path $HOME '.pymobiledevice3'
$Conf    = Join-Path $HOME '.iphonectl'
$Phones  = Join-Path $Conf 'phones.csv'
New-Item -ItemType Directory -Force -Path $Records, $Conf | Out-Null

function Fail([string]$Message) {
    [Console]::Error.WriteLine("error: $Message")
    exit 1
}

function Show-Usage {
    Get-Content $PSCommandPath | Where-Object { $_ -match '^  iphonectl ' } | ForEach-Object { $_.Trim() }
    ''
    'Options:'
    Get-Content $PSCommandPath | Where-Object { $_ -cmatch '^  (-[A-Z]| {12,}\()' }
    exit 1
}

# Run pymobiledevice3 and return its output; stop if it fails.
function Pmd([string[]]$Arguments, [string]$OnError = 'pymobiledevice3 failed (see the message above)') {
    $all = $Pre + $Arguments
    $output = & $Exe @all
    if ($LASTEXITCODE -ne 0) { Fail $OnError }
    $output
}

function Get-Phones { if (Test-Path $Phones) { @(Import-Csv $Phones) } else { @() } }

function Get-Phone([string]$PhoneName) {
    $found = @(Get-Phones | Where-Object { $_.Name -eq $PhoneName })
    if ($found.Count -ne 1) { Fail "unknown phone '$PhoneName' (see: iphonectl list)" }
    $found[0]
}

function Save-Phone([string]$PhoneName, [string]$Udid, [string]$Ip, [string]$Ios) {
    $rows = @(Get-Phones | Where-Object { $_.Name -ne $PhoneName })
    $rows += [pscustomobject]@{ Name = $PhoneName; Udid = $Udid; Ip = $Ip; Ios = $Ios }
    $rows | Export-Csv -NoTypeInformation -Encoding UTF8 $Phones
}

function Mount-Image([string]$Ios, [string[]]$Target) {
    # Apple never shipped a 12.5 image; 12.5.x uses the 12.4 one.
    $version = @()
    if ($Ios -like '12.5*') { $version = @('--version', '12.4') }
    Pmd (@('mounter', 'auto-mount') + $version + $Target)
}

function Get-NetTarget($Phone) { @('--mobdev2-host', $Phone.Ip, '--udid', $Phone.Udid) }

function Test-Port([string]$Ip, [int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try { $client.ConnectAsync($Ip, $Port).Wait(3000) -and $client.Connected }
    catch { $false }
    finally { $client.Dispose() }
}

# Run one of the Python files and end with its exit code.
function Invoke-Helper([string[]]$Arguments, [string]$Script = 'appstate.py') {
    $python = if ($env:IPHONECTL_PYTHON) { $env:IPHONECTL_PYTHON } else { $VenvPython }
    $all = @('-B', (Join-Path $PSScriptRoot $Script)) + $Arguments
    & $python @all
    exit $LASTEXITCODE
}

function Invoke-AppState([string]$What, $Phone, [string]$Bundle) {
    $all = @($What, $Phone.Ip, $Phone.Udid)
    if ($Bundle) { $all += $Bundle }
    if ($ShowDetails) { $all += '--debug' }
    Invoke-Helper $all
}

# iOS 17 and later: developer services are behind a tunnel, which appstate.py sets up.
function Test-NeedsTunnel($Phone) { [int]("$($Phone.Ios)".Split('.')[0]) -ge 17 }

function Need([bool]$Ok) { if (-not $Ok) { Show-Usage } }

switch ($Command) {
    'add' {
        Need ($Name -and $Value)
        if ($Name -notmatch '^[A-Za-z0-9_.-]+$') { Fail 'use only letters, digits, . _ - in the name' }
        $json = (Pmd @('usbmux', 'list', '--usb', '--simple') 'cannot list USB phones (is iTunes installed and "Apple Mobile Device Service" running?)') -join "`n"
        $udids = @([regex]::Matches($json, '"([^"]+)"') | ForEach-Object { $_.Groups[1].Value } | Select-Object -Unique)
        if ($udids.Count -ne 1) { Fail "need exactly one iPhone on USB, found $($udids.Count)" }
        $udid = $udids[0]
        $python = if ($env:IPHONECTL_PYTHON) { $env:IPHONECTL_PYTHON } else { $VenvPython }
        $answer = "$(& $python -B (Join-Path $PSScriptRoot 'pairing.py') $udid)".Trim()
        if ($LASTEXITCODE -ne 0) { exit 1 }
        if ($answer -notmatch '^([0-9.]+) (ready|developer-mode-off)$') { Fail 'could not read the iOS version' }
        $ios = $Matches[1]; $ready = $Matches[2] -eq 'ready'
        Write-Host "Paired: $udid, iOS $ios"
        Save-Phone $Name $udid $Value $ios
        if (-not $ready) {
            Write-Host "`
The phone is saved, but Developer Mode is off. On the phone:"
            Write-Host '  1. Open Settings > Privacy & Security > Developer Mode, and turn it on. The phone restarts.'
            Write-Host '  2. Unlock it, and confirm Developer Mode when it asks.'
            Write-Host "Then run: iphonectl mount $Name"
            exit 0
        }
        Write-Host 'Mounting the developer image (the first time, it is downloaded)...'
        & $python -B (Join-Path $PSScriptRoot 'pairing.py') $udid mount
        if ($LASTEXITCODE -ne 0) { Fail "the phone is paired and saved, but the image was not mounted. Unlock the phone and run: iphonectl mount $Name" }
        Write-Host "Done. Unplug USB, then run: iphonectl check $Name"
    }
    'check' {
        Need ([bool]$Name)
        $p = Get-Phone $Name; $net = Get-NetTarget $p
        if (-not (Test-Port $p.Ip 62078)) { Fail "$($p.Ip):62078 is not reachable (wrong IP, asleep, or blocked by the network)" }
        Write-Host 'port 62078: ok'
        if (Test-NeedsTunnel $p) { Invoke-AppState 'check' $p }
        Pmd (@('lockdown', 'info') + $net) 'port is open but the pairing was not accepted' | Out-Null
        Write-Host 'pairing:    ok'
        Pmd (@('developer', 'dvt', 'process-id-for-bundle-id', 'com.apple.Preferences') + $net) "developer services not available (try: iphonectl mount $Name)" | Out-Null
        Write-Host 'app control: ok'
    }
    'apps' {
        Need ([bool]$Name)
        $p = Get-Phone $Name
        # Read line by line: app metadata can hold keys that ConvertFrom-Json rejects.
        $found = New-Object System.Collections.ArrayList
        foreach ($line in (Pmd (@('apps', 'list', '--type', 'User') + (Get-NetTarget $p)))) {
            if ($line -match '^    "([^"]+)": \{') { [void]$found.Add([pscustomobject]@{ Bundle = $Matches[1]; Title = '' }) }
            elseif ($found.Count -and $line -match '^        "CFBundleDisplayName": "(.*)",?$') { $found[$found.Count - 1].Title = $Matches[1] }
        }
        # Remembered so that tab completion can offer these bundle IDs.
        Set-Content -LiteralPath (Join-Path $Conf "apps-$($p.Udid).txt") -Value @($found | ForEach-Object { $_.Bundle }) -Encoding UTF8
        $found | ForEach-Object { "$($_.Bundle)`t$($_.Title)" }
    }
    'open' {
        Need ($Name -and $Value)
        $p = Get-Phone $Name
        if (Test-NeedsTunnel $p) { Invoke-AppState 'open' $p $Value }
        Pmd (@('developer', 'dvt', 'launch', '--no-kill-existing', $Value) + (Get-NetTarget $p))
    }
    'close' {
        Need ($Name -and $Value)
        $p = Get-Phone $Name
        if (Test-NeedsTunnel $p) { Invoke-AppState 'close' $p $Value }
        $net = Get-NetTarget $p
        $id = "$(Pmd (@('developer', 'dvt', 'process-id-for-bundle-id', $Value) + $net))".Trim()
        if ($id -notmatch '^\d+$') { Fail "could not read the PID (got: '$id')" }
        if ($id -eq '0') { "$Value is not running" }
        else {
            Pmd (@('developer', 'dvt', 'kill', $id) + $net)
            "closed $Value (pid $id)"
        }
    }
    'status' { Need ([bool]$Name); Invoke-AppState 'status' (Get-Phone $Name) $Value }
    'front'  { Need ([bool]$Name); Invoke-AppState 'front' (Get-Phone $Name) }
    'network' { Need ([bool]$Name); Invoke-AppState 'network' (Get-Phone $Name) }
    'watch'  { Need ([bool]$Name); Invoke-AppState 'watch' (Get-Phone $Name) }
    'battery' {
        $selected = if ($Name) { @(Get-Phone $Name) } else { @(Get-Phones) }
        if ($selected.Count -eq 0) { Fail 'no phones saved yet (see: iphonectl add)' }
        Invoke-Helper (@('battery') + @($selected | ForEach-Object { $_.Name; $_.Ip; $_.Udid }))
    }
    'dashboard' {
        $options = @()
        if ($Name) {
            if ($Name -notmatch '^\d{2,5}$') { Fail 'the port must be a number, such as 8377' }
            $options += @('--port', $Name)
        }
        if ($Listen) { $options += '--listen', $Listen }
        if ($NoBrowser) { $options += '--no-browser' }
        if ($ShowDetails) { $options += '--debug' }
        if ($KeepReady) { $options += '--keep-ready' }
        $env:IPHONECTL_PARENT = $PID   # the dashboard ends when this PowerShell does
        Invoke-Helper $options 'dashboard.py'
    }
    'shot' {
        Need ([bool]$Name)
        $p = Get-Phone $Name; $net = Get-NetTarget $p
        $file = if ($Value) { $Value } else { "$Name-$(Get-Date -Format 'yyyyMMdd-HHmmss').png" }
        $file = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($file)
        if (Test-Path $file) { Fail "$file already exists" }
        if (Test-NeedsTunnel $p) { Invoke-AppState 'shot' $p $file }
        $first = $Pre + @('developer', 'dvt', 'screenshot', $file) + $net
        & $Exe @first
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $file)) {
            Write-Host 'Trying the older screenshot service...'
            Pmd (@('developer', 'screenshot', $file) + $net) 'could not take a screenshot'
        }
        "saved $file"
    }
    { $_ -in 'tap', 'swipe' } {
        $points = @(@($Value) + @($More) | Where-Object { $_ })
        Need ($Name -and $points.Count -eq $(if ($Command -eq 'tap') { 2 } else { 4 }))
        $p = Get-Phone $Name
        Invoke-Helper (@($Command.ToLower(), $p.Ip, $p.Udid) + $points) 'touch.py'
    }
    { $_ -in 'home', 'recent' } {
        Need ([bool]$Name)
        $p = Get-Phone $Name
        Invoke-Helper @($Command.ToLower(), $p.Ip, $p.Udid) 'touch.py'
    }
    'type' {
        Need ($Name -and $Value)
        if ($More) { Fail 'put the text in quotes, so that it is one piece' }
        $p = Get-Phone $Name
        # The text travels in a variable, because Windows PowerShell damages quotes inside arguments.
        $env:IPHONECTL_TEXT = $Value
        Invoke-Helper @('type', $p.Ip, $p.Udid) 'touch.py'
    }
    'udids' {
        $all = @(Get-Phones)
        if ($all.Count -eq 0) { Fail 'no phones saved yet (see: iphonectl add)' }
        $file = if ($Name) { $Name } else { 'iphone-udids.txt' }
        $file = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($file)
        if (Test-Path -LiteralPath $file) { Fail "$file already exists" }
        $lines = @("Device ID`tDevice Name`tDevice Platform") + @($all | ForEach-Object { "$($_.Udid)`t$($_.Name)`tios" })
        [IO.File]::WriteAllText($file, (($lines -join "`r`n") + "`r`n"), (New-Object Text.UTF8Encoding $false))
        $all | ForEach-Object { "$($_.Name)`t$($_.Udid)" }
        "saved $file"
    }
    'signing' {
        if (-not $Name -or $Name -eq 'request') { Invoke-Helper @($Name | Where-Object { $_ }) 'signing.py' }
        $file = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Name)
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { Fail "there is no file $file" }
        Invoke-Helper @($file) 'signing.py'
    }
    'install-wda' {
        Need ([bool]$Name)
        $p = Get-Phone $Name
        Invoke-Helper @('install', $p.Ip, $p.Udid, $p.Name) 'touch.py'
    }
    'mount' {
        Need ([bool]$Name)
        $p = Get-Phone $Name
        if (Test-NeedsTunnel $p) { Invoke-AppState 'mount' $p }
        Mount-Image $p.Ios (Get-NetTarget $p)
    }
    'setip' {
        Need ($Name -and $Value)
        $p = Get-Phone $Name
        Save-Phone $p.Name $p.Udid $Value $p.Ios
    }
    'restart' {
        Need ([bool]$Name)
        $p = Get-Phone $Name
        Write-Host "This restarts $($p.Name) ($($p.Ip), iOS $($p.Ios)). Nothing on it is erased."
        Write-Host 'If it has a passcode, it stays off Wi-Fi until somebody unlocks it in person.'
        if ("$(Read-Host 'Type the name of the phone to confirm')".Trim() -cne $p.Name) { Fail 'the name does not match, so nothing was restarted' }
        Invoke-Helper @($p.Ip, $p.Udid) 'restart.py'
    }
    'remove' {
        Need ([bool]$Name)
        $p = Get-Phone $Name
        Write-Host "This removes $($p.Name) ($($p.Ip), iOS $($p.Ios)) from iphonectl and ends its pairing with this PC."
        Write-Host 'Nothing on the phone is erased. To use it again, you need to plug it in by USB and tap Trust.'
        if ("$(Read-Host 'Type the name of the phone to confirm')".Trim() -cne $p.Name) { Fail 'the name does not match, so nothing was removed' }
        Invoke-Helper @($p.Name) 'remove.py'
    }
    'update' {
        Need ($Name -in '', 'check')
        & (Join-Path $PSScriptRoot 'update.ps1') -CheckOnly:($Name -eq 'check') -Yes:$Yes
        exit $LASTEXITCODE
    }
    'list' { Get-Phones | ForEach-Object { "$($_.Name)`t$($_.Ip)`tiOS $($_.Ios)`t$($_.Udid)" } }
    default { Show-Usage }
}
