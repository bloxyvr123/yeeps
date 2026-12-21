# Shared project guide for Claude Code and Codex

## Start here

Read this guide, `README.md` and `docs/STATUS.md`. An ignored local `HANDOFF.md`
may describe an existing deployment; it is optional for fresh clones and stays
private. Its historical permissions do not authorize new live changes. Inspect
the current working tree and services; preserve unrelated work and existing data.

This early-stage kit (**TrassEngine**) is tuned for **2.32.0-buddy** and also
patches other Yeeps APKs (see "Any APK" below). Help hosts in plain language and
run authorized setup for them. Ask only for information unavailable locally,
such as their own Photon IDs. Windows is supported: use `python`, quote paths
with spaces and adapt virtualenv paths. No personal plugins or paths are required.

## The wizard

`TrassEngine.bat` / `trassengine.sh` create `server/.venv`, install
`server/requirements.txt` and `tools/requirements-buddy-apk.txt`, and run
`tools/wizard.py`: start the server (portable MongoDB and a cloudflared tunnel
on request), build an APK from any supported APK, smoke-test, install the
compact world, open the control panel, install with adb. `tools/deps.py`
finds or downloads Java, build-tools 35+, MongoDB, cloudflared and adb into the
ignored `tools/.deps/`, verifying publisher checksums. Answers are remembered in
the ignored `tools/.wizard.json`. Prefer the wizard for hosts; the steps below
are the same operations done by hand.

`server/run.py` (used by `start.bat`/`start.sh`) creates `.env`, starts the
portable `mongod` when `MONGO_URI` is local and nothing answers (data in
`server/data/db`), opens a quick tunnel with `--tunnel` (address saved to
`server/tunnel_url.txt`) and runs uvicorn.

## Any APK

`tools/build_any_apk.py` inspects an APK (`tools/apk_generic.py`) and routes it:
`kit131` (libblazeconfig.so) to `configure_apk.py`; `live79` (exact native
hash) to `configure_buddy_apk.py`; `blaze` (another Blaze mod that still has
`kSelfBase` and related symbols) to a symbol-based repoint of the server and
Photon strings into a new 16 KB-aligned segment, with the author's optional
remote-feed/log installers turned off; `stock` (no mod library, experimental)
to an il2cpp `global-metadata.dat` literal rewrite (v24-31 and Unity 6 v39,
AWS URLs to `<server>/xxxxxxxxxxxxxxxxxx`) plus Photon ids. `locate_metadata`
finds a moved table, undoes a repeating 1-8 byte XOR (re-applied on output),
and runs `tools/metadata_decrypt.py` (host-supplied, from an Animal Company
tool) for the Unity 6 xorshift + S-box scheme; that table is written back
unscrambled, as that tool does, which relies on the game's loader accepting a
plain table (unverified for Yeeps). Photon settings are found by
asset name and parsed by PUN 2 field order, not by fixed path IDs. Refuse
already-patched APKs, bundles (offer the APKEditor merge) and OBB-split APKs.
Never guess native offsets: the OVR sideload fix exists only for live79. The
builder writes `<apk>.json` with the version and profile; the wizard sets
`CLIENT_PROFILE`, `DB_NAME` and `REQUIRED_CLIENT_VERSION` (`auto` for blaze and
stock kinds: served versions follow what headsets report) to match.

## Community worlds, phone app, map copying

- `services/community_worlds.py`: a world is a `room_maps` document
  (`versionKey c_<NAME>`, upper case, plus `cw_name`) carrying the G2_RoomMap
  `cw_*` attributes, and one `rooms` document per room. Blocks save through the
  normal map path; `handlers/maps._may_save` lets the admin, `cw_staffAccountIDs`,
  MOD_STAFF/MAP_EDIT_ROLES, everyone when `cw_permissions` is non-zero, and
  everyone under UNLOCK_ALL_MODES save. `COMMUNITY_WORLDS=open|host|off`.
  New worlds use the private-world layout without the roomKey-less doorway node
  (2.x rejects a cw room map containing one, per the Blaze server). Unverified
  on a headset.
- `services/mobile.py`: `/mobileLinkAccount` (name + 4-digit code, single use,
  5 tries then 15 minutes) and `/mobileLogIntoAccount` (hashed mobile
  passwords, then `handle_login` with `_mobileVerified`). Dispatcher calls
  (`g2_mobileInvokeFunction`) carrying a valid `mobilePassword` skip headset-key
  checks. The account's code is served only in its own login response.
- `tools/grab_map.py`: reads the Cognito pool and API address from an original
  APK's metadata, signs in to the official backend with the host's own name and
  code, refuses any non-`fetch` function, signs Lambda calls with SigV4 (checked
  against botocore), and stores chunks as `<room>$map_<session>_save<n>`
  byte for byte, or filters through `services/map_import.py` when a map holds
  block keys outside `valid_mapobject_keys`. Only for the host's own account.

## Setup workflow

1. Check Python 3.11+, MongoDB availability and the intended database. Run
   `bash start.sh` or `start.bat`; these create the environment and `.env`.
   Edit `server/.env` for private settings. Defaults: `CLIENT_PROFILE=buddy232`,
   `DB_NAME=Yeeps232Buddy`, `REQUIRED_CLIENT_VERSION=2.32.0-buddy`. Keep the
   generated pepper stable. Do not reuse or reset a legacy database.
2. Confirm `/health`, then run `python tools/smoke_test.py <base-url>` using
   `server/.venv` (Windows: `server\.venv\Scripts\python.exe`). The smoke test
   creates a test account; explain that when checking an existing deployment.
3. For new hosts wanting public spaces, explicitly run
   `python tools/install_compact_world.py`. It backs up affected public records
   and verifies private data. Startup alone does not install these builds.
4. Configure the host's Photon Realtime/PUN and Voice apps. Realtime Custom
   Authentication needs a public HTTPS server URL ending in `/`; both apps need
   anonymous clients allowed. A LAN-only callback is not reachable by Photon.
5. Install `tools/requirements-buddy-apk.txt`, a JDK and Android Build-Tools 35.
   Run `tools/configure_buddy_apk.py` with a live79-compatible source APK,
   reachable host address and host's IDs. The APK file hash may differ after
   repacking or re-signing; preserve ZIP compression, 16KB alignment, signing,
   verification and the native-library compatibility check. Back up signing
   files privately.
6. When installation is requested, use `adb install -r` for Buddy. Keep original
   Yeeps installed. Do not clear app data or uninstall as routine troubleshooting;
   explain data consequences before any destructive change.
7. Report the reachable address and concrete checks performed. Walk the host
   through headset testing and identify untested behavior explicitly.

## Architecture and compatibility

- `server/main.py` strips backend/device/build prefixes and routes direct API,
  Lambda (`routers/lambda_router.py`) and DynamoDB (`services/dynamo_ops.py`)
  requests. `services/db.py` maps game tables to Mongo collections.
- `seed/load_world.py` inserts missing base data. Do not make startup destructive.
  `server/seed/buddy232/` separates pattern ownership from block validation.
  Preserve roles, filters, custom ownership and equipped cosmetics.
- Modern supplemental room properties are keyed by room ID. Keep numeric
  session fields numeric, exact map session/offset chains, SPAM v3 payloads,
  private-world return transitions and official-room save protections.
- `tools/buddy_apk.py` and `tools/buddy_ovr.py` patch only the inspected live79
  native library. A source APK with a different container or signature is
  allowed, but never guess offsets for another native build. Keep successful
  SDK response behavior and dispatch-slot sideload hooks. Never inject
  `client/native/`'s historical 1.31 library or reuse old offsets.
- Client IPs come from proxy headers only when the peer is local (cloudflared)
  or `TRUST_PROXY_HEADERS=1`; the rate limit counts real players behind a tunnel.
- `tools/configure_apk.py`, `add_picture_block.py` and `bake_disk.py` are legacy.
  Use Buddy's builder, `add_model_block.py` and `add_music_disc.py` for current
  content; see `tools/data/README.md` for inputs and attribution.
- No original production maps ship here. Import compatible, host-provided maps
  with `tools/import_map.py`, checking `--dry-run` first. Always work on full
  block lists, never a capped preview. Do not contact the official backend.
- `UNLOCK_ALL_MODES=1` broadly changes public save protections. Do not enable
  it as routine setup or to repair Wilds; use the flags in `docs/STATUS.md`.

## Players and moderation

The control panel at `/panel` (`routers/panel_router.py`, `static/panel.html`,
password `ADMIN_PASSWORD` in `.env`, `off` disables it) finds players, bans,
kicks, renames, sets roles, resets headset locks, switches room flags and
imports maps (`services/map_import.py`, shared with `tools/import_map.py`).
For anything else, find accounts by accountID or displayName and make
targeted, backed-up changes within the current request. Never copy personal
grants from an earlier deployment or grant every role to everyone.

`MOD_STAFF` controls moderation allowlists; bound-headset proof still applies.
`MOD_UNTAGGED_STAFF` is an explicit Buddy-only exception for approved untagged
clients, not a blanket bypass. `UNRESTRICTED_COSMETIC_ACCOUNTS` is account-scoped.
Keep allowlists in `.env`. Blaze items need the `blaze` role plus holder
membership. `cwAdmin`, `cwStaff`, `cwVIP` are room-context roles, not global roles.
Preserve saved maps and equipped cosmetics during grants.

## Verification

Install `tests/requirements.txt` in the virtualenv, then run:

```bash
python -m unittest discover -s tests -v
git -c core.whitespace=cr-at-eol diff --check
```

The suite uses an isolated Mongo test double. `BUDDY_SOURCE_APK` enables actual
source-APK checks; `BUDDY_CUSTOM_DATA` enables the generated Fumo tag/collider
check. Missing inputs cause skips; report them. Static checks do not prove
gameplay. After backend changes run the HTTP smoke test with real Mongo on an
appropriate test deployment. Preserve Windows batch CRLF. Use plain host-facing
text, US spelling and no emojis.

## Private data and publishing

Never dump `.env`, passwords, raw device/auth logs, `/k/<device-key>` URLs,
account allowlists or signing passwords. Inspect only necessary fields; redact
captures before sharing. Keep generated assets, backups, SDK/emulators and
evidence under ignored `build/`, and keep database data/logs ignored.

Before a push inspect changed/untracked files, the exact staged diff and tracked
files matching ignore rules. `.gitignore` does not untrack secrets or clean
history. Do not commit or push until requested. Public technical status belongs
in `docs/STATUS.md`; local handoffs and deployment identities stay ignored.
