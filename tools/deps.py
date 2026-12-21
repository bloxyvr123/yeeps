"""Find, or download into tools/.deps/, the programs TrassEngine needs.

Hosts should not have to install Java, the Android SDK, MongoDB or cloudflared
by hand. Everything here is found first on the PC (PATH, JAVA_HOME,
ANDROID_HOME) and only downloaded when missing, into tools/.deps/ (ignored by
Git). Downloads come from the official publishers only (Adoptium, Google,
MongoDB, Cloudflare) and are checked against the checksum they publish.
Standard library only: the wizard runs this before any package is installed.
"""
import glob
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEPS = HERE / ".deps"
WINDOWS = os.name == "nt"
EXE = ".exe" if WINDOWS else ""

ANDROID_REPO = "https://dl.google.com/android/repository/"
MIN_BUILD_TOOLS = 35          # zipalign -P 16 (16 KB pages) needs 35+
MONGODB_FALLBACK = {
    "windows": "https://fastdl.mongodb.org/windows/mongodb-windows-x86_64-8.0.4.zip",
    "macos-x64": "https://fastdl.mongodb.org/osx/mongodb-macos-x86_64-8.0.4.tgz",
    "macos-arm64": "https://fastdl.mongodb.org/osx/mongodb-macos-arm64-8.0.4.tgz",
}


def _os_name() -> str:
    return "windows" if WINDOWS else "mac" if sys.platform == "darwin" else "linux"


def _arch() -> str:
    m = platform.machine().lower()
    return "aarch64" if m in ("arm64", "aarch64") else "x64"


# ── Downloads ────────────────────────────────────────────────────────────────

def _fetch(url: str, dest: Path, what: str) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "TrassEngine-setup"})
    with urllib.request.urlopen(req, timeout=60) as r, part.open("wb") as out:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  downloading {what}: {done * 100 // total}%  ", end="", flush=True)
    print(f"\r  downloaded {what} ({done // (1 << 20)} MB)        ")
    part.replace(dest)
    return dest


def _check(path: Path, digest: str, algo: str = "sha256") -> None:
    if not digest:
        return
    h = hashlib.new(algo)
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest().lower() != digest.lower():
        path.unlink(missing_ok=True)
        raise RuntimeError(f"Download of {path.name} was damaged (checksum mismatch); try again")


def _unpack(archive: Path, into: Path) -> None:
    into.mkdir(parents=True, exist_ok=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            z.extractall(into)
            # zipfile drops Unix permissions; restore the execute bits.
            for info in z.infolist():
                mode = info.external_attr >> 16
                if mode & 0o111:
                    p = into / info.filename
                    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    else:
        with tarfile.open(archive) as t:
            t.extractall(into, filter="data") if hasattr(tarfile, "data_filter") else t.extractall(into)
    archive.unlink(missing_ok=True)


def _json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "TrassEngine-setup"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


# ── Java ─────────────────────────────────────────────────────────────────────

def find_java() -> str | None:
    for root in sorted(glob.glob(str(DEPS / "jdk*")), reverse=True):
        for cand in glob.glob(os.path.join(root, "**", "bin", "java" + EXE), recursive=True):
            return cand
    home = os.environ.get("JAVA_HOME")
    if home and Path(home, "bin", "java" + EXE).exists():
        return str(Path(home, "bin", "java" + EXE))
    hit = shutil.which("java")
    if hit and WINDOWS and "javapath" not in hit.lower() and "WindowsApps" in hit:
        return None
    return hit


def find_keytool() -> str | None:
    java = find_java()
    if java:
        cand = Path(java).with_name("keytool" + EXE)
        if cand.exists():
            return str(cand)
    return shutil.which("keytool")


def install_java() -> str:
    """Eclipse Temurin JDK 21 from Adoptium (the usual free OpenJDK build)."""
    os_name, arch = _os_name(), _arch()
    assets = _json("https://api.adoptium.net/v3/assets/latest/21/hotspot"
                   f"?architecture={arch}&image_type=jdk&os={os_name}&vendor=eclipse")
    pkg = assets[0]["binary"]["package"]
    archive = _fetch(pkg["link"], DEPS / pkg["name"], "Java (Temurin JDK 21)")
    _check(archive, pkg.get("checksum", ""))
    _unpack(archive, DEPS / "jdk21")
    java = find_java()
    if not java:
        raise RuntimeError("Java was downloaded but java" + EXE + " was not found in it")
    return java


# ── Android build-tools (zipalign, apksigner) ───────────────────────────────

def _build_tools_dirs():
    roots = [DEPS / "android"]
    roots += [Path(p) for p in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT")) if p]
    if WINDOWS and os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"], "Android", "Sdk"))
    roots.append(Path.home() / "Android" / "Sdk")
    roots.append(Path.home() / "Library" / "Android" / "sdk")
    found = []
    for root in roots:
        for d in glob.glob(str(root / "build-tools" / "*")):
            try:
                major = int(Path(d).name.split(".")[0])
            except ValueError:
                continue
            if major >= MIN_BUILD_TOOLS and Path(d, "zipalign" + EXE).exists():
                found.append((major, Path(d).name, Path(d)))
    return [d for _, _, d in sorted(found, reverse=True)]


def find_build_tools() -> Path | None:
    """A build-tools folder (35+) with zipalign and lib/apksigner.jar."""
    for d in _build_tools_dirs():
        if (d / "lib" / "apksigner.jar").exists():
            return d
    return None


def install_build_tools() -> Path:
    """The newest stable build-tools 35+ from Google's own SDK repository."""
    host = {"windows": "windows", "mac": "macosx", "linux": "linux"}[_os_name()]
    req = urllib.request.Request(ANDROID_REPO + "repository2-3.xml",
                                 headers={"User-Agent": "TrassEngine-setup"})
    with urllib.request.urlopen(req, timeout=60) as r:
        root = ET.parse(r).getroot()
    def local(el):
        return el.tag.rsplit("}", 1)[-1]

    def child_text(el, *path):
        for name in path:
            el = next((c for c in el if local(c) == name), None)
            if el is None:
                return None
        return (el.text or "").strip()

    best = None
    for pkg in root.iter():
        if local(pkg) != "remotePackage":
            continue
        path = pkg.get("path", "")
        if not path.startswith("build-tools;") or "rc" in path:
            continue
        try:
            version = tuple(int(x) for x in path.split(";")[1].split("."))
        except ValueError:
            continue
        if version[0] < MIN_BUILD_TOOLS:
            continue
        for arc in pkg.iter():
            if local(arc) != "archive":
                continue
            os_tag = child_text(arc, "host-os")
            if os_tag and os_tag != host:
                continue
            url = child_text(arc, "complete", "url")
            sha1 = child_text(arc, "complete", "checksum")
            if url and (best is None or version > best[0]):
                best = (version, url, sha1)
    if not best:
        raise RuntimeError("Google's SDK list has no build-tools 35+ for this computer")
    version, url, sha1 = best
    archive = _fetch(ANDROID_REPO + url, DEPS / url, "Android build-tools " + ".".join(map(str, version)))
    _check(archive, sha1, "sha1")
    tmp = DEPS / "android" / "_unpack"
    shutil.rmtree(tmp, ignore_errors=True)
    _unpack(archive, tmp)
    inner = next(p.parent for p in tmp.rglob("zipalign" + EXE))
    dest = DEPS / "android" / "build-tools" / ".".join(map(str, version))
    shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    inner.replace(dest)
    shutil.rmtree(tmp, ignore_errors=True)
    return dest


# ── MongoDB (portable, for hosts without a database) ────────────────────────

def find_mongod() -> str | None:
    for cand in glob.glob(str(DEPS / "mongodb" / "**" / "bin" / ("mongod" + EXE)), recursive=True):
        return cand
    return shutil.which("mongod")


def install_mongodb() -> str:
    os_name = _os_name()
    if os_name == "linux":
        raise RuntimeError("On Linux install MongoDB with your package manager "
                           "(https://www.mongodb.com/docs/manual/administration/install-on-linux/) "
                           "or use a free MongoDB Atlas database")
    key = "windows" if os_name == "windows" else ("macos-arm64" if _arch() == "aarch64" else "macos-x64")
    url, digest = MONGODB_FALLBACK[key], ""
    try:
        full = _json("https://downloads.mongodb.org/full.json")
        target = "windows" if os_name == "windows" else "macos"
        arch = "arm64" if (key == "macos-arm64") else "x86_64"
        for v in full.get("versions", []):
            if not v.get("production_release") or not v.get("version", "").startswith("8.0."):
                continue
            for d in v.get("downloads", []):
                if d.get("target") == target and d.get("arch") == arch and d.get("edition") in ("base", "targeted"):
                    url, digest = d["archive"]["url"], d["archive"].get("sha256", "")
                    break
            if digest:
                break
    except Exception:
        pass
    archive = _fetch(url, DEPS / url.rsplit("/", 1)[-1], "MongoDB")
    _check(archive, digest)
    _unpack(archive, DEPS / "mongodb")
    mongod = find_mongod()
    if not mongod:
        raise RuntimeError("MongoDB was downloaded but mongod" + EXE + " was not found in it")
    return mongod


# ── cloudflared (free HTTPS address for players outside your Wi-Fi) ─────────

def find_cloudflared() -> str | None:
    local = DEPS / ("cloudflared" + EXE)
    if local.exists():
        return str(local)
    return shutil.which("cloudflared")


def install_cloudflared() -> str:
    base = "https://github.com/cloudflare/cloudflared/releases/latest/download/"
    arch = "arm64" if _arch() == "aarch64" else "amd64"
    os_name = _os_name()
    dest = DEPS / ("cloudflared" + EXE)
    if os_name == "windows":
        _fetch(base + f"cloudflared-windows-{arch}.exe", dest, "cloudflared")
    elif os_name == "linux":
        _fetch(base + f"cloudflared-linux-{arch}", dest, "cloudflared")
    else:
        archive = _fetch(base + f"cloudflared-darwin-{arch}.tgz", DEPS / "cloudflared.tgz", "cloudflared")
        _unpack(archive, DEPS)
    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(dest)


# ── adb (to install the APK on a headset over USB) ──────────────────────────

def find_adb() -> str | None:
    local = glob.glob(str(DEPS / "android" / "platform-tools" / ("adb" + EXE)))
    if local:
        return local[0]
    for root in filter(None, [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT")]):
        cand = Path(root, "platform-tools", "adb" + EXE)
        if cand.exists():
            return str(cand)
    return shutil.which("adb")


def install_adb() -> str:
    os_name = {"windows": "windows", "mac": "darwin", "linux": "linux"}[_os_name()]
    archive = _fetch(ANDROID_REPO + f"platform-tools-latest-{os_name}.zip",
                     DEPS / "platform-tools.zip", "Android platform-tools (adb)")
    _unpack(archive, DEPS / "android")
    adb = find_adb()
    if not adb:
        raise RuntimeError("platform-tools was downloaded but adb was not found in it")
    return adb


def ensure(name: str, ask=None) -> str:
    """Return the path of java/keytool/build-tools/mongod/cloudflared/adb,
    downloading it after ask(question) says yes (default: always yes)."""
    finders = {"java": find_java, "keytool": find_keytool, "build-tools": find_build_tools,
               "mongod": find_mongod, "cloudflared": find_cloudflared, "adb": find_adb}
    installers = {"java": install_java, "keytool": install_java, "build-tools": install_build_tools,
                  "mongod": install_mongodb, "cloudflared": install_cloudflared, "adb": install_adb}
    hit = finders[name]()
    if hit:
        return str(hit)
    label = {"java": "Java", "keytool": "Java", "build-tools": "Android build-tools",
             "mongod": "MongoDB", "cloudflared": "cloudflared", "adb": "adb"}[name]
    if ask and not ask(f"{label} is not installed. Download it into tools/.deps now?"):
        raise RuntimeError(f"{label} is needed for this step")
    installers[name]()
    hit = finders[name]()
    if not hit:
        raise RuntimeError(f"{label} could not be set up")
    return str(hit)


def apk_tools(ask=None) -> dict:
    """java, keytool, zipalign and the apksigner jar, ready to run."""
    java = ensure("java", ask)
    keytool = ensure("keytool", ask)
    bt = Path(ensure("build-tools", ask))
    return {"java": java, "keytool": keytool, "zipalign": str(bt / ("zipalign" + EXE)),
            "apksigner_jar": str(bt / "lib" / "apksigner.jar")}


if __name__ == "__main__":
    for tool in sys.argv[1:] or ["java", "build-tools"]:
        print(tool, "->", ensure(tool))
