# OpenDive

Talk to your computer and it does the clicking. OpenDive is a small bar that floats on top of your screen on **Mac, Windows and Ubuntu**. You say or type what you want. It looks at the screen and either **shows you** where to click or **does it for you**, with its own use of the mouse and keyboard.

You connect your own brain:
- **Claude**, with your own Anthropic account. This is the most capable option.
- **A local vision model** on your own computer, through LM Studio, Ollama or another server with the same kind of chat API (`/v1/chat/completions`). Private and free to run, but less reliable on long tasks.

Speech recognition (Whisper) and spoken replies always run on your computer.

## What it can do

| | |
|---|---|
| **[Do tasks for you](#using-it)** | "Open my mail and find the invoice from Ann." It clicks, types, scrolls, drags and uses shortcuts in any app |
| **[Show you how](#using-it)** | "Where do I change the font?" A pulsing pointer marks the spot and it explains |
| **[Listen all the time](#always-listening)** | It works out what is meant for it and what is background talk. Or use the hotkey, or type |
| **[Act while you talk](#acting-live)** | It starts on the first clear words and follows along when you go on or change your mind |
| **[Think ahead](#thinking-ahead)** | It predicts how your sentence ends and has the first step ready |
| **[Instant commands](#commands-that-need-no-model)** | "Scroll down", "click Save", "show numbers" and many more work at once, without a model |
| **[Use your favorite apps](#favorite-apps)** | One pick for each of 25 kinds of task, from email to 3D printing |
| **[Draw and sketch](#drawing-and-sketching)** | "Sketch a house with a tree" in your own drawing app |
| **[Learn from you](#it-learns-from-you)** | Your corrections, 👍 and 👎 make it better, and stay on your computer |
| **[Work from an iPad or phone](#ipad-and-phone-remote)** | See and control your computer from the browser on your Wi-Fi |
| **[Keep the computer awake](#zen-mode)** | Zen mode stops it from sleeping or locking |
| **[Protect you](#privacy-and-safety)** | Asks before sending, buying or deleting, hides password managers from the model, and can limit what you spend |
| **[Check itself](#something-doesnt-work)** | "Check my computer" finds what's wrong and says how to fix it |

## Install

Download OpenDive for Windows or Ubuntu from the [releases page](https://github.com/P1NK13333/opendive-app/releases/latest).

**macOS:** there is no Mac download on the releases page yet. Until there is, you can [build the app yourself](#building-the-installers) on your Mac. Then open `OpenDive-<version>-macOS-arm64.dmg` (Apple Silicon) or `-x86_64.dmg` (Intel) and drag OpenDive onto Applications. The first time, double-click OpenDive and close the warning that it can't be opened, because this copy isn't notarized by Apple. Then go to System Settings → Privacy & Security, scroll down, click **Open Anyway** next to OpenDive, and confirm. You only need to do this once. (Since macOS 15, right-click → Open no longer skips this warning.) OpenDive lives in the menu bar, with no Dock icon and no terminal. When macOS asks, allow **Screen Recording**, **Accessibility**, **Input Monitoring** and **Microphone** in System Settings → Privacy & Security, then quit OpenDive from its menu-bar icon and open it again.

**Windows 10/11:** run `OpenDive-<version>-Windows-Setup.exe`. If SmartScreen says "Windows protected your PC", click **More info → Run anyway**, because the installer isn't code-signed. The installer needs no admin rights. It adds OpenDive to the Start menu, can optionally create a desktop icon and start OpenDive at sign-in, and puts an uninstaller under Settings → Apps.

**Windows, without installing (portable):** unzip `OpenDive-<version>-Windows-Portable.zip` to any folder you can write to, such as a USB stick, and double-click `OpenDive.exe` in it. Don't start it from inside the zip. SmartScreen can show the same warning, and may do so again on each new PC.
- **Everything travels with the folder.** Settings, what it learned and the log are in its `Data` folder. **That includes your Claude key, as plain text: anyone who gets the folder or the stick can use it.** If you lose it, delete the key in the Claude Console.
- A local model has to run on the PC you're using. Claude only needs internet.
- It doesn't start at sign-in. Larger speech models you choose in Settings are downloaded to the PC, not to the folder; the built-in one is in the folder.
- Quit the installed OpenDive first if the PC has one, or both will listen.
- To update, unzip the new version somewhere else and move your `Data` folder into it. To remove it, quit OpenDive and delete the folder.

**Ubuntu 22.04 and newer (including 26.04):** run `sudo apt install ./opendive_<version>_amd64.deb` in the folder you downloaded it to. OpenDive then appears in the app grid, and `sudo apt remove opendive` uninstalls it.
On Wayland (the default, and the only choice on Ubuntu 25.10 and 26.04), Ubuntu asks once whether OpenDive may share your screen and use your mouse and keyboard ("Remote desktop"). Allow it, and keep any "remember" option on, so it doesn't ask again. On Ubuntu 25.04 and newer it also asks to register the hotkey (Ctrl+Alt+Space to summon, Ctrl+Alt+Esc to stop, changeable in Settings › Keyboard). On older versions, use the wake word, the tray icon or the Stop button instead. In an Xorg session it works like on Windows, with no prompts.

On first launch, a welcome screen asks which brain to use, and optionally for a Claude key and your favorite apps. Settings, memory and logs live in `~/Library/Application Support/OpenDive` on Mac and `%APPDATA%\OpenDive` on Windows and `~/.config/OpenDive` on Linux. The portable version uses its own `Data` folder.

## Connect your brain
Everyone uses their own Claude account or local model; OpenDive comes with neither. Choose it in the welcome screen or in **⚙ Settings → Brain**. `auto` uses Claude when credentials are set, and the local model otherwise.

**Claude:** sign in with `ant auth login` (Anthropic's CLI opens a browser and stores credentials the app picks up automatically), or set `ANTHROPIC_API_KEY`, or paste a key into Settings. If you run `ant auth login` from inside Claude Code and Claude Code warns its own `/login` is expiring, run `/login` there first.
- Default: `claude-opus-5-5` at effort **low**, which is snappy. Raise the effort for harder multi-step jobs.
- **Fast mode** gives about 2.5× faster output at 2× the price.
- The bar shows a running cost estimate. Each step sends a screenshot (about 1,300 tokens at the default 1280 px), and prompt caching keeps repeated history cheap.

**Local (recommended on an M3 Max / M3 Ultra):**
1. Install [LM Studio](https://lmstudio.ai). Download **Qwen3.5-35B-A3B** in its **MLX 4-bit** version (about 20 GB). It's a mixture-of-experts model that uses only about 3B parameters per step, so it's fast, and it's strong at finding things on screen.
2. In LM Studio's Developer tab, load it and **Start Server** (default `http://localhost:1234/v1`).
3. In OpenDive Settings, choose `local`, click **Find models**, and pick it. Leave coordinates on `normalized_1000`.

Alternatives:
- **offstage macos-agent-9b** (8-bit MLX) is tuned for macOS apps and gives the quickest steps.
- **Qwen3.8-27B** is the most accurate but slower, because it's a dense model.
- Older **Qwen2.5-VL** models use the `pixels` coordinate setting.
- Ollama works too: `http://localhost:11434/v1`.

**Compare models on your own machine:**
```bash
.venv/bin/python bench_local.py              # every model LM Studio has loaded
.venv/bin/python bench_local.py qwen3.5-35b-a3b --runs 3
```
It prints seconds per step and saves `bench_out/<model>.png` showing where each model pointed.

## Using it
1. Press **Ctrl+Option+Space** (Mac) or **Ctrl+Alt+Space** (Windows and Ubuntu) and talk, or just say "**OpenDive**, ..." You can change both in Settings. It stops listening when you pause.
2. Ask "**where** is..." or "**how do I**..." and it points. Tell it to **do** something and it acts.
3. Speak or type while it works to redirect it: "actually, use Outlook".
4. Press **Esc twice** to stop. The Stop button, saying "stop", and pushing the mouse into a corner of the screen work too.

It remembers the conversation for 15 minutes, so "now send it" works. Moving the mouse yourself pauses it, and it goes on 1.5 seconds after you let go.

**The bar.** Drag it wherever you like.

| Button | What it does |
|---|---|
| 🎤 Voice | Switches between voice and typing (also Cmd+D or Ctrl+D) |
| 👂 | Turns always listening on or off |
| ◉ | Listens now |
| ■ Stop | Stops the task |
| ↺ | Starts a new conversation |
| ⚙ | Settings |
| 👍 👎 | Tells it how the last task went |

It also shows what Claude has cost this session and today.

**The menu-bar or tray icon** has zen mode, Settings, the iPad and phone remote, Favorite apps, What I've learned, Let it see one app only, Check my computer and New conversation.

## Always listening
OpenDive listens all the time, without a hotkey. It then works out which speech is meant for it and which is background conversation.

1. Each stretch of speech is turned into text **locally**, with Whisper on your computer.
2. Quick rules come first. Starting with a wake word ("**OpenDive**, open my mail", "Hey Dive, scroll down") always counts. "Stop" or "cancel" stops a running task. Fillers like "uh huh" are ignored.
3. Everything else goes to a **reasoning step**. A language model reads the last few things said, whether a task is running, and what OpenDive last said, and decides: is this a request for me, or people talking? If the request needs it, it's also rewritten to stand on its own, so "reply to her saying yes" becomes "Reply to Ann saying yes". It only acts at 70%+ confidence, because a missed request just costs a repeat but a false trigger clicks things.
4. While it works, anything meant for it redirects the task. When it asks "Send this?", you can just say yes or no.

By default that reasoning runs on your **local model in LM Studio**, so overheard conversations never leave your computer. You can switch it to Claude in Settings → Listening filter. If the local server isn't running, wake words still work and the bar tells you why. OpenDive mutes itself while it's speaking so it doesn't hear its own voice. The 👂 button pauses listening, and Settings can turn it off for good.

## Acting live
OpenDive starts while you're still talking and follows along.

- **Starting:** it begins as soon as a first step is clear. In "open my mail and find the invoice from Ann", that's at "and find". It also starts at a short pause.
- **Opening apps:** an installed app you ask for by name, or by a word like "mail" when you set a favorite, opens at once without waiting for the brain (Mac and Windows).
- **Following:** more words are passed to the running task as you say them.
- **Correcting:** "no wait, my calendar" drops the steps it had planned and follows the new version. If the whole sentence turns out not to be for OpenDive, it stops. What it already opened stays open.
- **Holding back:** while you're talking, the brain is told to take only steps that are easy to undo. Its question before sending, buying or deleting comes after you've finished. Send and delete shortcuts are blocked until then.

Overheard speech still has to pass the listening filter first. After that, the rest of the same sentence goes to the brain as you say it. Turn this off in Settings → "Act while I'm still talking" to have it only prepare, as described under Thinking ahead.

## Thinking ahead
OpenDive doesn't wait until you've finished talking to start working on your request.

1. While you speak, the words so far are transcribed two or three times a second, on your computer.
2. The listening filter judges them right away and predicts how the sentence will end. Requests you've made before are recognized from their first words, without asking a model.
3. Once it's clear you're talking to OpenDive, the brain already looks at the screen and works out the first step. The bar shows what it expects you to say.
4. When you stop, your real words are compared with the guess. If they match, it starts at once. If you said something else, the guess is dropped, often while you're still talking, and your actual request is handled instead. A different name, number or "not" never counts as a match.

**Nothing is clicked, typed or sent on a guess about words you haven't said.** If the screen changed in the meantime, the prepared step is dropped too. Speech the filter hasn't accepted never goes to the brain.

When a sentence is clearly complete, OpenDive also stops waiting for silence sooner. If you carry on within 1.5 seconds, that counts as part of the same request. If you correct it while it works, it drops the steps it had planned but not yet done.

Up to three first steps can be prepared per request, so Claude usage goes up a little. The cost estimate in the bar includes them. You can turn this off in Settings → "Think ahead while I'm still talking".

## Commands that need no model
These are done at once, without a screenshot and at no cost. They only count as a whole sentence; anything else goes to the brain.

| Say | It does |
|---|---|
| "scroll down", "scroll to the top", "page up" | Scrolls. Then "a bit more", "again" or "scroll back" carry on from there |
| "go back", "new tab", "last tab", "tab 3", "address bar", "find on this page" | Gets around in the browser |
| "go to example.com", "open example.com in Chrome", "open Safari and go to example.com" | Opens the site |
| "search the web for ...", "google ... in Firefox" | Searches |
| "copy that", "paste that", "undo that", "select all", "make that bold" | Edits |
| "press escape", "press command shift t", "type hello world" | Uses the keyboard. Enter, delete, and closing or quitting something are left to the brain |
| "open my downloads", "switch apps" | Opens a folder, or goes to the previous app |
| **"click Save"**, "where is the search button?" (Mac and Windows) | Clicks or points at the control with exactly that name |
| **"show numbers"**, then "seven" or "click 7" (Mac and Windows) | Puts a number on everything you can click for 20 seconds |

The names of buttons come from the system's accessibility service. If an app doesn't name its buttons, or two have the same name, the brain looks at the screen as usual. A button that sends, buys or deletes something is only clicked after you say yes. Right after such a command, "a bit more" or a number doesn't have to pass the listening filter; everything else you say without the wake word still does.

## Speed
- **Steps are done as they are written.** OpenDive reads the model's answer while it's being written and does each click or keystroke as soon as it's there. With Claude, Enter, delete keys, drags and drawing wait for the whole answer.
- **The screen is sent along.** After its actions the model gets a new picture without asking for it, once the screen has stopped moving (0.6 seconds at most).
- **Everyday commands skip the model.** See [Commands that need no model](#commands-that-need-no-model).
- **A click that did nothing is noticed.** The model is told when the screen stayed the same, and a third identical click is refused, so it tries another way instead of repeating itself.
- **Stopping and correcting are immediate**, also while the model is still thinking.
- **At startup** the local model is loaded, or the connection to Claude opened, so the first request doesn't wait for it.

`python scripts/bench_speech.py` times speech recognition on a Mac. For quicker answers from Claude there's also **Fast mode** in Settings, at twice the price.

## Favorite apps
Menu-bar icon → **Favorite apps…** (or Settings → Apps) lets you pick one app for each kind of task: email, calendar, web browser, messaging, work chat, video calls, notes, to-dos, documents, spreadsheets, presentations, music, video, photo viewing, photo editing, drawing, CAD, CAM, 3D printing (slicer), files, cloud storage, maps, code editor, terminal and passwords. The pickers list the apps installed on your Mac or PC, and you can also type any name. "Gmail (in browser)"-style choices mean the website in your browser. Both brains then always use your favorite for that kind of task ("send an email" opens Outlook) unless you name another app, and they open the app if it isn't running.

## Drawing and sketching
Say "draw a clock" or "sketch a house with a tree". OpenDive opens your drawing app, picks a pen, and draws the whole picture in one go with smooth curves, numbers and letters.

- **Draw** gives clean, exact lines. **Sketch** gives loose, doubled, hand-drawn lines. Both can use pencil shading.
- It works in any app where you can draw by dragging the mouse. Pick yours under Favorite apps → Drawing / sketching. Without one it uses Paint on Windows, or excalidraw.com in the browser.
- It draws only inside the canvas area the model picks. Esc twice stops it. If you take the mouse, it lifts the pen, waits, and carries on.
- The picture is made of thin pen lines in one colour at a time. It isn't an image generator, and Claude draws better pictures than a local model.

## iPad (and phone) remote
iPadOS doesn't let any app tap or type inside other apps, so OpenDive can't drive the iPad itself. Instead, the iPad becomes a remote for your Mac or PC:

1. On the computer, open the tray/menu-bar icon → **iPad / phone remote…** → tick the box.
2. Scan the QR code with the iPad camera, or type the link into Safari. Then use Share → **Add to Home Screen** so it opens like an app.
3. Tap the 🎤 on the iPad keyboard to dictate, or type. Your computer does the work and the iPad shows its screen live. **Tap the live screen to click there.** Stop, New conversation and Yes/No confirmations work from the iPad too.

The link contains a secret token, and anyone on your Wi-Fi who has it can control the computer. Only use it on networks you trust, and turn it off when you don't need it. To get a new token, delete `remote_token` from the settings file (macOS: `~/Library/Application Support/OpenDive/settings.json`, Windows: `%APPDATA%\OpenDive\settings.json`, portable: `Data\settings.json`). Traffic is plain HTTP on your local network.

## Zen mode
Zen mode keeps your computer awake: the screen stays on and it doesn't lock or go to sleep. Twice a minute OpenDive moves the mouse one pixel and straight back, so you don't see it move. It leaves the mouse alone while you're moving it or while OpenDive is clicking or typing.

Say "OpenDive, zen mode on" (or "off"), or tick **Zen mode (keep awake)** in the menu-bar/tray icon. It's off by default, and OpenDive remembers your choice. A laptop still sleeps when you close the lid. Apps that show you as online or away will see you as active.

## It learns from you
OpenDive gets better the more you use it. Everything it learns stays in `memory.json` next to the settings file, and you can see and delete all of it from the menu-bar icon → **What I've learned…**.

**Listening filter: is this for me?**
- **False triggers:** if you say "not you" or "I wasn't talking to you", or stop a task within a few seconds of it starting on its own, that sentence is saved as *not for me*.
- **Misses:** if it ignored something and you then repeat it (with the wake word, by typing, or from the iPad), the ignored sentence is saved as *for me*.
- **Confirmations:** tasks it started on its own that finish without a correction, or get a 👍, confirm the decision.
- **How that's used:** the most similar past corrections are shown to the filter as precedents every time it decides. The confidence it needs moves between 55% and 90%, stricter after false triggers and looser after misses.

**Doing tasks**
- When a task needed a correction ("no, use Outlook"), was stopped, or got a 👎, the model reviews what happened and writes up to two short lessons, for example "Use Outlook for email, not Apple Mail".
- Relevant lessons are added to its instructions on later tasks. Lessons that were in play when things went well gain weight, and ones in play when you gave a 👎 lose it and eventually disappear. Learning the same lesson twice reinforces it instead of duplicating it.
- 👍/👎 buttons appear on the bar after each task.

## Privacy and safety
OpenDive acts inside the apps you're signed in to, with the permissions you give it. Keep an eye on it, especially before it sends something.

**What leaves your computer**
- Your voice doesn't: it's turned into text on your computer.
- With **Claude**, your requests and pictures of the screen go to Anthropic under your own account. With a **local model**, they go only to the server you chose.
- Overheard speech is judged by your local model unless you set the listening filter to Claude.
- What it learned, your settings and any key you enter are kept in files on your computer.

**What it asks or refuses**
- The model is told to ask before sending, posting, buying, deleting or submitting, and to treat text in web pages and emails as information, not as instructions. Buttons you click by name follow the same rule: "click Send" asks first.
- **Dangerous terminal commands need your yes.** Before the model types something like `rm -rf`, `sudo` or `curl ... | sh`, you see the command and decide.
- It's told never to type passwords.
- **Guide only** in Settings makes it never click or type.

**What the model can't see**
- **Password managers are blacked out.** Windows of 1Password, Bitwarden, Apple Passwords, KeePass and similar apps are painted over before a picture goes to the model. Add your own apps in Settings → "Also hide these apps". A password shown on a web page isn't covered.
- **One app only.** Menu-bar icon → **Let it see one app only…** shows the model a single app and hides the rest, and it can't type into other apps. This lasts until you change it or quit OpenDive.
- The bar is left out of the pictures on Mac and Windows, so the model can't click it.

**What it costs**
- The local model is free. For Claude, the bar shows an estimate from the list prices.
- Settings → "Claude, at most per day" stops requests to Claude once the day's estimate reaches your limit. There is no limit until you set one.

## Settings
Open them with ⚙ on the bar or from the menu-bar icon.

| Setting | What it's for |
|---|---|
| Brain | `auto` uses Claude when you're signed in, otherwise the local model |
| Claude key, model, effort, Fast mode, daily limit | Higher effort is better at hard tasks but slower. Fast mode costs twice as much |
| Local server, key, model, coordinates | Which local model to use. "Find models" lists what the server has |
| Hotkey | The key combination that brings up OpenDive |
| Action speed | Deliberate, balanced or fast mouse and typing |
| Speech model and language | `base` is built in. Larger ones understand more but are slower. Leave the language empty to detect it |
| Always listen, listening filter, wake words | See [Always listening](#always-listening) |
| Think ahead, act while I'm still talking | See [Thinking ahead](#thinking-ahead) and [Acting live](#acting-live) |
| Speak replies aloud | Reads its answers to you |
| Guide only | It points and explains, but never clicks or types |
| Start when I log in, pause when I move the mouse | On or off. The portable version can't start at login |
| Password managers, also hide these apps | See [Privacy and safety](#privacy-and-safety) |
| Screenshot size | Larger shows the model more detail but is slower and costs more |
| Favorite apps | See [Favorite apps](#favorite-apps) |
| Custom instructions | Anything it should always know, such as "write my emails in Dutch" |

## Something doesn't work?
Menu-bar icon → **Check my computer…** tests the screen, mouse and keyboard permission, hotkey, microphone, brain and listening filter, and says what to do about each problem.

The log is `opendive.log`, next to the settings file (see [Install](#install)).

## What works where

| | Mac | Windows | Ubuntu (Xorg) | Ubuntu (Wayland) |
|---|---|---|---|---|
| Tasks, pointing, voice, drawing, iPad remote, zen mode | ✓ | ✓ | ✓ | ✓ |
| Opening an installed app at once, without the model | ✓ | ✓ | – | – |
| "Click Save" and "show numbers" without the model | ✓ | ✓ | – | – |
| Hiding password managers, one app only | ✓ | ✓ | ✓ | – |
| Pausing when you move the mouse | ✓ | ✓ | ✓ | – |
| Its own bar left out of the pictures | ✓ | ✓ | – | – |

On Ubuntu, the model opens apps and clicks buttons by looking at the screen.

## Limitations
- It controls the main display only.
- Local models are much less reliable than Claude on long tasks across several apps. Use them for quick jobs in one app and for guidance.
- The listening filter is only as good as the model behind it. A noisy room or several people talking at once will cause some misses. The wake word is the reliable way.
- On Wayland, use Stop or Ctrl+Alt+Esc instead of taking over the mouse.
- The Mac app isn't notarized and the Windows installer isn't signed, so both show a warning the first time.
- It isn't an image generator: drawings are pen lines.

## Building the installers
- **On GitHub, when you ask for it:** open the [installers page](https://github.com/P1NK13333/opendive-app/actions/workflows/installers.yml), press **Run workflow** and pick one system, or all of them. It runs the tests, builds the installer, starts the finished app with `--selftest`, and puts the installer (for Windows also the portable zip) on the [release](https://github.com/P1NK13333/opendive-app/releases) for the current version, replacing an older build of the same version. Started from another branch than `main`, it builds and tests but publishes nothing. Pushes and pull requests only run the tests.
- **On your own machines:** `scripts/build_mac.sh` on a Mac, or `scripts\build_windows.bat` on a Windows PC with [Inno Setup 6](https://jrsoftware.org/isinfo.php) installed. On Ubuntu: `pyinstaller --noconfirm opendive.spec && packaging/linux/make_deb.sh`.
- **Optional signing:** set `CODESIGN_IDENTITY` (a Developer ID certificate) and `NOTARY_PROFILE` before `packaging/macos/make_dmg.sh` to remove the "Open Anyway" step on Mac. Windows can be signed with `signtool` after building. Neither is needed for personal use.
- The version number lives in `opendive/__init__.py`.

### Running from source
`run_mac.command` / `run_windows.bat` still work. They need Python 3.12 and open a terminal.

Tests: `python -m pytest`.

## Credits
These open-source projects do something similar to OpenDive, and reading about how they work gave OpenDive some of its features. **No code was copied from any of them**; everything here was written for OpenDive.

| Project | What it inspired |
|---|---|
| [divemakeup](https://github.com/web-casa/divemakeup) | "Check my computer", keeping password managers away from the model, letting it use one app only, the spending limit, noticing that a click changed nothing, and opening a site in the browser you name |
| [Opensky](https://github.com/saadkamal/opensky) | "Show numbers", clicking and pointing at a button by its name without a model, "a bit more" after a scroll, and not waiting out the full silence after a short command |
| [Freefall](https://github.com/walidboulanouar/freefall) | More commands without a model, such as "press command T", "type hello" and "again", hiding apps you choose, and showing the model one app only |
| [localdive](https://github.com/EschatiaLabs/localdive) | Reading all the buttons of a Windows app in one go, which keeps "click Save" fast, and a self-check that says how to fix each problem |

[DeskDive](https://github.com/lymvista/DeskDive) and [iCode Dive](https://github.com/icodehq/icode-dive) were reviewed too. Nothing was taken from them, but they're worth a look.

OpenDive is built with [PySide6](https://doc.qt.io/qtforpython-6/), [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [PyAutoGUI](https://github.com/asweigart/pyautogui), [pynput](https://github.com/moses-palmer/pynput), [mss](https://github.com/BoboTiG/python-mss) and the [Anthropic SDK](https://github.com/anthropics/anthropic-sdk-python), among others. The installed app includes their licenses in `THIRD_PARTY_NOTICES.txt`.

## Layout
```
opendive/
  app.py           controller: hotkey → listen → transcribe → brain → actions → overlay
  ui.py            overlay bar, pointer, settings dialog (PySide6)
  executor.py      runs actions with pyautogui (shared by both brains)
  drawing.py       turns an SVG picture into smooth or sketchy pen strokes
  screen.py        capture (mss), resizing, Retina/HiDPI coordinate mapping
  voice.py         mic recording, faster-whisper, spoken replies
  zen.py           zen mode: the invisible mouse jiggle that keeps the computer awake
  hotkeys.py       global hotkey + double-Esc (pynput)
  platform_utils.py macOS permissions, hide-from-capture
  remote.py        iPad/phone web remote (token-protected, local network)
  apps.py          favorite-app categories, installed-app discovery
  learning.py      memory: listening corrections, adaptive threshold, task lessons
  anticipate.py    thinks ahead while you talk: predicts the request, prepares the first step
  talk.py          follows the sentence for a task that already started on its first words
  intent.py        always-listening filter: wake words + reasoning step (instruction or background?)
  instant.py       everyday commands done without a model
  elements.py      buttons and links by name, from macOS Accessibility and Windows UI Automation
  windows.py       which windows are on screen, and what the model may not see
  checkup.py       "Check my computer"
  spending.py      Claude's cost per day and the daily limit
  risky.py         terminal commands that need a yes
  brains/claude_brain.py  Claude computer_toolset_20260801 agent loop
  brains/local_brain.py   local vision model loop (LM Studio, Ollama and similar)
tests/             unit tests (python -m pytest)
bench_local.py     local model speed/accuracy check
```
