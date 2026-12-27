<h1 align="center">🏕️ DSTCamp</h1>

<p align="center">
  <strong>An all-in-one Windows manager for local <em>Don't Starve Together</em> servers</strong><br>
  Create worlds, configure Mods, run dedicated servers, back up saves, tunnel, and accelerate the lobby — all from one GUI.
</p>

<p align="center">
  <a href="https://github.com/chengzhirenchaoshuai/DSTCamp/releases"><img alt="Release" src="https://img.shields.io/github/v/release/chengzhirenchaoshuai/DSTCamp?color=orange"></a>
  <img alt="Python" src="https://img.shields.io/badge/python-3.12%2B-blue">
  <img alt="UI" src="https://img.shields.io/badge/UI-Qt%20(PySide6)-41cd52">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows-informational">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-green">
</p>

<p align="center">
  <a href="#-download-and-run">Download</a> ·
  <a href="#-features">Features</a> ·
  <a href="#-storage-layout">Storage</a> ·
  <a href="#-sponsor">Sponsor</a> ·
  <a href="#-development">Development</a> ·
  <a href="#179-changes">Changelog</a> ·
  <a href="README.md">中文</a>
</p>

---

## 🧭 Features

| | Module | Capabilities |
|:-:|---|---|
| 🖥️ | **Local server** | Start/stop/restart, console, announcements, player list, rollback, port preflight, crash auto-restart, runtime and log diagnostics, LuaJIT acceleration |
| 🧩 | **Mods** | Steam/WeGame Mod scanning, toggling and configuration, presets, Workshop updates and status, V1 Legacy deployment, stale-copy cleanup, missing-Mod checks |
| 🌍 | **World settings** | Independent Forest/Caves settings, icons and value labels, Island Adventures / Porkland / Beneath the World Below worlds |
| ⚙️ | **Server config** | `cluster.ini`, `server.ini`, shared token pool, administrators and blocklist (pick from players in your saves) |
| 💾 | **Saves** | Player status and Klei IDs, manual/automatic backup and restore, rollback (undoable), offline world reset, copy between server and local saves, package for sharing, create/delete saves |
| 🌐 | **Tunneling & acceleration** | SakuraFrp, Lolia, self-hosted frps (one-click SSH deploy), Mihomo TUN + WireGuard lobby acceleration with route diagnostics |

Also included: Chinese/English UI, six themes, three fonts with four size levels, custom backgrounds, lite mode, system tray, remembered window size and position, and verified auto-update.

> [!NOTE]
> WeGame does not provide one-click dedicated-server launching. DSTCamp does not bypass platform restrictions.

## 📦 Download and run

Download from [GitHub Releases](https://github.com/chengzhirenchaoshuai/DSTCamp/releases) or [Gitee Releases](https://gitee.com/orange-blade/DSTCamp/releases):

| File | Description |
|---|---|
| `DSTCamp-<version>.exe` | Single-file build, no installation needed; rarely used tools such as frpc/frps and the SakuraFrp frpc are downloaded on first use |
| `DSTCamp-<version>.sha256.json` | Publisher-signed file sizes and SHA-256 hashes for the updater and manual verification |
| `*.hdiff` | Incremental patches from recent versions, used by auto-update |

Users on 1.4.0 or later can update in place from the About dialog or the update prompt at startup. On a poor connection, download the full, patch or tools package from the cloud drives listed under "About → Manual Update" and click "Import from File".

> **Nothing happens on double-click?** Windows may block files marked as downloaded from another computer: right-click the EXE → Properties → check "Unblock" at the bottom → OK, then double-click again. After one successful launch, the app clears this mark automatically.
>
> **"Smart App Control blocked an app that may be unsafe"?** This is Windows 11 Smart App Control, which blocks programs without a code signature. The dialog has no option to run anyway; "OK" only closes it. "Unblock" does not help here (the option is usually not even shown in Properties); the only way is to choose "Off" in "Windows Security → App & browser control → Smart App Control settings". Note the warning in the confirmation dialog: once turned off, it cannot be turned back on unless you reset this PC.
>
> **Creating a save fails with "The system cannot find the file specified", or the server reports "Cannot Write Save Folder"?** Windows Controlled Folder Access is most likely protecting your Documents folder and blocking DSTCamp or the server program. Click "Allow DSTCamp" / "Allow Server Program" in the error window to add it to the allowed list (requires administrator approval), or open "Windows Security → Virus & threat protection → Protection history", find "Protected folder access blocked" and choose "Allow on device". Windows reads the allowed list only when a program starts, so restart DSTCamp after allowing it (for the server program, just start the server again). The allowed list records the program's full path, so allow it again after moving the EXE.

To run from source (for development; a plain wheel does not include `icons/` and `tools/`):

```powershell
pip install -e .
python -m dstools.qt.app
```

## ☁️ Cloud servers without the Steam client

If you host locally with the Steam client, you can skip this section -- none of it shows up in the UI.

On a small Windows cloud server where you'd rather not keep the Steam client running, pick "Host on a cloud server" on first launch to use the bundled SteamCMD (change it later under "Settings → Hosting Setup..."). SteamCMD then installs and updates the Dedicated Server and downloads, updates and cleans up Workshop Mods (download by ID, Mod update check before launch), anonymously or with a Steam account (only the username is saved). The "SteamCMD" row on the Local Server page shows the login status; click "Settings" to use another steamcmd.exe or sign in.

## 🗂️ Storage layout

Bundled, read-only resources used on every start:

```text
icons/   Window and UI icons, world-setting icons, official character avatars, recommended-Mod icons
tools/   ktech (texture conversion), incremental patch tool, bundled fonts (frpc/frps, SakuraFrp frpc and the VC++ 2013 runtime are downloaded to data/tools on demand)
```

Runtime data lives in `%APPDATA%/DSTCamp/`:

```text
settings.json   All user settings
cache/          Generated on demand, safe to clear: Mod metadata/versions/translations/icons, character and world-Mod icons, parsed logs, ktech runtime copy
data/           Kept: custom background, player registry, port backups, auto-restart log, update packages, on-demand tools and resident tool copies, frpc configs
security/       Credentials: SSH keys and host trust, WireGuard/Mihomo configs, Lolia sign-in tokens
```

`cache/` can be moved under Settings → Cache folder (ASCII-only path). Clearing it never touches `data/` or `security/`.

## ☕ Sponsor

DSTCamp is free and open source, maintained by the author in their spare time. If it helped you, feel free to buy the author a drink by scanning the code below with WeChat (also available from "Sponsor" in the app's menu bar). Every bit of support keeps the updates coming.

<p align="center">
  <img alt="WeChat tip QR code" src="icons/ui/sponsor_wechat.png" width="220">
</p>

## 🛠️ Development

```text
dstools/qt/            Qt UI: app.py entry, window.py main window, pages/ tabs, dialogs.py, theme.py;
                       feature dialogs and panels live in mod/, world/, tunnel/ (tunneling) and server/ (console)
dstools/features/      UI-independent business logic per feature: mod, world, local_service, save_browser,
                       cluster_config, sakura, lolia, frp_selfhost
dstools/shared/        Cross-feature infrastructure: paths, settings, Lua/INI parsing, ports, palettes and font styles
dstools/i18n/          Chinese/English strings (strings.py is the single source)
scripts/               run_gui.py release entry, build_exe.py packaging, sync_gitee_releases.ps1
tests/                 Script-style regression tests (no pytest)
```

```powershell
python tests/run_all.py             # discover tests/test_*.py and run each in an isolated subprocess
pip install -e ".[build]"
python scripts/build_exe.py         # stage allowlisted resources in build/, write the EXE and sha256.json to release/, smoke-test it
```

`tests/_harness.py` runs every `test_*` function in definition order, so new tests need no registration. Real Windows GUI, Steam, frpc, and game behavior still require manual validation before release.

## 2.3.6 changes

### ✨ New features

- Local saves hosted from the game now get a live log and error diagnosis.
- The save info page adds "Copy as Local Save" to turn a server save into a local save the game can open.

### 🐞 Fixes

- The app occasionally crashed after closing a dialog.
- A local save without caves open in the game wasn't detected as running, so related actions could conflict with the game.

<details>
<summary><strong>Earlier versions (1.3.5 ~ 2.3.5)</strong></summary>

### 2.3.5

#### ✨ New features

- Rollback now lets you pick which save to go back to; a rollback can be undone, and it also works while the server is stopped. The save page gets a "Rollback" button.
- frpc for NAT traversal restarts automatically if it exits unexpectedly, for SakuraFrp, Lolia and self-hosted nodes.
- Settings -> Unattended adds "Resume last servers when DSTCamp opens", with a choice of delay and a countdown you can cancel.
- New click effects: clicking anywhere in the app shows a Ring, Sparks, Ripples, Pixels or Stars effect in colors you choose; change or turn it off under Settings -> Appearance -> Click Effect.

#### ✨ Improvements

- A tray notification appears when frpc loses its node and reconnects while players drop; the status line shows reconnects in the last hour, with troubleshooting tips when there are many.
- The save info page is reorganized: actions are grouped at the top, and player cards show nicknames plus health, sanity, hunger and temperature.
- Buttons give clearer feedback when hovered and pressed.
- The "switch back to an old session" confirmation is easier to read and only lists how each world's day count changes.
- Qt's built-in dialogs, such as the color picker and text box context menus, now follow the interface language instead of always showing English.

#### 🐞 Fixes

- Day counts on the save page and in the pre-launch check were one day behind the game.
- Switching to the Server Config page froze for about 1.6 seconds.

### 2.3.4

#### ✨ New features

- "Reset World Offline" adds "Keep the original map": terrain and resource locations stay the same, and the world goes back to how it was when first generated. For older saves whose initial map the game has cleaned up, it is recovered from backups automatically; if none has it, the option is unavailable.

#### ✨ Improvements

- World settings are updated for the latest Beneath the World Below and Tropical Adventures remake.

#### 🐞 Fixes

- Another program's winmm.dll in the game folder was mistaken for the LuaJIT patch, and could be deleted or overwritten when uninstalling or updating before server start.

### 2.3.3

#### ✨ New features

- World settings are updated for the latest game version, adding a dozen or so options such as Ghosts, Tallbirds, Buzzards, Volt Goats and Ink Blight Events; the latest Heap of Foods and Tropical Adventures remake are supported as well.
- Caves and other worlds can be reset on their own: "Reset World Offline" lets you pick which worlds to reset, and the consoles of caves and other worlds add "Reset This World".

#### ✨ Improvements

- With 3 worlds or fewer, the world picker shows as tabs you can switch with one click; the master world comes first.
- Switching worlds on the Mod page is faster and no longer reloads the whole page.
- When Above the Clouds and Island Adventures are both enabled without the Three Worlds Patch, a hint explains what to do instead of a "Failed to Create Save" error.

#### 🐞 Fixes

- "Export Mod List Image", "Save as Preset" and "Apply Preset" could not be used for local saves.
- Remaining Mod icons stopped showing if you switched worlds before they finished loading.
- When the Mod page reloaded, names briefly showed in English or blank before coming back.

### 2.3.2

#### ✨ New features

- Online Players in the server console can kick and ban players; admins and the host cannot be removed.
- Settings -> General adds a "Friend Direct" switch; when it is off, the tab is hidden and nothing runs in the background.

#### ✨ Improvements

- Public IPv4 direct connection checks whether you really have a public IP.
- Adding or removing blocklist entries takes effect while the server is running, without a restart.
- Settings show whether auto-resume at startup will work and which saves it will resume; the reason a save was not resumed is logged.
- "Start All" is faster with self-hosted FRP.
- When a new version is found but its update files are not ready yet, the download page no longer pops up; the check retries automatically later.

#### 🐞 Fixes

- Players banned in-game did not show up on the blocklist page.

### 2.3.1

#### ✨ New features

- Friend Direct supports public IPv4 direct connections, including rooms without a tunnel; room codes can use a DDNS domain.
- The lobby acceleration sub-page shows whether acceleration is actually working.
- Settings -> Appearance adds a "Primary and Secondary Buttons" switch.

#### ✨ Improvements

- The status bar shows whether this PC has IPv6.
- Exported Mod list images can choose the column count, and the preview closes after copying.
- Secondary buttons go back to the background shade used before 2.3.0.
- Friend Direct guards against replayed packets, and the room card and room settings are simpler.
- A banner appears when the Mod icon tool is not ready.

#### 🐞 Fixes

- Some text was clipped after switching to a very large font size while running.
- Servers inherited environment variables set by tools such as Clash, so the address registered in the lobby was wrong.

### 2.3.0

#### ✨ New features

- Unattended hosting: new "Auto-restart for updates" restarts right away when Mods or the game update and nobody is online, or counts down with a warning when players are; crash restarts update outdated Mods first; adds frozen-world detection, keeping the PC from sleeping while servers run, and resuming servers after boot.
- Dark mode: choose light, dark or Use System Setting, with separate color themes and background images for each mode.
- A new Settings window gathers all global settings by category; the File menu is gone.
- Friend Direct adds "IPv6 only (no tunnel)" rooms, usable directly when both sides have public IPv6, without using a tunnel slot.
- When Windows Controlled folder access blocks writing saves, it is recognized and DSTCamp or the server program can be allowed in one click.

#### ✨ Improvements

- Buttons are split into primary and secondary: each block keeps one primary button, and disabled buttons are easy to spot; the Local Server page layout is tidied up.
- Log diagnosis adds "player join verification failed" (the hosting PC cannot reach Klei's verification server).
- The self-hosted frp connectivity check skips worlds that are not running, so it finishes faster.

#### 🐞 Fixes

- Fixing "Mod not registered by Steam" had no effect while the server was running.
- Right after turning on tunneling, the home page's "For Friends (Tunnel)" row stayed on "Loading…".

### 2.2.0

#### ✨ New features

- New "Friend Direct" tab: the host opens a room and sends the room code to friends, who paste it to join; it connects over IPv6 directly when possible, otherwise relays through a bridge tunnel (Lolia, Sakura or a self-hosted node). Hosts can see room members, remove friends and regenerate the room code; friends get a recent-rooms list and one-click launch-and-join; both sides have a connection log.
- New "Client Mode": people who only join friends' rooms can pick it on first launch, and only "Join a Friend's Room" is shown; switch any time from Settings.
- Settings adds "Hide Local Saves", so the save dropdown lists only server saves.

#### ✨ Improvements

- When hosting on your own PC, the public-IP connect code is hidden by default (most home broadband has no public IP, so it showed green yet could not be joined); the home page shows direct codes only as "address:port".
- "Collect logs" packs faster and shows progress; log bundles include each Mod's Steam registration status.
- Network check can be stopped at any time.
- World settings follow the Tropical Adventures remake update: adds "Isolate worldgen from mods", and the world area multiplier now defaults to 1.5.

#### 🐞 Fixes

- In multi-world saves, events such as Hallow's Nights turned on in the main world were missing in the caves.
- frpc logs contained garbage like "□[0m".
- The close badge on server world tabs showed a needless "Close window" tooltip on hover.

### 2.1.2

#### ✨ New features

- World settings support Heap of Foods and the Tropical Adventures remake.
- World presets and Mod presets can be edited directly and given icons.
- "Save as Preset" saves the currently enabled Mods directly, without ticking them one by one.

#### ✨ Improvements

- The config window of Mods with many options opens faster (about 1.4 s down to 0.4 s).
- When there are too many sound files, the warning suggests players install FmodLimit (now among the recommended Mods); the pre-launch warning can be turned off per save.
- Log bundles recognize Mods that lift the sound limit, so crash causes are judged more accurately.
- The preset and Mod preset windows no longer preselect the first row, and double-clicking a Mod preset applies it.
- "Pick from Save" for admins and the blocklist shows progress while reading, and repeated clicks no longer open several windows.

#### 🐞 Fixes

- Some Mods' configs could not be read (such as the Huahua World ranking system).

### 2.1.1

#### ✨ New features

- Mod sound limit warning: counts the sound files of enabled Mods and warns on the Mods page and before launch when nearing or over the limit (128 files; beyond that players crash while loading into the server, and the server reports nothing).

#### ✨ Improvements

- Save corruption prompts gain a "Start Anyway" button, so you can still launch if the check is wrong; automatic crash restart still stops on corruption.
- The Sakura token can be cleared: leave "Change Token" empty and confirm; existing mappings can still be turned off afterwards.

#### 🐞 Fixes

- Some healthy saves were misreported as "save file corrupted" and could not be launched.
- When the Sakura API errored (such as persistent HTTP 500), mappings stayed on "Loading" and could not be turned off.
- Sakura's turn-off-mapping prompts described the wrong situation; clicking frpc "Start" without a token did nothing.
- In the Mod update window, a very long Steam nickname widened the account filter and squeezed the tabs unreadable.

### 2.1.0

#### ✨ New features

- The Local Server page adds "Network check": it tests how this PC reaches Klei's servers and the current tunnel node, and says whether changing nodes would help; results appear as they come in and can be copied as an image to share in one click.
- Lolia and Sakura tunnel connect codes use the node IP directly, so players whose PCs cannot resolve the node domain can still connect; this can be turned off in Settings to go back to domains.
- Lolia's frpc reconnects to the new address automatically when the node changes IP or local DNS stops working; after reopening DSTCamp, an frpc left running from last time is taken over.
- SteamCMD mode supports unlisted (link-only) Workshop Mods.

#### ✨ Improvements

- The three connect code rows are named by who uses them: "For You" and "For Friends" when hosting on your own PC, "Server Only" and "For Everyone" on a cloud server; on a cloud server without mapping, the tunnel row is no longer shown.
- "Collect logs" has a tooltip, and log bundles record the version, each world's status and the connect code status; the console now copies logs per world (such as "Copy Master Log").
- Saved world settings and Mod configs go back to the game's own syntax, so other third-party tools can read them.
- The "Microsoft Defender Exclusion" window explains how to trust DSTCamp in third-party antivirus such as 360, Huorong or Avast.
- In SteamCMD mode, "Subscribe Recommended Mods" is renamed "Download Recommended Mods".

#### 🐞 Fixes

- With lobby acceleration turned on by mistake or not yet configured, launching reported "Lobby acceleration failed to start"; saves that do not use self-hosted tunneling now simply skip acceleration.
- Creating a save occasionally failed with "Access denied" (usually antivirus or OneDrive reading the freshly written files).

### 2.0.1

#### ✨ Improvements

- The frpc used by self-hosted nodes and Lolia, and the self-hosted frps, are upgraded to frp 0.72.0, fixing 100% CPU usage after a session closes, slow reconnection after a disconnect, and more.
- When frp or other components fail to download automatically, the cloud-drive tools package in your Downloads folder is imported automatically; the download window now offers "Download from Cloud Drive" and "Import Tools Package…" directly and continues once imported, with no need to look for it under About -> Manual Update. Manual Update also gains a download link for the tools package.
- The Lanzou extraction code in Manual Update is now 6666.

#### 🐞 Fixes

- One-click deployment of a self-hosted frps with a non-root account such as ubuntu always failed to upload the frps binary (No such file), leaving the server to download it from GitHub itself, which often hangs on servers in mainland China.
- When the server has SSH key login turned off, initial authentication was misreported as "the public key may not have been pushed correctly"; it now explains the cause and gives the commands to turn key login on.

### 2.0.0

#### ✨ Improvements

- Crash diagnosis now also lists local Mods under "possibly related Mods".
- Exported logs fold consecutive repeated lines in server logs, so very large logs (such as a Mod spamming the same line) are included instead of skipped.

#### 🐞 Fixes

- When the EXE was placed in a location such as the root of drive D, starting it deleted the whole tools folder next to it.
- With the cache folder set to a shared location such as a drive root, "Clear Cache Directory" deleted other files, as well as Mods downloaded by SteamCMD and its login state; it now deletes only DSTCamp's own files, and replacing a server's mods folder with a link moves the original folder to the Recycle Bin.
- In multi-world saves with "Shard Linking" turned off, the surface and caves could not reach each other; it is now turned on automatically before launch.
- Failing to reach Klei's login server was misreported as "Invalid Server Token".
- Local Mods whose folder names contain spaces were falsely reported as failed to load, and their names were shown incompletely.
- Saving room settings, admins or the token in the new save wizard raised an error.

### 1.9.9

#### ✨ New features

- When a black screen, power loss or forced restart corrupts a save, it is caught before the server starts: roll back to the last good snapshot in one click, or recover the index from a DSTCamp backup to keep your progress; load errors are no longer reported as "possible Mod conflict".
- The save info page adds "Switch to Old Session": when the game started a new day-0 world but the old progress is still on disk, switch back in one click.

#### ✨ Improvements

- Port conflict messages include the world name, so you can tell which two worlds conflict.
- The server save folder can no longer be set to a path with Chinese or other non-English characters; if already set, the pre-launch check explains how to change it.
- Log bundles now include 10 past server logs per world instead of 5.

#### 🐞 Fixes

- Turning on tunnel mapping with a corrupted server.ini rewrote it down to a single port line, causing port conflicts on launch; it is now caught before launch with a prompt to restore from backup.
- The save info page and backup summaries sometimes showed an old world that is no longer loaded as the current progress.
- After a tunnel was migrated or recreated on the provider's website, restarting the server still showed the old connect code.
- With only one game account, the account name and the Steam signed-in indicator were not shown.

### 1.9.8

#### ✨ Improvements

- The console's "Mods that failed to load" list shows the error text from the log with suggestions; Mods Steam has not registered can be fixed here with one-click resubscribe.
- Server diagnosis adds "crash caused by a Mod error", and detects "world generation failed" more accurately.
- When frpc cannot connect, a local DNS timeout is told apart from node problems; for DNS timeouts it suggests switching network or DNS instead of changing nodes.

#### 🐞 Fixes

- After choosing an existing Sakura tunnel and turning mapping off, mapping could not be turned on again.
- The local save Mod page showed Chinese++ Pro, the Bingbingyang runtime library and the LuaJIT companion Mod as "not installed", while the main Mods showed as disabled.
- Duplicate Mod detection falsely flagged series Mods by the same author.

### 1.9.7

#### ✨ New features

- Sakura tunneling can use tunnels that already exist in your account, and a world can have several (e.g. one VIP and one regular node).
- Crashes are recorded to an error log, which is included in log bundles.

#### ✨ Improvements

- Backup management can delete backups and show them in the folder, and explains when automatic backups happen.
- The default font now uses regular weight and grey text is darker; at the standard size text no longer mixes thin and bold strokes.
- Maximizing fills the screen.

#### 🐞 Fixes

- The Mod list and World Settings list kept jittering at some window sizes.
- New worlds copied settings from other saves on this PC (such as changed seasons or wildfires).
- Creating a save failed if no "Forest + Caves" save had ever been created in the game.
- "Possibly duplicate Mods" falsely flagged same-named scripts between an expansion and its base Mod, or ones each Mod loads via modimport.
- Mod names, authors and so on showed as escapes like `\232\138\177`.

### 1.9.6

#### ✨ New features

- World Settings and the create-world wizard support "Built-in Presets" (Survival, Relaxed, Endless and more).
- Duplicate or similar Mods are detected, with a suggestion to keep only one.
- The Mod configuration window shows option descriptions and the Mod's description, and gamepad buttons appear as icons.

#### ✨ Improvements

- After loading a custom preset, the game also shows that preset's name.
- Dialogs for choosing a configuration set or preset have a "Back" button.

#### 🐞 Fixes

- Changing client Mod settings while the game was running didn't take effect.
- DSTCamp crashed on launch when a room name or password contained `%`.
- Room names, cluster_key and similar text were rewritten as numbers (e.g. 007 became 7).
- Some Mods were misidentified as client-only or server-only.
- Removed the misleading "LuaJIT patch may be unable to read Mod files" diagnosis added in 1.9.5.

### 1.9.5

#### ✨ New features

- Before starting, Mods whose files exist but that Steam hasn't registered are detected and can be fixed in one click: the server skips such Mods silently, without a word in the log.

#### ✨ Improvements

- With LuaJIT on, "Mod file not found" errors are now diagnosed as a likely LuaJIT patch problem, suggesting you uninstall or update the patch before starting, instead of disabling the Mod that reported the error.
- When antivirus software blocks frpc, this is said directly, with a "Resolve Block" button that opens the Defender exclusions.
- Auto-update progress now reaches 100% and shows "Verifying" while the new version is checked, instead of sitting at 99%.

#### 🐞 Fixes

- Newly enabling the LuaJIT companion Mod wrote an invalid "Lua VM Type" value, so the world reloaded about every 10 seconds and players couldn't join. For saves already affected, the console reports "LuaJIT Patch Keeps Resetting the World": choose "Lua VM Type" again in that Mod's settings and save.

### 1.9.4

#### ✨ New features

- The Settings menu adds "Public Connect Address...": enter a fixed IP or DDNS domain, or leave it blank to keep auto-detection.

#### ✨ Improvements

- World drop-downs mark the master world with "(Master)".
- "Pause Game" is greyed out when no admin is online, with the reason on hover.

#### 🐞 Fixes

- A master world whose folder isn't named Master was treated as a secondary world, hiding global and other settings.
- Scrolling the mouse wheel over a drop-down could change its value by accident.

#### 🗑️ Removed

- Support for the delisted old three-in-one Mod (3811652910).

### 1.9.3

#### ✨ New features

- **"Pause Game / Resume Game" and "Players" in the server console**: the master world console can pause the whole save in one click (all worlds pause together), and the button follows the game's actual state; the old player list is now a "Players" window listing each online player's character portrait, world and alive/ghost state, where you can revive ghosts, kill a player (with confirmation) or revive all ghosts at once.
- **Unsubscribe from Workshop Mods from the Mod list's right-click menu**: Mods that were taken down or whose Workshop page won't open have no unsubscribe button on the web, and can now be unsubscribed in DSTCamp with the Steam account currently logged in; where unsubscribing isn't possible (local Mods, WeGame saves, the LuaJIT companion Mod and so on) the menu item is greyed out and a tooltip explains why.
- The "Disable client mods" switch is easier to use: it can be turned on right in the create-world wizard's Mod list (previously only from the Mod page after the save was created), and Mod configuration sets can include it, writing it when applied and mentioning it in the preview beforehand.

#### ✨ Improvements

- The Mod list filter adds a "Server Mods" tab, with the order now All / Enabled / Disabled / Server Mods / Client Mods / Local Mods, and filter descriptions shown on hover (the create-world wizard too).
- Unavailable menu items are now shown in grey and aren't highlighted on hover; they used to look the same as available ones.

### 1.9.2

#### ✨ New features

- **Mod world generation options are now adjustable**: the world generation options of Sakura Forest, Island Adventures Shipwrecked and Above the Clouds (including the three-in-one Mod) used to be view-only; their values are now registered from each Mod's source, matching the game.

#### 🐞 Fixes

All of these now match the game:

- Global, event, adventurer and other vanilla settings only follow the master world: they used to be decided by world type, so a Caves master world had no global settings while a Forest or Shipwrecked secondary world showed them.
- With Above the Clouds enabled, seasons, events, spawn mode and other vanilla settings only show when the Forest is the master world.
- Above the Clouds' temperate, humid and lush seasons follow the master world: they used to show only for Porkland, so with the three-in-one Mod they appeared in no world at all.
- Loading a world preset skips vanilla settings hidden by enabled Mods and lists them in the notice.
- Shipwrecked worlds gain missing settings (junkyard, nightmare werepig and more); volcano island items such as coffee bushes and obsidian also show in Shipwrecked worlds and follow the volcano island toggle.
- New Shipwrecked worlds have the volcano island disabled by default.
- New Porkland worlds with Island Adventures enabled have DST boats enabled and IA boats and drowning disabled; existing worlds missing these show the values actually in effect instead of the opposite.
- Krampus, butterflies, berry bushes, treeguards, fish shoals and others use Island Adventures' icons in Shipwrecked and Volcano worlds.
- Settings of a Mod installed only in the dedicated server's mods folder had no icons in World Settings.

### 1.9.1

#### ✨ New features

- **Support for "Client Mods to Server Mods" (3486375086)**: pick the client mods to convert right in DSTCamp's Mod settings (previously only possible in the game's host screen), and edit each one's server settings separately; before DSTCamp starts a server (including auto-restart), each mod's version is refreshed and option changes from mod updates are handled.

#### ✨ Improvements

- Saving Mods, world settings, room settings, the token, admins or the blocklist while a world is running now says the change takes effect after a restart, with "Restart Now" or "Later" (Later is the default, so online players aren't kicked by accident); saving Mods no longer shows two dialogs in a row.

#### 🐞 Fixes

- Changes to world configuration (server.ini) made while the world was running were overwritten on shutdown: saving is now blocked while it runs, with a prompt to stop that world first, and the form reverts to the values on disk.
- Mods that declare an empty options table and fill it in later (such as 景熹家居, 田园物语 and 星璃) showed as having no settings.
- Mods whose options table is assigned from a variable or expression (such as Moving Box and Louise) showed as having no settings.
- The list of mods selected in "Client Mods to Server Mods" was cleared after saving or applying a configuration set.

### 1.9.0

#### ✨ New features

- **Run Steam local saves from the Local Server tab** (saves made with "Host Game" in the game): start, stop, restart, view logs and roll back, using the same save the game uses. A token is assigned from the token pool, and Mods, room settings and world settings changed in the game are synced before each start; if the game currently has the save open, you are asked to return to the main menu first. While the save is running from the Local Server tab, its Mods, world settings and room settings can't be changed (they would be overwritten on shutdown), so stop the server first. WeGame local saves can still only be hosted from WeGame.
- **Sakura, Lolia and self-hosted tunnels support local saves**: enabling mapping turns off "Local only" and switches the save's in-game privacy to "Public"; local saves created in offline mode can't be mapped, and the reason is explained.

### 1.8.6

#### ✨ Improvements

- After switching mapping nodes, the new direct-connect code pops up right away with one-click copy and a reminder to send it to friends (the old code stops working once the node address changes); if the port changed while a world is running, the same box says a restart is needed. The confirmation before switching is shorter and worded the same for Sakura and Lolia.
- Before switching Lolia nodes, the new node is tested first (up to 15 seconds); if it can't connect, everything is restored, the old mapping keeps working, and you are asked to pick another node.
- Errors on Sakura's side now come with a readable hint: a server failure says to retry later, a rejected version number is most likely temporary, and a connection failure suggests checking the network; when creating a tunnel hits an internal Sakura server error, it says this isn't a problem with your settings. Previously it only showed "failed to start (exit code 1)".
- The "Guide" button on the LuaJIT Speed Patch row opens the author's documentation directly (the Chinese version in the Chinese UI).

#### 🐞 Fixes

- After switching Sakura nodes with an unchanged port, the Local Server tab still showed the old node's direct-connect code.
- Wrong mouse pointer at the window edges: no resize pointer, or the "move" pointer staying after moving in from another window; double-clicking the top or bottom edge no longer stretches the window to full height.

### 1.8.5

#### 🐞 Fixes

- After switching Sakura/Lolia nodes while a world was running and getting a new port, restarting the world as prompted let the game write the old port back, so direct connections timed out: ports are now checked against the mapping records and corrected before every start (including Start All and auto-restart).
- With an invalid server token (E_INVALID_TOKEN or no token found) the server didn't exit and frpc kept running, which looked like a tunneling problem: the console now reports "Invalid Server Token", explains that switching nodes won't help, and points you to regenerate and replace the token on the Klei website; auto-restart no longer retries this kind of failure.

### 1.8.4

#### ✨ New features

- **Switch Sakura nodes while mapping is on**: existing tunnels are migrated to the new node and the remote port usually stays the same; if it changes, the local port and server.ini are synced and frpc is restarted automatically, with no need to turn mapping off and on again. If some worlds fail to migrate (each tunnel has a cooldown of about 2 minutes after a migration), the migrated worlds stay on the new node; select that node again later to move the rest.
- **Switch Lolia nodes while mapping is on**: tunnels are created on the new node, keeping the original remote port where possible; the old tunnels are deleted and frpc restarted only after the configuration is written, and everything is restored if a step fails.

### 1.8.3

#### 🐞 Fixes

- **Found the real cause of LuaJIT crashing at startup**: a file name in the save root (Documents\Klei\DoNotStarveTogether) that the system code page can't convert, usually a garbled empty folder the game creates itself when a save folder was renamed to Chinese and then started. With LuaJIT on, these entries are now checked before starting and listed (with the original name recovered where possible), and the crash diagnosis now first suggests deleting the garbled folder.
- Save or world folder names with Chinese or other non-English characters are now caught before starting, with a prompt to rename them: the dedicated server can't read such a save and reads a garbled empty folder instead. The room name shown in game is not affected and can stay in Chinese.
- Removed the automatic LuaJIT cache clearing and retry added in 1.8.2; they don't help with the real cause.

#### ✨ Improvements

- Log bundles include the server console output (including LuaJIT injector lines that aren't written to server_log.txt), to help diagnose startup crashes.

### 1.8.2

#### 🐞 Fixes

- After a game update, dedicated servers with the LuaJIT Speed Patch could exit right at startup: this crash is now recognized and the cause and fix are shown directly (delete the companion Mod's folder and resubscribe in Steam; if you need the server up right away, uninstall the patch on the "LuaJIT Speed Patch" row first), and auto-restart no longer keeps retrying.
- The LuaJIT runtime cache is cleared automatically when the patch is installed or reinstalled and on the first start after a game update; if the server still crashes at startup, the cache is cleared once more and the start retried once, without any pop-up.

### 1.8.1

#### ✨ New features

- **Share a self-hosted FRP node with others**: "Manage node → Connection settings" lets you enter the frps port and token by hand; they are validated and take effect immediately, no redeploy needed. "Read from server" fills in the server's actual port and token over SSH, and you are warned when they don't match this PC.
- When enabling self-hosted mapping you can set each world's remote port by hand (leave blank to auto-assign); it is checked against the frps port, this PC's other mappings and ports already in use on the server.
- "Check connectivity" adds an end-to-end test: it sends a Don't Starve Together connection probe to each world's public port and only reports success when the server answers; without an answer it tells apart a world that isn't running from a broken frps → this PC path.
- Self-hosted FRP checks the server's system firewall (ufw/firewalld) for the frps port and each world's UDP ports, and can add the missing rules in one click; the packet capture check no longer mistakes the system firewall for being open.
- When frpc fails, the cause and a suggested fix are shown directly (previously just "exit code 1"): token mismatch, remote port in use/unavailable/not allowed, a mapping with the same name already online, frps unreachable, disconnected after connecting, and more — for self-hosted, Sakura and Lolia alike.
- "Manage node" has a new layout: server, connection and deployment are shown on separate cards, with the token partly masked in a monospace font.

#### 🔧 Component updates

- frpc and the self-hosted frps are updated to frp 0.71.1: fixes connections that could get stuck and never reconnect after a drop, and an frps crash that could be triggered remotely. Already-deployed self-hosted nodes need a redeploy from "Manage node" (check with others first on a shared node — redeploying overwrites the token on the server).
- Sakura frpc is updated to 0.51.0-sakura-15.1: updated built-in certificates, blocks the leaked eMudhra key, and supports Sakura Mux.

### 1.8.0

#### 🐞 Fixes

- After a power loss or forced shutdown, a corrupted `server.ini` in a save stopped DSTCamp from opening: corrupted content is now skipped and only recognizable settings are read; `cluster.ini`/`server.ini` are written in full and then swapped in, making further corruption less likely.
- Client-only Mods are now labeled "Client" instead of "Local", distinguishing them from local Mods placed manually in the mods folder.

### 1.7.9

#### ✨ New features

- **Reset World Offline**: the Save Info tab gains "Reset World Offline", which resets worlds without starting the server: it backs up first, then deletes each world's session saves, and the game generates new worlds from the current world settings on the next start. World settings, Mods and server configuration are kept.
- **Lite mode**: the Settings menu gains "Lite mode (for cloud servers)", which hides the background image, text outlines and window ornaments, skips toast fade animations and doesn't pre-warm the Mod cache at startup. When running on a server edition of Windows or in Remote Desktop, DSTCamp suggests it once after launch.

#### ⚡ Performance

- Faster startup and lower resident memory: the World, Mod, Server Config and Save Info tabs are built the first time you open them; only the Local Server and tunneling tabs are built at startup.
- Lower idle CPU and memory: the settings file is cached by modification time, Local Server status polling is split into fast and slow paths and slows down while the window is minimized, status labels restyle only when they change, and bundled fonts load on demand.
- The server console keeps 5,000 lines per world instead of 20,000 (about 27 MB per 20,000 lines measured); the full log stays in server_log.txt.

#### 🐞 Fixes

- Local Mods placed manually in the mods folder (such as Chinese-Pro) were read as Workshop Mods, so Mods that detect their source from the folder name showed the wrong name.

### 1.7.8

#### ✨ New features

- **Hosting setup**: on first launch, choose "Host on my own PC" or "Host on a cloud server" (changeable later in "Settings → Hosting Setup..."); it now decides the server program and channel. The "Auto" server program option, "Settings → Advanced", and the SteamCMD recommendation banner are removed.
- **Custom server save directory**: the Settings menu gains "Server Save Folder..." to set it, restore automatic detection, or open it; servers also start when saves are outside the default location, including on a different drive from "Documents". Accounts and local saves are still read from the game's default location.
- The "Switch Program" window uses card layout, the install guide is simpler, and F5 re-detects; "Add Mod Junction" is hidden when hosting with the Bundled Server.
- Log bundles include client logs from the hosting PC covering the same time period.

#### 🐞 Fixes

- The three-in-one Mod moved to "four Mods + a standalone patch (3826855460)" and no longer worked the old way: enabling the patch now brings in Island Adventures Core, Shipwrecked, Above the Clouds, and their patches, with five world types and a five-shard layout.
- With no server program found, clicking "Start" or "Switch Program" raised an error instead of showing the install guide.
- Saving settings failed when the file was briefly locked (WinError 5), interrupting actions such as switching scenarios.
- Message boxes with many buttons cut off their text; some Mod configuration group titles were not translated (e.g. Uncompromising Mode's Mod Compatibility).

### 1.7.7

#### ✨ New features

- The Mod list shows Chinese names provided by Chinese++ Pro; search matches both the Chinese and original names.
- Log bundles include frpc output and note each world's tunnel type, to help diagnose disconnects.

#### 🐞 Fixes

- Dedicated servers installed in a Steam library were mistaken for SteamCMD installs.
- SteamCMD updates stayed stuck after a 0x6 failure: the stuck manifest is now cleared before the next update, keeping downloaded progress.
- Mod configuration options translated by Chinese++ Pro were missing the original name and showed an empty version.
- After cleanup tools deleted temporary files, background tasks kept popping up "Failed to start embedded python interpreter!"; a banner now asks you to restart DSTCamp.

Thanks to @Lovedmo for fixing the SteamCMD issues (#3).

### 1.7.6

#### ✨ New features

- **Unsaved-change reminders and Discard changes**: the Mod and World Settings pages mark unsaved changes with a dot and a note, and gain "Discard changes"; "Apply" in a Mod's configuration is now written together with "Save Changes".
- **Clearer token messages**: registration conflicts are explained in plain words with action buttons; a save's own new token is added to the token pool on start, and you are prompted to add spare tokens when none are left.
- **Better direct-connect codes**: the copy notice appears next to the code, tooltips show the full code, and the code descriptions are rewritten; node pickers suggest choosing a node close to you and your friends.
- **WorldGate check is now a gentle notice** instead of a dialog that blocks starting.
- **Preset buttons moved** to the bottom left; "Apply Preset" is renamed "Load Preset".
- **The Mod page's "Custom" filter is renamed "Local Mods"**.
- **World settings verified for new Mod versions**: Island Adventures Core 1.0.80, Shipwrecked 1.0.63, Beneath the World Below 0.4.16.6, three-in-one 1.2.8.

#### 🐞 Fixes

- With Island Adventures or the three-in-one Mod enabled, starting wrongly warned that some worlds could only be entered through WorldGate.
- Turning off a Mod made the "Disable client mods" row jump to the top of the list.
- Window ornaments appeared before the main window when opening.
- In the English UI, "Set" and "cip.cc" ran together in the public network notice.

### 1.7.5

#### ✨ New features

- **World presets**: the World Settings page gains "Save as Preset" and "Apply Preset", and the world tab of the create-save wizard gains "Apply World Preset" and "Save as World Preset", shared with the custom presets on the game's world creation screen (Chinese names show up in the game too).
- **Clearer LuaJIT install result**: after a successful install, the log ends with a prominent "Installed" message and when it takes effect, and focus moves to the confirm button.
- **Old vs. new tokens explained**: the global token window explains that old tokens can be used by several saves at once, while a new token works for one save at a time and must be released by Klei after an abnormal exit.

#### 🐞 Fixes

- Installing the acceleration patch failed with "complete Workshop companion Mod injector files not found" (now supports the new Workshop layout of companion Mod 3.3.x).
- The VC++ runtime needed by the patch could only be downloaded as 14.44 while 14.51 or later is required, so it still reported the runtime missing after installing (now downloaded from Microsoft's latest-version link; the mirror link is updated to 14.51 as well).
- The first runtime download failed with "No such file or directory", and when DSTCamp was started from PowerShell 7 the runtime's digital signature was wrongly reported as missing.

### 1.7.4

#### ✨ New features

- **Choose remote ports for mappings**: when enabling Sakura or Lolia (login) mapping, each world can get a remote port (blank = assigned automatically); re-enabling with the same port keeps the direct-connect code unchanged. The disable-mapping confirmation lists the current remote ports and explains that simply stopping the server does not require disabling mapping.
- **Download size in the update prompt**: shows the patch size (with the full package size) when an incremental patch applies, otherwise the full size; if the update is already downloaded in the background, it says it can be installed right away.
- **World settings kept up to date**: Caves gains the game's new "Hound Batilisks" and "Rock Masters" settings; Beneath the World Below is updated for 0.4.16.5; the World Settings page warns when a Mod's version differs from the one DSTCamp was verified against.

#### 🐞 Fixes

- If one world failed while enabling Sakura or Lolia mapping, mapping was left half-enabled (new tunnels are now removed and the original ports restored).

### 1.7.3

#### ✨ New features

- **Disable client mods**: the Mod list of dedicated-server saves gains a "Disable client mods" row (with its own icon) that toggles like any other Mod; "Save Changes" writes it to all worlds, and "Apply to Current Shard Only" writes only the current one. After the next start, joining players' local client mods are temporarily disabled. It is hidden for local saves and on the client mods tab.

### 1.7.2

> When auto-updating from 1.7.1 or earlier, the replacement script from the old version is still used, so occasionally clicking "Restart" does not start the new version or replace the program: just reopen DSTCamp and update again (the downloaded file is reused), or download the full package from the cloud drive and install it via "About → Manual Update → Import from File".

#### ✨ New features

- **Smaller installer**: the bundled frpc, frps and SakuraFrp frpc are now xz-compressed (about 7 MB smaller); the unpacked files are byte-for-byte identical.
- **Smaller installer**: three oversized recommended-Mod icons are scaled down to 256 px (about 2.7 MB smaller) and still look sharp on high-DPI screens.
- **Smaller installer**: frps (Linux amd64/arm64), the SakuraFrp frpc and the VC++ 2013 runtime installer are no longer bundled (about 21 MB smaller) and are downloaded on first use (VC++ from Microsoft, the rest from the tools release on Gitee/GitHub, verified against built-in SHA-256 hashes); SakuraFrp asks before downloading its client on first use and continues automatically; one-click frp deployment downloads frps automatically and lets the server download it itself if that fails.
- **Smaller installer**: the frpc used by self-hosted nodes and Lolia is no longer bundled (about 4.7 MB smaller); it is downloaded in the background when a server starts or a mapping is enabled and then started automatically, without any dialog; the status row shows "Downloading client", and on failure "Download Client" retries; a copy unpacked by an older version is reused, so upgrading needs no new download.
- **Cloud drive fallback for tool downloads**: when a download fails, DSTCamp offers to open the tools package on Lanzou (the password is copied automatically); import it via "About → Manual Update → Import from File".
- **Faster, more reliable auto-update**: new versions are pre-downloaded in the background (not when "Update reminders" is off), so "Update now" is usually instant; if the main source fails the other one is used (Gitee ↔ GitHub); interrupted downloads resume after a restart.
- **Incremental updates**: future versions ship a binary patch for each of the last few versions, so auto-update downloads only the patch and rebuilds the new version locally (measured: 6.9 MB patch for 1.6.0→1.7.1 versus an 89 MB full package), verified against the new version's SHA-256; if a patch does not apply, the full package is downloaded instead.
- **Offline update packages**: "About → Manual Update" adds "Import from File", which verifies and installs a full package, patch package or tools package downloaded from a cloud drive, with no manual file replacement; failed auto-updates suggest the offline package. The update manifest is now signed by the publisher, and only validly signed versions are installed.
- **Automatic runtime install for LuaJIT**: installing the LuaJIT patch now checks for the VC++ 2015-2022 x64 runtime; if it is missing or too old, DSTCamp offers to download it from Microsoft (verifying Microsoft's digital signature), installs it, and continues installing the patch; a cloud drive is offered if the download fails.
- **A way out when frpc is blocked**: when security software quarantines or blocks the frpc of self-hosted nodes or Lolia, the status row says "Blocked by security software" and the button becomes "Resolve Block", which opens the Windows Defender exclusions window and restarts frpc after it closes.
- **VC++ 2013 runtime update**: the x86 installer used by "Install runtime" is now Microsoft's current 12.0.40664, including later security fixes.

#### 🐞 Fixes

- After clicking "Restart" for an auto-update, the new version did not start and the program was not replaced.

### 1.7.1

#### ✨ New features

- **Manage Worlds**: "Manage Worlds" on the World page edits each world's WorldGate name, hidden flag, and player cap, renames world folders, and deletes non-master worlds in dedicated-server saves; a backup is made before every change.
- **Faster Mod page**: the Mod cache is warmed up in the background after launch, so 211 Mods appear in about 0.2 s (was about 1.6 s) and switching to the Mod page no longer stutters; without the VC++ runtime only icons are skipped.
- **Smarter backups**: 20 backups are kept by default; scheduled backups are skipped when the save has not changed; manual, pre-restore, and pre-Manage-Worlds backups are marked "Keep" and never deleted automatically.
- **WorldGate reminders**: adding a world says WorldGate will be enabled for all worlds; starting is blocked when extra Forest/Caves worlds exist but WorldGate is turned off.
- **V1/V2 tags in exported Mod images**: each card shows a V1/V2 tag after the version; exports from the console use the folder the server actually loaded.
- **SteamCMD entry moved**: now under "Settings → Choose Steam Client...", so players hosting locally no longer see SteamCMD options; without a Steam client (e.g. on a cloud server) a banner suggests SteamCMD.
- **UI and wording**: the "Two-way sync of mod default configs with the game" switch moves into the Global Default Configs window; the Settings menu is reordered; the "Choose Server Program" explanation is friendlier for newcomers; WorldGate in the recommended Mods gets a new icon and description.

#### 🐞 Fixes

- After adding a world, Mod worlds such as Shipwrecked and Volcano failed to generate (`TaskSet has no data`).
- Clicking "Apply" in a Mod's configuration cleared WorldGate's world names, hidden flags, and player caps.
- After restoring a backup, world folders added or renamed after that backup were left behind as extra worlds.
- After changing a local Mod's modinfo, options, or icon, refreshing the Mod page still showed the old content.

### 1.7.0

#### ✨ New features

- **SteamCMD channel**: the Local Server page's "Steam channel" switches between the Steam client and the bundled SteamCMD; SteamCMD can install and update the dedicated server and download, update, and clean up Workshop Mods, with Download by ID, a Mod update check before starting, and Steam account login (only the username is stored).
- **Add worlds to existing saves**: "Add World" on the World Settings page (dedicated-server saves only) backs up the save first and wires in WorldGate automatically; WorldGate is added to the recommended Mods.
- **Faster "Update Mods" window**: opens in about 0.35 s, search and filters are near-instant, and the first update-status check is faster.
- **More accurate Mod icon runtime check**: when it is broken, the banner names the faulty file, and clicking it installs or repairs the runtime.
- **UI details**: start buttons are disabled with a reason when no server program is found; the "Account" dropdown has a tooltip; long paths in dialogs wrap; the text outline over background images fades in only when needed.

#### 🐞 Fixes

- Vanilla Forest/Caves worlds added in the create-save wizard failed to generate (`Must specify the task set for a level!`).
- With group-pause Mods or pause-when-empty turned off, the master world stayed "not ready" after it had started.
- A broken Mod icon runtime caused repeated system error dialogs (0xc000007b).
- When creating a save, single-world saves were wrongly reported as having port conflicts, and invalid ports skipped the conflict check.
- The "Update Mods" window showed "file missing" Mods that could not be selected.
- Direct-connect code tooltips disappeared; old 16-character Sakura access keys could not be entered; the "all loaded" Mod count left out the LuaJIT companion Mod.

### 1.6.5

#### ✨ New features

- **Refreshed themes and window ornaments**: new Sky theme; Mint is renamed Nature, and Twilight is renamed Starry Night with a deeper main color; Sakura, Campfire, Nature, Sky, and Starry Night gain theme-matched window ornaments (blossoms, autumn leaves and a campfire, a nest in the grass, clouds and birds, a moonlit night sky), off by default and enabled from "Theme → Window Ornaments"; Theme menu items are now aligned.
- **Text adapts to custom backgrounds**: when the background is dark, dark text across the window switches to light text while the image itself is unchanged; clicking the opacity slider jumps straight to that position.
- **Edit server settings for local saves**: server name, description, password, max players (1–6), and PVP can be changed and are written where the game actually reads them when starting; if the game is open you are asked to return to its start screen first, and saving is blocked while the save is running.
- **Small-window and low-resolution layouts**: when the window gets short or narrow, the Local Server, Server Config, and tunnel pages switch to compact layouts or scroll instead of squashing or overlapping controls; room settings fit on one screen at 1280×720.
- **Faster Mod list loading and update checks**: parsing results are cached on disk, and checking hundreds of Mods for updates takes about one network round trip; "Update All" in the update dialog becomes "Quick Update", updating only Mods that need it and showing the count.
- **Sakura node picker**: nodes are grouped into Mainland China and Overseas/HK/Macau/Taiwan, showing live load, public-game support, and high-load markers.

#### 🐞 Fixes

- Auto-update always failed when a `DSTCamp.exe` already existed in the program folder, and a failed update silently fell back to the old version without explaining why (it now rolls back and shows the reason).
- Auto-update downloaded a new version again even if it had already been downloaded but not restarted (it is now reused when its size and SHA-256 match).
- Deleting a save left its tunnel mappings running and remote tunnels behind (they are now stopped and deleted); a new save with no mapping was reported as already mapped another way; mapping conflict messages now name the methods already used by the current save.
- Double-clicking a downloaded EXE did nothing (the download block is now cleared on startup, and the README explains it).
- Empty read-only server settings were left blank; they now show "Not generated yet" or "Not set".
- On the World Settings page, the window height stopped shrinking after the window was made narrower.
- The repository is renamed DSTCamp, with GitHub/Gitee links and the update check updated accordingly.

### 1.6.4

#### ✨ New features

- **Automatic V1 Mod folder repair**: when a V1 folder contains extra files, they are cleaned up before the server starts, with a notice and a log entry; the Workshop update dialog gains a "V1 folder has extra files" status.
- **Console banner improvements**: the Mod load failure banner shows Mod names and opens a failure list with icons, where each Mod's folder can be opened; when all Mods load, clicking the banner exports an image of the Mods the server actually loaded; crash and startup diagnostics support the English UI.
- **Recommended Mods dialog uses icon cards**: icons are sharp at any display scaling, and descriptions support English.
- **Leaner Mod update log**: each Mod shows a single "start checking" line with its name instead of repeating with download progress.

#### 🐞 Fixes

- V1 Mod folders with extra files failed to load or were skipped during deployment, and Mods re-uploaded as V2 with an old package left inside were treated as V1 (V1/V2 is now determined by the install size in Steam's manifest); temporary files were left in the Workshop folder when a V1 download failed.
- When a world that had reported a token conflict later exited, the banner did not show the actual exit reason.
- Clicking "Set Global Tokens" while creating a save did nothing and raised an error.
- Shift+Enter in log search still jumped to the next match.

### 1.6.3

#### ✨ New features

- **Multiple accounts**: all game accounts on this PC are detected and their local saves scanned; the account logged in to Steam is used by default (marked with a green dot in the dropdown). You can switch accounts in the save bar, and local saves, the status bar, the create-save wizard's nickname, and Mod default config sync all follow the current account.
- **Mods subscribed by other accounts**: the subscriber is shown and they can be force-cleaned (Steam is closed and restarted automatically; batch supported); the update window gains an account filter.
- **Editable local saves**: world settings and Mods can be changed and saved even while the game is open; saving is blocked if the save may be running, otherwise you are reminded to return to the game's "Logging in..." screen before entering the save.
- **Editable world generation settings for server saves**: after saving, you are reminded that the world must be reset for them to apply.
- **Full LuaJIT patch uninstall**: removes the copy and leftovers and disables the companion Mod; also works when the patch is already turned off.
- **UI tweaks**: the "Switch Program" window is now a single-select table that applies on Save; world console tabs sit flush on the log box, with the close badge in the top-right corner.

#### 🐞 Fixes

- Mods subscribed by other Steam accounts were deleted as leftovers and then downloaded again by Steam.

### 1.6.2

#### ✨ New features

- **Global Mod defaults**: the Mod page's former "View Local Mods" button is now "Global Default Configs". Its window matches the global Mod configuration in the game's main menu and syncs with it both ways (when both sides changed, the newer one wins and the overwritten game file is backed up first; while the game is running, writes wait until it closes; sync can be turned off in the Settings menu). In the window you can search, filter by configured/unconfigured, edit (including client-only options), restore a Mod's defaults, sync now, and see a result summary and sync log. Mods newly enabled in a save without a configuration get the defaults automatically, and a save's Mod configuration dialog can "Use default config" manually; changing a save's configuration does not change the defaults.
- **"Client Mods" filter on the Mod page**: placed after "Custom", and "All" now lists client mods too; filter buttons are sized to their text.
- **Editable Mods for Steam local saves**: reads and writes Master/save/shardindex, which the game actually uses, and also writes each shard's modoverrides.lua on save; saving is refused while the game client is running, with a prompt to exit the game first (WeGame local saves stay read-only).
- **Three-in-one mod support**: its world settings are supported; world creation recognizes the Shipwrecked, Volcano, and Porkland worlds it provides; the create-save wizard can apply the five-shard layout in one click (fixed shard IDs, no volcano island in Shipwrecked); enabling it together with the original Island Adventures or Above the Clouds Mods shows a warning and blocks creation.
- **Tropical Adventures | Ship of Theseus world settings**: supports Mod-defined groups, per-item icons, and value labels.
- **Editable world generation options in the create-save wizard**: numeric values are written as Lua numbers; Mod options registered without a value list stay read-only.
- **Use an idle token right after a crash**: when auto-restarting after a crash, if the original token is still waiting for Klei to release it and the pool has an idle token, that token is used and the server goes online right away; the replaced token becomes available again once its wait expires. "Wait before switching" now defaults to 0 minutes (0–110 allowed; raise it or turn off "Use an idle token after a crash" to save tokens). When starting manually with an unreleased original token and an idle token available, the default button is now "Use Another Token".
- **Auto-restart only restarts the crashed world**: when the overworld crashes, the caves keep running — the game pauses them and reconnects automatically, then syncs once the overworld is back, so the save stays consistent; if the caves crash while the overworld is also down, the overworld is started with them.
- **Release notes in the update prompt**: when a new version is found, the update dialog shows its release notes, styled to match the theme and font size setting; the dialog is wider accordingly.

#### 🐞 Fixes

- Saving world settings wrote booleans and numbers as strings (e.g. true became "True"), breaking Mods' option checks.
- When several Mods registered the same world setting, the one shown was not the one the game actually uses (the game keeps the first registered, by load order).
- New Porkland worlds lacked a complete level definition, so world generation failed and the server could not start.
- With only the overworld running, crash auto-restart also started the caves that had not been running.

### 1.6.1

#### ✨ New features

- **Multi-column Mod list**: the Mod lists on the Mod page and in the create-save wizard switch between 1, 2, and 3 columns (one shared, remembered setting); multi-column view is compact, with the switch and Configure button on the right of each cell.
- **New version replaces the old one**: opening a new version while an old one is still running closes the old one and starts the new one; if the old version is running dedicated servers, it asks first, then saves and stops them before exiting, leaving no server processes behind.
- **No background throttling for servers**: after a dedicated server starts, Windows power throttling is turned off for it and its priority is raised above normal, so it is no longer slowed down while DSTCamp is in the background.
- **Bundled Server LuaJIT uses the author's method**: Winmm.dll is placed directly in the game's bin64 and shared with the client, and a LuaJIT installed by the author's script is recognized; uninstalling deletes that file (the client's LuaJIT goes with it, as the confirmation explains); while the file is in use by the game or a server, the buttons are disabled with a reason.
- **More reliable direct-connect codes**: when the public or tunnel code fails or times out, it retries after 5/15/30/60 s with a countdown, and once retries run out you can click the row to retry; codes refresh when the master world becomes ready; Lolia and self-hosted mappings read local settings directly instead of being slowed by the Sakura API, and Sakura API errors show "Failed to fetch" instead of "Not mapped".
- The "Game client" server program option is renamed "Bundled Server".

#### 🐞 Fixes

- After closing to the tray, launching the app again made the window appear only on the taskbar; it could not be restored, clicked, or closed.

### 1.6.0

#### ✨ New features

- **Lolia mapping** (new tunneling sub-tab): after OAuth sign-in it shows account traffic, bandwidth limit (Mbps), and tunnel usage, and warns early when available traffic is 0 so you can check in; pick a node to create a UDP tunnel per world — worlds may sit on different nodes, each with its own frpc — and tunnels are deleted when mapping is turned off; nodes are grouped by region with traffic multiplier and high-load labels; when frpc exits, the server's failure reason is shown; if the built-in sign-in app stops working, a guide lets you use your own client_id.
- **Card-style node picker**: shared by Sakura and Lolia, with cards that grow to fit their content; the Sakura account area now matches Lolia.
- **Host with the game client**: without the dedicated-server tool installed, worlds can run on the server program bundled with the game client, with LuaJIT and Mod updates still available. The local-server page gains "Server program" (Auto / Game client / Dedicated server) and "Program location"; the Mod page's Mod location and LuaJIT status follow the current program, and "Mod sync" is disabled with an explanation in game-client mode. While a world is running, switching programs, changing the path, and verifying files are disabled, and disabled buttons explain why on hover.
- **Global font size levels** (font settings): Small / Standard / Large / Extra Large; direct-connect columns, the Start All button, and the save-type drop-down adapt to the size; the font engine is chosen per font style for crisper pixel and KN Maiyuan text (takes effect after restarting when the style changes).
- **Export Mod list image** (Mod page, next to the enabled-Mod count): a light themed banner with info tags, version badges, author and ID, and numbered corner badges; preview, save, or copy it.
- **Mod config dialog**: search options by title or comment; option descriptions now appear per item on hover in the opened list; opening the config no longer shows a loading popup, just a busy cursor.
- **Global token pool**: auto-restart after a crash reuses the original token and keeps the server running to retry on registration conflicts, with release progress in the banner; new "switch token on timeout" toggle and wait time before switching (20–110 minutes, default 30); crashes before a successful registration no longer hold a token, and expired wait marks are cleared automatically; a manual start asks first when the original token has not been released; the token pool dialog uses sectioned cards.
- **Create server save**: the new save is selected automatically and you are asked whether to start the world now; the default folder name is the first free Cluster_N; the "Create server save" button moved to the left of "Refresh".
- **World console**: rounded tabs with a running-status dot before the name and a close badge in the corner replacing the bottom "Close window" button; the log search box keeps search history.
- 19 official character portraits now ship with the app and are preferred in the save browser; unused world-setting icons were removed, shrinking the package by about 2 MB.
- Tooltips use a light-yellow background and appear after 0.1 s on hover (0.7 s for the Mod list lock switch); larger "Configure" text in the Mod list; "Ready" in direct-connect codes is green and a world's "Stopping" is red; when picking users from a save, the "Only users of the current save" switch is hidden if there are no candidates.

#### 🐞 Fixes

- With a dark system theme, log areas in dialogs such as the LuaJIT update and tooltips on drop-down list items had a black background.
- The LuaJIT install confirmation lacked the "Download VC++ 2023" link; the LuaJIT buttons were re-enabled while installing.
- Parsing crashed when a save's cluster.ini was GBK-encoded.
- The Mod page kept showing old versions after refreshing; the Mod tab of the create-save wizard stayed on "Checking version".
- Drop-down options in the Mod config dialog showed stray alignment spaces, and options with identical text could go missing.
- Switching to the tunneling tab lagged about 1 s while Lolia or self-hosted mapping was on.
- Read-only fields in the world settings (server.ini) of the server config squeezed the column, pushing labels and values to the right as the window widened.
- When a running world exited abnormally with no identifiable cause, the diagnosis was titled "Server failed to start"; it now reads "Server exited unexpectedly".
- The public direct-connect status text was cut off.
- The first character of labels and drop-downs was clipped with the pixel and KN Maiyuan fonts; KN Maiyuan strokes had uneven weight; menus did not follow the font size after a restart.

### 1.5.1

#### ✨ New features

- **Check for missing Mods before launch**: when a save enables Mods that are not on this computer (usually not subscribed, common with saves copied from elsewhere), starting the dedicated server is paused and the Mods are listed. Otherwise the server would skip them, and once the save is saved, items, creatures and structures that depend on them could be lost for good. Choose "Subscribe & Download" (subscribes with the current Steam account and waits for the downloads; the Mod page refreshes afterwards), "Start Anyway", or cancel.
- **Guided update when the server is out of date**: when a launch is blocked by a pending update, the dialog offers "Update now"; a red "Update available" appears after the dedicated-server path, with remote/local build numbers on hover.
- **Outdated LuaJIT copies update automatically**: starting, starting all, and restarting no longer ask for confirmation; launching continues once the update succeeds, and failures are explained in the progress window.
- **Create server save window**: clicking the main window while it is open now flashes its title bar and border, like other dialogs; the window remembers the size you last set.

#### 🐞 Fixes

- Mods removed with leftover cleanup were downloaded again by Steam when joining another server. Cleanup now checks Steam's download records and, after confirmation, closes Steam, clears the records, and restarts Steam.
- Unsubscribed legacy (V1) Mods were listed as cleanable but always failed to clean; batch-cleanup failures are now grouped by reason.
- V1/V2 badges in the Mod update window were unstyled and flooded the log with stylesheet parse warnings.
- "Update via Steam" showed no window after clicking, and exiting during an update hung the app.
- "Update via Steam" did not actually update (Steam ignored the request when the server was already installed).
- Drop-down lists extending outside their window were missing their background (e.g. the rollback-days list looked cut off).
- Drop-down lists briefly flashed a default background when opening.
- With a TUN-mode proxy on, the LAN direct-connect code showed a 198.18.x virtual address.
- The public direct-connect code reported the proxy's exit IP; a TUN proxy is now flagged as "Proxy?" with directions for a direct connection.

### 1.5.0

#### 🖥️ New interface

- Rebuilt with Qt (PySide6) with every existing feature kept; visuals, dialogs, font sizes, and themes are unified, and details such as copy toasts and drop-down lists were reworked.
- High-DPI aware: the default window fits the screen work area, the last window size is remembered, large dialogs no longer overflow the screen, and the window cannot be dragged off the desktop.

#### ✨ New features

- **Auto-restart on crash** (Local server page, per save): worlds that crash after starting are restarted automatically. Another usable token from the pool is used when available; otherwise the original token is retried after 5/10/15/30 minutes until Klei releases it, for up to 2 hours. It stops after 3 crashes within 30 minutes. No modal dialogs are shown; progress appears in a banner and tray notifications, and every result is logged to `data/auto_restart/auto_restart.log`.
- **Token hold expires automatically**: after a master-world crash or registration conflict, the token's "waiting for release" mark clears itself after the waiting period instead of requiring a manual release in the token pool.
- **Lobby diagnostics identify connection types**: each player is listed as Steam P2P, WeGame P2P, FRP/local loopback, LAN, or direct IP; when everyone joined directly the result says acceleration was not used. P2P sessions resumed by reconnecting players are no longer missed.
- **"Pick from save" for administrators and blocklists**: a player registry shared across saves lets you add or remove several players in one dialog; the token owner is shown as a read-only entry.
- **Klei IDs and nicknames on the save page**, identified from server logs, including renames, reconnects, and first spawns; historical log parsing is cached.
- **Sharper player avatars**: official characters use the game's high-resolution crafting-menu avatars and Mod characters prefer their save-slot portraits; avatars are still shown when a Mod's scripts are encrypted or the Mod is disabled.
- **Delete saves** to the Windows Recycle Bin; the create-save wizard can remove any world and prompts when the master world is missing.
- **Stale dedicated-server Mod copies are cleaned up automatically** when they would shadow newer Workshop versions; Mod lists and the update window show V1/V2 badges.
- **Live frpc status**: refreshed every second with the exit code shown if frpc exits unexpectedly; running/deployed states for frpc, frps, and lobby acceleration are shown in green.
- Font settings now use font cards with a preview, and every label follows the selected style.
- Server-log search is fixed and always visible, with ↑ ↓ navigation.
- New saves default to LAN-only and offline modes off; the conflict prompt between those modes and port mapping is clearer.
- The Mod configuration page no longer flashes a loading window; Mods enabled in the save but not installed locally now explain where they come from.
- The close option "Minimize to taskbar" is now "Minimize to tray".

#### 🐞 Fixes

- An occasional "Failed to remove temporary directory" dialog when the single-file build exits.
- An error when closing the window during startup.
- Crashes caused by decoding process/port information on some systems.
- "Restart now" in cache-folder settings did not restart.
- Duplicate entries in the administrator list after refreshing.
- The Gitee update source was often rejected (HTTP 403) and fell back to GitHub; checking and downloading updates is now more reliable in mainland China.

### 1.4.0

- Unified the width of several progress/log dialogs (remote deploy, WireGuard deploy, SSH auth/connection check/port mapping, Mod update log) to 100, so long lines no longer wrap awkwardly.
- Added a "Notify on update" toggle, synced between the About dialog and the update window; enabled by default, it now pops the update prompt directly when a new version is detected.
- Hardened single-value Lua parsing: function-call expressions with leftover tokens and bare identifiers are now both rejected and fall back to the raw text, preventing Mod config defaults from being misread.
- Switched frpc/sakura-frpc to gzip-compressed distribution to reduce antivirus quarantines triggered on every launch; also fixed a source-mode regression where the client was misreported as missing.
- Added a timeout watchdog for public-IP and tunnel-mapping queries that shows "failed to fetch" instead of hanging; the polling loop also gained exception isolation so one failing step can no longer stall it permanently.
- The local-server tab's direct-connect info and the server-config tab now refresh promptly after saving server/world settings or toggling a tunnel mapping, without needing to switch saves manually.
- Fixed an intermittent crash (AttributeError) from clicking a tab very early during startup.
- Fixed blurry text on the world-settings tab of the create-save wizard.
- Added a save button next to the reset-world button in the master world console.
- Fixed a column-layout glitch on the room settings page on first cold-start entry.

### 1.3.9

- Trimmed the release down to a single-file EXE; the external-tools ZIP build is no longer produced or published. Existing ZIP-version users are unaffected — auto-update switches them to the embedded EXE automatically.
- Overhauled Windows Defender exclusion handling: detection now covers three targets and falls back to an admin-level check automatically when the result is unknown, and a series of bugs are fixed — crashes on wildcard targets, garbled output, CLIXML leaking into the UI, a blank path box, and modifications being misreported as failed.
- Unified the Mod loading indicator's wording and font size between the main window and the create-save sub-window, matching the "Configure" button and Workshop link's visual style.
- Added click-to-copy for Mod names on the Mod management tab, supported in both the main window and the create-save sub-window.
- The Lua parser now tolerates the KLEI header written by TheSim:SetPersistentString; world settings now show the specific exception when reading leveldataoverride.lua fails, easing remote troubleshooting.
- Fixed a layout imbalance under high-DPI scaling by converting pixel literals using the display's DPI consistently.
- Adjusted the settings menu: moved the Windows Security exclusions entry below Language, renamed the cache directory setting, and added a "clear cache" entry to the File menu.
- Rewrote auto-update cleanup to use a fixed installer filename and self-heal leftover update files; also cleaned up zombie `tools` directories left behind by legacy ZIP-version users after updating.

### 1.3.8

- Improved the Mod configuration dialog's loading feedback and response speed; fixed the main window still lagging after closing the config dialog.
- Bounded the growth of size-keyed image caches, lowered image memory use on the world-creation window, and cleaned up stale Mod folder cache entries.
- Fixed the KN Maiyuan Rounded font's width/size inflation and adjusted short buttons to a consistent four-character visual width.
- Fixed multi-line text clipping in transparent tooltips and the save-session hint; fixed leftover state after an auxiliary button was triggered by mistake.
- Relocated the token storage path and excluded the `reference` directory.

### 1.3.7

- Virtualized world-settings viewport rendering, raised the default visible row count, and unified the world-creation settings layout; inactive tabs release long images promptly.
- Added compatibility with the "Deep Down" and "Never Compromise" Mods: vanilla settings patches, linked settings, and offline ports.
- Adapted the LuaJIT patch injection layout for the new version.
- Improved auto-update naming and progress display.
- Adjusted the Mod-enabled-count position in the status bar and relaxed admin-list user-ID validation.

### 1.3.6

- Virtualized the Mod list by visible viewport to reduce widget and image usage with large Mod libraries.
- Improved Mod icon caching and reclaimed inactive page images more promptly.
- Reduced custom-background memory usage and fixed shared-background scroll-region synchronization.
- Released long world-setting images when their tabs are inactive to limit accumulated memory use.
- Fixed the local-server console polling initialization race.
- Skipped slow tunneling initialization when unconfigured and prioritized `cip.cc` for public-IP lookup with fallbacks.

### 1.3.5

- Added Mihomo TUN/WireGuard lobby acceleration, dual download sources, route diagnostics, and public-IP fallback checks.
- Added Windows Defender exclusion management and network-state Mod recommendations.
- Fixed LAN port conflicts, command-triggered shutdown reporting, connection readiness, and active token-conflict detection.
- Added SakuraFrp client recovery guidance and refined self-hosted node status and masked-address presentation.
- Improved high-DPI configuration layouts, world settings sizing, console command history, and address visibility controls.
- Strengthened test isolation, resource boundaries, ZIP allowlist checks, and release checksum validation.

</details>

## License

[MIT](LICENSE)

Bundled fonts are distributed under their own licenses: Fusion Pixel Font and KN Maiyuan are both licensed under the SIL Open Font License 1.1; see `tools/fonts/` for the license files.
