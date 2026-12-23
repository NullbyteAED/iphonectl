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
Screenshots stay in memory: a new one replaces the old one.
Phones with iOS 17 or later each get a helper process. The helpers end when
the dashboard ends, even if it is killed.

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
