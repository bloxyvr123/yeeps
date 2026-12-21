"""Start the server: settings file, database, optional tunnel, then the game API.

start.bat / start.sh run this inside server/.venv. On its own:
    python run.py            same Wi-Fi play
    python run.py --tunnel   also a free https address for players anywhere

- Creates server/.env on first run (setup_env.py).
- If MONGO_URI points at this PC and nothing answers there, starts the
  portable MongoDB the wizard downloaded (tools/.deps/mongodb), keeping its
  data in server/data/db. Atlas and other remote databases are left alone.
- --tunnel opens a Cloudflare quick tunnel (cloudflared from PATH or
  tools/.deps) and prints its https address, also saved to server/tunnel_url.txt.
"""
import atexit
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "tools"))
os.chdir(HERE)

import setup_env  # noqa: E402

_children = []


def _stop_children():
    for p in _children:
        try:
            p.terminate()
        except Exception:
            pass


atexit.register(_stop_children)


def _env_value(name: str, default: str = "") -> str:
    try:
        for line in (HERE / ".env").read_text(encoding="utf-8").splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return os.environ.get(name, default)


def _reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.5):
            return True
    except OSError:
        return False


def ensure_database() -> None:
    uri = _env_value("MONGO_URI", "mongodb://127.0.0.1:27017")
    if not uri.startswith("mongodb://"):
        return                                     # Atlas (mongodb+srv://) or similar
    hostport = urlsplit(uri).netloc.rsplit("@", 1)[-1].split(",")[0]
    host, _, port = hostport.partition(":")
    port = int(port or 27017)
    if host not in ("127.0.0.1", "localhost", "::1") or _reachable("127.0.0.1", port):
        return
    import deps
    mongod = deps.find_mongod()
    if not mongod:
        print("=" * 64)
        print(" No database is running on this PC (MONGO_URI in server/.env).")
        print(" Easiest fix: run the TrassEngine wizard and choose 'Start my server':")
        print(" it can download a private copy of MongoDB for you. Or install")
        print(" MongoDB Community Server, or paste a MongoDB Atlas string into .env.")
        print("=" * 64)
        return
    data = HERE / "data" / "db"
    data.mkdir(parents=True, exist_ok=True)
    log = HERE / "data" / "mongod.log"
    print(f"Starting the database (MongoDB, data in {data})...")
    proc = subprocess.Popen([mongod, "--dbpath", str(data), "--bind_ip", "127.0.0.1",
                             "--port", str(port), "--logpath", str(log), "--logappend"])
    _children.append(proc)
    for _ in range(40):
        if _reachable("127.0.0.1", port):
            print("Database is running.")
            return
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    print(f"The database did not start; see {log}")


def start_tunnel(port: int) -> None:
    import deps
    try:
        exe = deps.ensure("cloudflared")
    except Exception as e:
        print(f"Could not set up the tunnel: {e}")
        return
    proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    _children.append(proc)

    def watch():
        shown = False
        for line in proc.stdout:
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if m and not shown:
                shown = True
                (HERE / "tunnel_url.txt").write_text(m.group(0) + "\n", encoding="utf-8")
                print("=" * 64)
                print(f" Internet address (tunnel): {m.group(0)}")
                print(" It changes every time the server restarts: rebuild the APK")
                print(" with the new address, or set up a named Cloudflare tunnel.")
                print("=" * 64, flush=True)
    threading.Thread(target=watch, daemon=True).start()


def main() -> None:
    setup_env.main()
    ensure_database()
    port = int(_env_value("PORT", "8000") or 8000)
    if "--tunnel" in sys.argv[1:]:
        start_tunnel(port)
    import uvicorn
    print(f"Server on port {port} (close this window or press Ctrl+C to stop).", flush=True)
    uvicorn.run("main:app", host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
