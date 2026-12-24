# Tab completion for iphonectl. Loaded by your PowerShell profile (setup.cmd adds the line).
Register-ArgumentCompleter -Native -CommandName 'iphonectl', 'iphonectl.cmd' -ScriptBlock {
    param($wordToComplete, $commandAst, $cursorPosition)

    $commands = [ordered]@{
        add     = 'Pair a phone (once, over USB): add <name> <ip>'
        apps    = 'List installed apps'
        battery = 'Charge level and charging state'
        check   = 'Test the connection'
        close   = 'Close an app'
        dashboard = 'Watch and control the phones in a browser'
        front   = 'Which app is on screen'
        home    = 'Go to the home screen'
        'install-wda' = 'Install WebDriverAgent (iOS 15 and 16), for tap, swipe and type'
        list    = 'Show saved phones'
        mount   = 'Remount the developer image after a reboot'
        network = 'Wi-Fi or Ethernet, and the Wi-Fi name'
        open    = 'Open an app'
        recent  = 'Show the open apps'
        remove  = 'Unpair and forget a phone (asks for its name)'
        'remove-wda' = 'Remove WebDriverAgent from one phone, or from all'
        restart = 'Restart a phone (asks you to type its name)'
        setip   = 'Change the saved IP of a phone'
        shot    = 'Save a screenshot'
        signing = 'Set up signing for install-wda'
        status  = 'Running apps, or the state of one app'
        swipe   = 'Swipe: swipe <name> <x> <y> <x2> <y2>, in percent'
        tap     = 'Tap: tap <name> <x> <y>, in percent'
        type    = 'Type text: type <name> "text"'
        udids   = 'Save the UDIDs as a list for Apple'
        update  = 'Install the latest version from GitHub'
        watch   = 'Print app changes live'
    }
    $conf = Join-Path $HOME '.iphonectl'
    $csv = Join-Path $conf 'phones.csv'
    $phones = if (Test-Path -LiteralPath $csv) { @(Import-Csv -LiteralPath $csv) } else { @() }

    # Words that end before the cursor. The one being typed is $wordToComplete.
    $done = @($commandAst.CommandElements | Where-Object { $_.Extent.EndOffset -lt $cursorPosition } | ForEach-Object { "$_" })
    $command = if ($done.Count -ge 2) { $done[1] } else { '' }
    $choices = [ordered]@{}

    if ($wordToComplete -like '-*') {
        if ($command -in 'dashboard', 'status', 'front', 'watch', 'network') { $choices['-ShowDetails'] = 'Extra output to diagnose problems' }
        if ($command -eq 'update') { $choices['-Yes'] = 'Install without asking' }
        if ($command -eq 'dashboard') { $choices['-NoBrowser'] = 'Only print the link'; $choices['-KeepReady'] = 'Keep WebDriverAgent running (iOS 15 and 16)'; $choices['-Listen'] = 'Address of this PC to listen on, or all' }
    }
    elseif ($done.Count -eq 1) { $choices = $commands }
    elseif ($done.Count -eq 2 -and $command -eq 'update') { $choices['check'] = 'Only show what is new' }
    elseif ($done.Count -eq 2 -and $command -notin 'add', 'list', 'dashboard', 'update', 'udids', 'signing') {
        foreach ($p in $phones) { $choices[$p.Name] = "$($p.Ip), iOS $($p.Ios)" }
    }
    elseif ($done.Count -eq 2 -and $command -eq 'signing') { $choices['request'] = 'Make the request to upload to Apple' }
    elseif ($done.Count -eq 3) {
        $phone = $phones | Where-Object { $_.Name -eq $done[2] } | Select-Object -First 1
        if ($phone -and $command -eq 'setip') { $choices[$phone.Ip] = 'Current IP' }
        elseif ($phone -and $command -in 'open', 'close', 'status') {
            $cache = Join-Path $conf "apps-$($phone.Udid).txt"
            if (Test-Path -LiteralPath $cache) {
                foreach ($bundle in (Get-Content -LiteralPath $cache -Encoding UTF8)) { if ($bundle) { $choices[$bundle] = $bundle } }
            }
        }
    }
    foreach ($choice in $choices.Keys) {
        if ($choice.StartsWith($wordToComplete, [StringComparison]::OrdinalIgnoreCase)) {
            [System.Management.Automation.CompletionResult]::new($choice, $choice, 'ParameterValue', $choices[$choice])
        }
    }
}
