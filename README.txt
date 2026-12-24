iphonectl for Windows
Opens and closes apps on iPhones over the network (iOS 12 to 16, 17.4 or later).

SETUP
1. Extract the whole zip to the folder where you want to keep it,
   for example D:\tools\iphonectl. Do not run it from inside the zip window.
2. Double-click setup.cmd as your normal user, and answer the questions.
   It installs into that same folder. If you move the folder later,
   run setup.cmd again.
   "setup.cmd -CheckOnly" reports problems without changing anything.
3. Open a NEW terminal.

EACH PHONE, ONCE
1. Keep the passcode ON. Removing it can delete the app's keys.
   Set Auto-Lock to Never. Under Touch ID & Passcode, turn on USB Accessories.
   On iOS 16 and later, "add" also tells you how to turn on Developer Mode.
2. Give the phone a fixed IP on your network.
3. Plug it into the PC by USB, unlocked, and run:
     iphonectl add phone1 <phone-ip>
   Tap Trust and enter the passcode on the phone.
4. Unplug USB, put it back on the network, and run:
     iphonectl check phone1

DAILY USE
  iphonectl list
  iphonectl apps  phone1
  iphonectl open  phone1 com.example.app
  iphonectl close phone1 com.example.app
  iphonectl status phone1                   apps that are running
  iphonectl status phone1 com.example.app   is this one running?
  iphonectl front phone1        which app is on screen
  iphonectl watch phone1        print app changes live
  iphonectl network phone1      Wi-Fi or Ethernet, and the network name if known
  iphonectl battery             charge of every phone (or: battery phone1)
  iphonectl shot  phone1        screenshot, saved in the current folder
  iphonectl setip phone1 <new-ip>
  iphonectl remove phone1       unpair and forget a phone (type its name to confirm)
  iphonectl mount phone1        after a phone reboots (unlock it first)

DASHBOARD
  iphonectl dashboard
Opens a page that shows every phone: screen, battery, app on screen. It can
also open and close apps, after asking you to confirm. Each phone is checked
once a minute while the command is running. Ctrl+C stops it.
It can also add phones (plugged into this PC by USB) and remove them.
Only this PC can open the page, and only with the link the command prints.
The window prints a line with the time whenever a phone starts to fail or works
again. Add -ShowDetails to see what happens underneath.

On iOS 16 and earlier the app on screen is read every 5 minutes, or when you
click Check now: Apple's service for it can get stuck if it is used more, and
then only a restart of the phone helps. If the developer image is missing, the
dashboard mounts it by itself, as soon as the phone is unlocked.

To leave the phones alone for a long time:
- Have another way into this PC, such as Remote Desktop over a VPN, and try it.
- Do not let Windows sleep, or restart for updates, while you are away.
- "iphonectl dashboard -KeepReady" keeps WebDriverAgent running on iOS 15 and
  16. Then taps do not depend on starting it later. Opening and closing apps
  never need it, but use it if Apple's own service does not answer.
- A phone with a passcode that restarts stays off Wi-Fi until it is unlocked in
  person. Do not remove the passcode: apps can lose keys that depend on it.

To open it from other devices, listen on a network address of this PC:
  iphonectl dashboard -Listen 192.168.1.10
  iphonectl dashboard 9000 -Listen all      every network, on port 9000
The link is still needed, but the connection is not encrypted: anyone who can
watch that network can read the key. Use a trusted network or a VPN, and never
forward the port to the internet. To get a new key, stop the dashboard and
delete %USERPROFILE%\.iphonectl\dashboard-key.txt.
Screenshots stay in memory: a new one replaces the old one.
While it runs, avoid other iphonectl commands for the same phone. When one of
them ends, iOS also cuts off the dashboard, which then needs some seconds to
recover. "list" and "battery" are fine.
Phones with iOS 17 or later each get a helper process. The helpers end when
the dashboard ends, even if it is killed.

TAP, SWIPE AND TYPE
  iphonectl tap   phone1 50 80           tap in the middle, 80% of the way down
  iphonectl swipe phone1 50 80 50 20     swipe up
  iphonectl home  phone1                 go to the home screen
  iphonectl recent phone1                show the open apps
  iphonectl type  phone1 "some text"     into the field that is selected
Positions are percentages of the screen from the top left, in portrait.
In the dashboard, click a screenshot and choose Control phone. The picture then
keeps updating, and clicking, holding or dragging on it does the same on the
phone, at the same speed, as soon as you let go. Start at the very edge for
system gestures: up from the bottom for home, and hold before letting go for
the open apps. There are buttons for those two. The one-minute checks of that
phone pause until you stop.

iOS 27 and later: nothing to install.
iOS 15 and 16: needs WebDriverAgent, a free test app, signed with your own
paid Apple developer account (see below). iOS 12 to 14 and 17 to 26: not
possible with this version.

WebDriverAgent starts at the first tap, which takes a while. Starting it sends
the open app to the background for a moment, and then brings it back. The
dashboard keeps it running for 15 minutes after the last tap, and the commands
use that one too. Without the dashboard, every command starts it again.
While it runs, it listens on port 8100 of the phone, and only answers whoever
has its key. The connection is not encrypted, so keep the phones on a network
that you trust.

Only taps, swipes and typing need it. Opening and closing apps, screenshots,
battery and restarts do not, so leave it out if that is all you need: on a phone
with a passcode, iOS asks for that passcode about once a day when WebDriverAgent
starts, and somebody has to type it on the phone. To remove it again:
  iphonectl remove-wda          from all phones (asks first)
  iphonectl remove-wda phone1   from one phone

WEBDRIVERAGENT, ONCE FOR ALL PHONES
1. iphonectl udids
   Saves iphone-udids.txt. At https://developer.apple.com/account/resources
   choose Devices > + > Register Multiple Devices, and upload it.
2. iphonectl signing request
   Under Certificates > + > Apple Development, upload the file it names.
   Download the certificate, and run: iphonectl signing <file.cer>
3. Under Identifiers > + > App IDs > App, register this explicit bundle ID:
     br.dev.nullbyte.wda.xctrunner
4. Under Profiles > + > iOS App Development, choose that App ID, your
   certificate and all the phones. Download the profile, and run:
     iphonectl signing <file.mobileprovision>
5. On GitHub, open Actions > Build WebDriverAgent, the latest run, and
   download WebDriverAgent-unsigned at the bottom. Then run:
     iphonectl signing WebDriverAgent-unsigned.zip
6. For each phone: iphonectl install-wda phone1
   On the phone: Settings > Developer > turn on Enable UI Automation.
New phones: register them, edit the profile, download it, and repeat 4 and 6.
Once a year the certificate and the profile end, and need renewing.
The private key is in %USERPROFILE%\.iphonectl\signing. Keep it private.
WebDriverAgent is a separate app. Installing it changes no other app or key.

UPDATES
  iphonectl update              show what is new, ask, and install it
  iphonectl update check        only show what is new
Needs git, and a GitHub sign-in that can read the repository. Stop the
dashboard first. Phones and pairings are kept.

TAB COMPLETION
In PowerShell, press Tab after iphonectl for commands and phone names.
Bundle IDs also complete once you have run "iphonectl apps phone1".
It does not work in the old Command Prompt (cmd).

PROTECT THE KEYS
- Never click Restore or Update in iTunes. Keep iTunes closed.
- Do not remove the passcode or change fingerprints.
- Do not delete the app or re-sign it with another team.
- Do not run other pymobiledevice3 commands on these phones: some erase them.

PAIRING RECORDS
Stored in %USERPROFILE%\.pymobiledevice3 for the Windows user who ran "add".
Anyone who has them can control the phones, so keep them private.

UNINSTALL
Double-click uninstall.cmd. It asks before each step, and can also unpair
the phones. It never erases a phone. Your own files in the folder are kept.
Python and iTunes also stay; remove them in Settings > Apps if unused.
