# TrassEngine

Host your own Yeeps hide-and-seek private server on your PC, and turn a Yeeps
APK into one that plays on it. One double-click starts a wizard that does the
setup with you.

> Fan-made and early-stage: expect bugs. Not affiliated with Trass Games or
> Yeeps. Back up your database and signing key before updating.

## Quick start (Windows)

1. Install **Python 3.11 or newer** from https://www.python.org/downloads/ and
   tick **"Add python.exe to PATH"** in the installer.
2. Download this folder (green **Code** button, **Download ZIP**) and unzip it.
3. Double-click **`TrassEngine.bat`**. The first run installs what it needs
   (a few minutes). Then pick from the menu:

```text
  [1] Start my server
  [2] Build my APK (from any Yeeps APK)
  [3] Check my server
  [4] Install the public world (2.x)
  [5] Open the control panel
  [6] Install the APK on a headset (USB)
  [7] Copy maps from the official game
  [8] Show my server addresses
```

Linux and macOS: run `./trassengine.sh` instead.

The wizard downloads anything missing into `tools/.deps/` (only from the
official publishers, checksums verified): Java, Android build-tools, a private
MongoDB database, cloudflared for an internet address, and adb.

## What you need to bring

- **A Yeeps APK.** The wizard finds APKs in your Downloads folder.
- **Two free Photon apps** from https://dashboard.photonengine.com: one
  "Realtime" (PUN) app and one "Voice" app. The wizard asks for their App IDs.
  In the Realtime app's settings, add **Custom Authentication** with your
  server's https address ending in `/`, and allow anonymous clients in both apps.
- **A headset** with developer mode on, to install the APK (or use SideQuest).

## Which APKs work

The wizard looks inside the APK and picks the right patcher:

| APK | Result |
| --- | --- |
| Blaze 2.32.0 "live79" build | Fully supported: builds **Yeeps Buddy** (installs next to the real game) |
| Blaze 1.31 kit template | Fully supported |
| Other Blaze-modded builds | Supported: server address and Photon ids repointed by name; everything else the mod does is kept |
| Original Yeeps from Trass Games | **Experimental**: server addresses in the game code and Photon ids are repointed, but without a mod the game may stop at Meta's entitlement check |
| The Yeeps phone app | **Experimental**: repointed the same way; needs your https (tunnel) address |
| `.xapk` / `.apkm` bundles | Merged into one APK first (the wizard offers this) |
| APKs that need a separate `.obb` | Not supported: use a single-file APK |

Each build also sets `server/.env` to match the game version it made, so the
server speaks the right version. Your signing key is in `tools/.keys/`: back it
up privately, because updates must be signed with the same key.

## Players outside your Wi-Fi

In "Start my server", answer yes to the internet question. You get a free
`https://....trycloudflare.com` address (it changes on every restart; rebuild
the APK with the new one, or set up a named Cloudflare tunnel for a fixed
address). Photon's Custom Authentication also needs this https address.

## Community worlds

Community worlds live on your server. By default a player who types a new
world code in game creates that world and becomes its admin; the admin, the
builders they or you choose, and your staff can save in it. Set
`COMMUNITY_WORLDS=host` in `server/.env` to allow only worlds you make in the
control panel (or copy from the official game), or `off` to turn them off.

## The phone app

A phone APK built by the wizard signs in like the official app: the player
types their name and the 4-digit code their headset shows on your server. Each
code works once. Turn it off with `MOBILE_APP=0` in `server/.env`. The phone
app has not been tried yet; tell us how it goes.

## Copying maps from the official game

Menu option 7 (or `tools/grab_map.py`) signs in to the official Yeeps with your
own Meta username and the 4-digit code from your headset, then copies one room
into one of your rooms, or a whole community world, byte for byte. It only
reads from the official game. Copy only what you are allowed to, a few rooms at
a time. Blocks your game version doesn't have are left out so the room loads.

You can also paste YeepsMapLoader JSON into the control panel's Maps tab.

## The control panel

Open `http://127.0.0.1:8000/panel` (menu option 5). The password is
`ADMIN_PASSWORD` in `server/.env`, created on the first run. From there:

- find players, ban, unban, kick, rename, set roles (such as `blaze`) and
  reset a headset lock;
- switch room settings (Creative, No save, Mode locked, ...);
- create, lock, feature and delete community worlds and choose their builders;
- sign a player's phones out;
- import a map (YeepsMapLoader JSON) into a room, with a check before import.

## Doing it by hand

Everything the wizard does is a normal command you can run yourself:

```bash
bash start.sh                 # start the server (Windows: start.bat), add --tunnel for internet
python tools/build_any_apk.py --apk Yeeps.apk --inspect
python tools/build_any_apk.py --apk Yeeps.apk --server https://YOUR-HOST \
    --photon-app-id YOUR-REALTIME-ID --photon-voice-app-id YOUR-VOICE-ID
python tools/smoke_test.py http://127.0.0.1:8000
python tools/install_compact_world.py
python tools/import_map.py --room official_1 map.json --dry-run
python tools/grab_map.py --apk Yeeps.apk --user MyMetaName --code 1234 room --room c_CODE_sandbox --into official_1
```

Settings live in `server/.env` (explained in `server/.env.example`). Use a
separate database for each game version; the wizard does this for you.

## Help from Claude

This kit is made to be used with [Claude Code](https://claude.com/claude-code)
(or Codex). Open this folder in it and ask in plain words, for example "start my
server and build my APK", "my friends can't join", or "put this map in Starter
House". [CLAUDE.md](CLAUDE.md) tells the assistant how the kit works.

## Testing on the headset

Keep the server window open. Check login and spawning, room travel, private
worlds (place, save, relaunch), then a second player and voice. To share a
problem, capture logs (they contain personal data: redact before sharing):

```bash
adb logcat -d -v threadtime -s Unity BNMExplorer MYDBG AndroidRuntime > headset-log.txt
```

What has and hasn't been tested is in [docs/STATUS.md](docs/STATUS.md).

## For developers

```bash
python -m pip install -r tests/requirements.txt
python -m unittest discover -s tests -v
```

`BUDDY_SOURCE_APK` and `BUDDY_CUSTOM_DATA` enable the checks that need a real
APK. Read [docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md) before changing code;
custom blocks and music discs are in [tools/data/README.md](tools/data/README.md).

## Credits

Based on Blaze's Yeeps self-host kit and the Yeeps Buddy 2.32.0 kit. The
official sign-in flow, community-world details and map reading follow the Yeeps
Blaze sources (github.com/lilbob5hpv2/yeeps-blaze). Thanks to
**@Mixid** for the AWS API work. Community Discord: https://discord.gg/VhFmdAyXGk.
Third-party code keeps its own notices.
