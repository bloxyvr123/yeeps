#!/usr/bin/env python3
"""TrassEngine wizard: the whole host setup as a menu of plain questions.

Run it with TrassEngine.bat (Windows) or ./trassengine.sh (Linux/macOS), which
set up Python packages first. Answers you give (server address, Photon ids)
are remembered in tools/.wizard.json on this PC only.
"""
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SERVER = ROOT / "server"
STATE = HERE / ".wizard.json"
GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
WINDOWS = os.name == "nt"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(SERVER))


# ── Small helpers ────────────────────────────────────────────────────────────

def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    STATE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def ask(question: str, default: str = "") -> str:
    hint = f" [{default}]" if default else ""
    try:
        answer = input(f"{question}{hint}: ").strip().strip('"')
    except EOFError:
        answer = ""
    return answer or default


def yes(question: str, default: bool = True) -> bool:
    answer = ask(question + (" (Y/n)" if default else " (y/N)")).lower()
    return default if not answer else answer.startswith("y")


def title(text: str) -> None:
    print("\n" + "=" * 64 + f"\n {text}\n" + "=" * 64)


def env_values() -> dict:
    out = {}
    try:
        for line in (SERVER / ".env").read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def port() -> int:
    try:
        return int(env_values().get("PORT") or 8000)
    except ValueError:
        return 8000


def lan_ips() -> list:
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))          # no packet is sent
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for ai in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if not ai[4][0].startswith("127."):
                ips.add(ai[4][0])
    except OSError:
        pass
    return sorted(ips)


def health() -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port()}/health", timeout=5) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:            # 503: running, database down
        try:
            return json.load(e)
        except Exception:
            return {"status": "error"}
    except Exception:
        return None


def tunnel_url() -> str:
    try:
        return (SERVER / "tunnel_url.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def venv_python() -> str:
    cand = SERVER / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")
    return str(cand) if cand.exists() else sys.executable


# ── 1. Server ───────────────────────────────────────────────────────────────

def start_server() -> None:
    title("Start my server")
    import setup_env
    setup_env.main()
    values = env_values()
    uri = values.get("MONGO_URI", "mongodb://127.0.0.1:27017")
    if uri.startswith("mongodb://127.0.0.1") or uri.startswith("mongodb://localhost"):
        import deps
        hostport = uri.split("://", 1)[1].split("/", 1)[0]
        mport = int(hostport.split(":")[1]) if ":" in hostport else 27017
        try:
            socket.create_connection(("127.0.0.1", mport), timeout=1.5).close()
            print("A database is already running on this PC.")
        except OSError:
            if not deps.find_mongod():
                print("The server keeps its data in MongoDB, and none is running on this PC.")
                print("Choose: [1] download a private copy into tools/.deps (about 300 MB, recommended)")
                print("        [2] I have a MongoDB Atlas connection string")
                choice = ask("1 or 2", "1")
                if choice == "2":
                    atlas = ask("Paste your Atlas string (mongodb+srv://...)")
                    if atlas.startswith("mongodb"):
                        setup_env.set_value("MONGO_URI", atlas)
                else:
                    try:
                        deps.install_mongodb()
                    except Exception as e:
                        print(f"Could not download MongoDB: {e}")
                        return
    tunnel = False
    if health():
        print("Your server is already running.")
    else:
        tunnel = yes("Do players outside your Wi-Fi need to join? (adds a free https tunnel)", False)
        args = ["--tunnel"] if tunnel else []
        if tunnel:
            (SERVER / "tunnel_url.txt").unlink(missing_ok=True)
        if WINDOWS:
            subprocess.Popen(["cmd", "/c", "start", "TrassEngine server", str(ROOT / "start.bat"), *args])
            print("The server opened in its own window. Keep that window open while people play.")
        else:
            log = SERVER / "logs" / "server.log"
            log.parent.mkdir(exist_ok=True)
            subprocess.Popen(["bash", str(ROOT / "start.sh"), *args], stdout=log.open("a"),
                             stderr=subprocess.STDOUT, start_new_session=True)
            print(f"The server is starting in the background (output: {log}).")
        print("Waiting for it to answer", end="", flush=True)
        for _ in range(120):
            if health():
                break
            print(".", end="", flush=True)
            time.sleep(2)
        print()
    h = health()
    if not h:
        print("The server did not answer yet. Look at its window for the reason.")
        return
    if h.get("status") != "ok":
        print("The server runs, but it cannot reach its database. Check MONGO_URI in server/.env.")
        return
    show_addresses(wait_tunnel=tunnel)


def show_addresses(wait_tunnel: bool = False) -> None:
    values = env_values()
    p = port()
    print("\nYour server is running.")
    for ip in lan_ips():
        print(f"  Same Wi-Fi address:   http://{ip}:{p}")
    for _ in range(20 if wait_tunnel else 0):
        if tunnel_url():
            break
        time.sleep(1)
    if tunnel_url():
        print(f"  Internet address:     {tunnel_url()}   (changes when the server restarts)")
    pw = values.get("ADMIN_PASSWORD", "")
    if pw and pw.lower() != "off":
        print(f"  Control panel:        http://127.0.0.1:{p}/panel   password: {pw}")


# ── 2. APK ──────────────────────────────────────────────────────────────────

def apk_candidates() -> list:
    places = [Path.home() / "Downloads", Path.home() / "Desktop", ROOT, Path.cwd()]
    found = []
    for place in places:
        try:
            for p in place.iterdir():
                if p.suffix.lower() in (".apk", ".xapk", ".apkm", ".apks") and p.is_file():
                    if "-trass" in p.name:          # an APK this wizard built
                        continue
                    if "yeep" in p.name.lower() or p.stat().st_size > 100 << 20:
                        found.append(p)
        except OSError:
            continue
    return sorted(set(found), key=lambda p: p.stat().st_mtime, reverse=True)


def merge_bundle(path: Path) -> Path | None:
    """Split APK bundles (.xapk/.apkm/.apks) -> one APK, with REAndroid's APKEditor."""
    import deps
    print("This is a split-APK bundle. It can be merged into one APK with APKEditor (free, open source).")
    if not yes("Download APKEditor and merge it?"):
        return None
    java = deps.ensure("java", yes)
    jar = deps.DEPS / "APKEditor.jar"
    if not jar.exists():
        info = json.load(urllib.request.urlopen(urllib.request.Request(
            "https://api.github.com/repos/REAndroid/APKEditor/releases/latest",
            headers={"User-Agent": "TrassEngine-setup"}), timeout=60))
        url = next(a["browser_download_url"] for a in info["assets"] if a["name"].endswith(".jar"))
        deps._fetch(url, jar, "APKEditor")
    out = path.with_name(path.stem + "-merged.apk")
    subprocess.run([java, "-jar", str(jar), "m", "-i", str(path), "-o", str(out)], check=True)
    return out if out.exists() else None


def pick_apk(state: dict) -> Path | None:
    found = apk_candidates()
    if found:
        print("APKs found on this PC:")
        for i, p in enumerate(found[:9], 1):
            print(f"  [{i}] {p}  ({p.stat().st_size >> 20} MB)")
    answer = ask("Number from the list, or the full path of your Yeeps APK",
                 "1" if found else state.get("apk", ""))
    if answer.isdigit() and found and 1 <= int(answer) <= len(found):
        path = found[int(answer) - 1]
    else:
        path = Path(answer).expanduser()
    if not path.is_file():
        print(f"There is no file at {path}.")
        return None
    if path.suffix.lower() in (".xapk", ".apkm", ".apks"):
        return merge_bundle(path)
    return path


def ask_server(state: dict, allow_http: bool) -> str:
    p = port()
    options = []
    if tunnel_url():
        options.append((tunnel_url(), "internet (tunnel; changes when the server restarts)"))
    if allow_http:
        options += [(f"http://{ip}:{p}", "same Wi-Fi only") for ip in lan_ips()]
    if state.get("server") and state["server"] not in [o[0] for o in options]:
        options.insert(0, (state["server"], "used last time"))
    print("\nWhich address should headsets use to reach your server?")
    for i, (url, why) in enumerate(options, 1):
        print(f"  [{i}] {url}   ({why})")
    if not allow_http:
        print("  This APK needs an https:// address: start the server with the internet")
        print("  tunnel option, or use your own domain.")
    answer = ask("Number, or type an address", "1" if options else "")
    if answer.isdigit() and 1 <= int(answer) <= len(options):
        return options[int(answer) - 1][0]
    return answer.rstrip("/")


def ask_photon(state: dict) -> tuple:
    print("\nPhoton runs the multiplayer rooms and voice chat. You need two free apps of")
    print("your own at https://dashboard.photonengine.com : one 'Realtime' (PUN) app and")
    print("one 'Voice' app. Each has an App ID like 1a2b3c4d-....")
    print("In the Realtime app's Authentication settings, add Custom authentication with")
    print("your server's https address ending in / and allow anonymous clients.")
    while True:
        realtime = ask("Realtime (PUN) App ID", state.get("realtime", ""))
        voice = ask("Voice App ID", state.get("voice", ""))
        if GUID.match(realtime) and GUID.match(voice):
            if realtime.lower() == voice.lower():
                print("Those are the same id: the Voice app must be a separate app.")
                continue
            break
        print("An App ID looks like 1a2b3c4d-1111-2222-3333-444455556666. Try again.")
    region = ask("Photon region (us, eu, asia, ... or blank for automatic)", state.get("region", ""))
    return realtime, voice, region.lower()


def build_apk() -> None:
    title("Build my APK (from any Yeeps APK)")
    state = load_state()
    apk = pick_apk(state)
    if not apk:
        return
    try:
        import apk_generic as ag
    except ImportError as e:
        print(f"Python packages are missing ({e}). Run TrassEngine.bat / trassengine.sh again.")
        return
    print("\nLooking at the APK...")
    info = ag.inspect_apk(apk)
    print(ag.describe(info))
    blocked = info["kind"] in ("patched", "bundle", "unknown") or (info["kind"] == "stock" and info["problems"])
    if blocked:
        print("\nThis APK can't be patched. Use the original APK of a Blaze build or of the game.")
        return
    if info["kind"] == "stock" and info.get("platform") == "phone":
        print("\nThis is the Yeeps phone app. TrassEngine repoints it at your server (experimental).")
        print("It needs your server's https address (the internet tunnel). Players link it with the")
        print("4-digit code their headset shows on your server.")
        if not yes("Continue?"):
            return
    elif info["kind"] == "stock":
        print("\nThis is the original game without a mod. TrassEngine can repoint it, but it is")
        print("EXPERIMENTAL: the game may refuse to start after re-signing (Meta's entitlement")
        print("check), and headsets must uninstall the official Yeeps before installing it.")
        if not yes("Try anyway?", False):
            return
    allow_http = info["kind"] in ("kit131", "live79", "blaze")
    server = ask_server(state, allow_http)
    realtime, voice, region = ask_photon(state)
    state.update(apk=str(apk), server=server, realtime=realtime, voice=voice, region=region)
    save_state(state)
    import build_any_apk
    print("\nBuilding (a few minutes; the APK is big)...")
    try:
        summary = build_any_apk.build(str(apk), server, realtime, voice, region, ask=yes)
    except Exception as e:
        print(f"\nThe build stopped: {e}")
        return
    print(f"\nYour APK: {summary['apk']}")
    for w in summary.get("warnings", []):
        print(f"Warning: {w}")
    apply_server_profile(summary)
    state["last_apk"] = summary["apk"]
    save_state(state)
    print("\nBack up tools/.keys/ (your signing key) somewhere private: updates of this APK")
    print("must be signed with the same key.")
    if yes("Install it on a headset plugged in with USB now?", False):
        install_on_headset(summary["apk"])


def apply_server_profile(summary: dict) -> None:
    """Make server/.env match the APK just built."""
    import setup_env
    setup_env.main()
    values = env_values()
    version = summary["client_version"] if summary["kind"] in ("kit131", "live79") else "auto"
    profile = summary["client_profile"]
    changed = []
    if values.get("REQUIRED_CLIENT_VERSION") != version:
        setup_env.set_value("REQUIRED_CLIENT_VERSION", version)
        changed.append(f"REQUIRED_CLIENT_VERSION={version}")
    if values.get("CLIENT_PROFILE", "buddy232") != profile:
        setup_env.set_value("CLIENT_PROFILE", profile)
        db = "Yeeps131" if profile == "legacy" else "Yeeps232Buddy"
        setup_env.set_value("DB_NAME", db)
        changed += [f"CLIENT_PROFILE={profile}", f"DB_NAME={db} (a separate database for this game version)"]
    if changed:
        print("Updated server/.env for this APK: " + ", ".join(changed))
        if health():
            print("Restart the server (close its window and start it again) to use the new settings.")


def install_on_headset(apk: str | None = None) -> None:
    title("Install the APK on a headset")
    apk = apk or load_state().get("last_apk") or ask("Path of the APK to install")
    if not apk or not Path(apk).is_file():
        print("Build an APK first (menu option 2).")
        return
    import deps
    try:
        adb = deps.ensure("adb", yes)
    except Exception as e:
        print(e)
        return
    print("Plug the headset in with USB, put it on and allow USB debugging if it asks.")
    print("(Developer mode must be on for the headset, in the Meta Horizon phone app.)")
    out = subprocess.run([adb, "devices"], capture_output=True, text=True).stdout
    devices = [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]
    if not devices:
        print("No headset found. Check the cable and the USB debugging prompt inside the headset.")
        return
    print(f"Installing on {devices[0]} (a minute or two)...")
    r = subprocess.run([adb, "-s", devices[0], "install", "-r", apk], capture_output=True, text=True)
    print(r.stdout.strip() or r.stderr.strip())
    if "INSTALL_FAILED_UPDATE_INCOMPATIBLE" in (r.stdout + r.stderr):
        print("A copy signed with a different key is installed. Uninstalling it removes its local")
        print("settings on the headset (accounts live on your server and are kept).")
        pkg = json.loads(Path(apk + ".json").read_text()).get("package") if Path(apk + ".json").exists() else None
        if pkg and yes(f"Uninstall {pkg} from the headset and install again?", False):
            subprocess.run([adb, "-s", devices[0], "uninstall", pkg])
            r = subprocess.run([adb, "-s", devices[0], "install", apk], capture_output=True, text=True)
            print(r.stdout.strip() or r.stderr.strip())


# ── 3-5. Checks, world, panel ───────────────────────────────────────────────

def check_server() -> None:
    title("Check my server")
    if not health():
        print("The server is not running. Start it first (menu option 1).")
        return
    values = env_values()
    version = values.get("REQUIRED_CLIENT_VERSION") or "2.32.0-buddy"
    if version == "auto":
        version = "2.32.0-buddy"
    print("This logs in a test account (KitTester) and checks every kind of request.")
    subprocess.run([venv_python(), str(HERE / "smoke_test.py"), f"http://127.0.0.1:{port()}",
                    "--client-version", version])
    print("Photon rooms, voice and the headset itself still need a real test in the game.")


def install_world() -> None:
    title("Install the public world")
    if env_values().get("CLIENT_PROFILE", "buddy232") != "buddy232":
        print("The public world is for 2.x servers (CLIENT_PROFILE=buddy232).")
        return
    print("Adds Public Hub, Welcome, Playground and Wilds. Private worlds are not touched,")
    print("and a backup of the public rooms is written to build/backups/ first.")
    if yes("Install it?"):
        subprocess.run([venv_python(), str(HERE / "install_compact_world.py")], cwd=str(ROOT))


def open_panel() -> None:
    values = env_values()
    pw = values.get("ADMIN_PASSWORD", "")
    if not pw or pw.lower() == "off":
        print("The control panel is off (ADMIN_PASSWORD in server/.env).")
        return
    url = f"http://127.0.0.1:{port()}/panel"
    print(f"Control panel: {url}   password: {pw}")
    if not health():
        print("(Start the server first: menu option 1.)")
        return
    webbrowser.open(url)


def grab_maps() -> None:
    title("Copy maps from the official game")
    print("This signs in to the official Yeeps with YOUR account, only to read maps.")
    print("You need your Meta username and the 4-digit code your headset's real Yeeps")
    print("shows for the Yeeps phone app. Copy only what you are allowed to.")
    state = load_state()
    args = [venv_python(), str(HERE / "grab_map.py")]
    if not (state.get("official") or {}).get("pool"):
        apk = state.get("apk") or ""
        apk = ask("Path of an original Yeeps APK (to read the game's sign-in settings)", apk)
        if not Path(apk).is_file():
            print("There is no file there.")
            return
        args += ["--apk", apk]
    user = ask("Your Meta username", state.get("meta_user", ""))
    code = ask("The 4-digit code (make a fresh one in your headset)")
    if not user or not re.fullmatch(r"\d{4}", code):
        print("Both are needed: the username and exactly 4 digits.")
        return
    state["meta_user"] = user
    save_state(state)
    args += ["--user", user, "--code", code]
    print("\n  [1] One room (put it into one of your rooms)")
    print("  [2] A whole community world (players join it with its code)")
    print("  [3] Only list a world's rooms")
    choice = ask("Choose", "1")
    if choice == "2":
        world = ask("World key, like c_FREEBLOCKS")
        local = ask("Code for it on your server", world[2:] if world.startswith("c_") else "")
        args += ["world", "--world", world, "--as", local]
    elif choice == "3":
        args += ["rooms", "--world", ask("World key, like c_FREEBLOCKS")]
    else:
        room = ask("Official room key, like c_FREEBLOCKS_sandbox")
        into = ask("Your room to put it in (blank: same key)", "")
        args += ["room", "--room", room] + (["--into", into] if into else [])
    subprocess.run(args, cwd=str(ROOT))


MENU = [
    ("Start my server", start_server),
    ("Build my APK (from any Yeeps APK)", build_apk),
    ("Check my server", check_server),
    ("Install the public world (2.x)", install_world),
    ("Open the control panel", open_panel),
    ("Install the APK on a headset (USB)", install_on_headset),
    ("Copy maps from the official game", grab_maps),
    ("Show my server addresses", show_addresses),
]


def main() -> None:
    print("\nTrassEngine - Yeeps private server kit")
    while True:
        h = health()
        status = "running" if h and h.get("status") == "ok" else "running, no database" if h else "stopped"
        print(f"\nServer: {status}")
        for i, (label, _) in enumerate(MENU, 1):
            print(f"  [{i}] {label}")
        print("  [0] Quit")
        choice = ask("Choose")
        if choice in ("0", "q", "quit", "exit"):
            return
        if choice.isdigit() and 1 <= int(choice) <= len(MENU):
            try:
                MENU[int(choice) - 1][1]()
            except KeyboardInterrupt:
                print("\n(stopped)")
            except Exception as e:
                print(f"\nSomething went wrong: {e}")
                print("Ask Claude in this folder for help, and paste the message above.")


if __name__ == "__main__":
    main()
