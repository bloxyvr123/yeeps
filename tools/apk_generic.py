"""Recognize any Yeeps APK and patch the kinds that can be patched safely.

Kinds (inspect_apk()['kind']):

  kit131     Blaze's 1.31 kit template: has lib/arm64-v8a/libblazeconfig.so,
             a text settings file the mod reads. Fully supported.
  live79     The inspected 2.32.0 Blaze build (exact mod-library hash).
             Fully supported by the Buddy builder (configure_buddy_apk.py).
  blaze      Another Blaze-modded build whose mod library still carries its
             debug symbols (kSelfBase, kOurPhotonAppId, ...). The server
             address and Photon ids are repointed by symbol name, so no offsets
             are guessed. Everything else the mod does is kept as it is.
  stock      An unmodded game from Trass Games. EXPERIMENTAL: the game code's
             AWS addresses (il2cpp string literals) and the Photon ids are
             repointed, but there is no mod library, so whatever the game does
             at Meta's entitlement check after re-signing is out of our hands.
  patched    An APK this kit (or Buddy) already built. Start from the original.
  unknown    Anything else.

Nothing here reads or writes the network; the original APK is never changed.
"""
import hashlib
import re
import struct
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from buddy_apk import AndroidXml, Elf, GUID, SOURCE_NATIVE_SHA256, PACKAGE as BUDDY_PACKAGE

MOD_LIB = "lib/arm64-v8a/libBNMExplorer.so"
KIT_CONFIG = "lib/arm64-v8a/libblazeconfig.so"
BUNDLE = "assets/bin/Data/data.unity3d"
METADATA = "assets/bin/Data/Managed/Metadata/global-metadata.dat"
LOOSE_RESOURCES = "assets/bin/Data/resources.assets"
STOCK_PACKAGE = "com.TrassGames.Yeeps"
PREFIX = "/xxxxxxxxxxxxxxxxxx"            # the server strips this (server/main.py)
METADATA_SANITY = 0xFAB11BAF
AWS_URL = re.compile(r"(https?)://([A-Za-z0-9.{}#\-]*amazonaws\.com)(?=$|[/?:])")
# Bare host templates an AWS SDK may build its endpoints from. Only the game's
# own services; Cognito keeps reaching AWS (its guest credentials are harmless).
AWS_HOST = re.compile(r"^(?:lambda|dynamodb|[a-z0-9]+\.execute-api)[.][A-Za-z0-9.{}#\-]*amazonaws\.com$")
UNITY_GUID = re.compile(rb"\x24\x00\x00\x00([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                        rb"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")
BLAZE_SYMBOLS = {
    "_ZL9kSelfBase": "server+prefix", "_ZL11kDevlogHost": "host", "_ZL8kCosHost": "host",
    "_ZL15kOurPhotonAppId": "realtime", "_ZL14kOurVoiceAppId": "voice",
}
BLAZE_REMOTE_INSTALLERS = ["_ZL19InstallRemoteClientv", "_ZL17InstallRemoteLogsv",
                           "_ZL18DevlogUploadThreadv", "_ZL11DevlogFlushv"]


# ── Recognizing an APK ───────────────────────────────────────────────────────

def _manifest(z: zipfile.ZipFile) -> dict:
    xml = AndroidXml(z.read("AndroidManifest.xml"))
    out = {"package": "", "versionName": "", "versionCode": 0, "label": ""}
    for tag, name, value in xml.values():
        if tag == "manifest" and name in ("package", "versionName", "versionCode"):
            out[name] = value
    return out


def _sha256(z: zipfile.ZipFile, name: str) -> str:
    h = hashlib.sha256()
    with z.open(name) as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_apk(path) -> dict:
    """What this APK is and how (or whether) it can be patched."""
    path = Path(path)
    info = {"path": str(path), "kind": "unknown", "notes": [], "problems": []}
    if not path.is_file():
        info["problems"].append("File not found")
        return info
    if path.suffix.lower() in (".xapk", ".apks", ".apkm"):
        info["problems"].append("This is an app bundle (split APKs). Use a single .apk file "
                                "(the one the wizard offers to merge for you).")
        info["kind"] = "bundle"
        return info
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        info["problems"].append("Not an APK (not a zip file)")
        return info
    with z:
        names = set(z.namelist())
        if "AndroidManifest.xml" not in names:
            if any(n.endswith(".apk") for n in names):
                info["kind"] = "bundle"
                info["problems"].append("This is an app bundle (split APKs), not a single APK.")
            else:
                info["problems"].append("No AndroidManifest.xml: not an APK")
            return info
        info.update(_manifest(z))
        info["abis"] = sorted({n.split("/")[1] for n in names if n.startswith("lib/") and n.count("/") >= 2})
        info["has_bundle"] = BUNDLE in names
        info["has_loose_resources"] = LOOSE_RESOURCES in names
        info["has_metadata"] = METADATA in names
        # Quest builds carry Meta's platform/VR libraries; the phone app does not.
        quest_libs = ("libovrplatformloader.so", "libOVRPlugin.so", "libopenxr_loader.so", "libOculusXRPlugin.so")
        info["platform"] = "quest" if any(n.rsplit("/", 1)[-1] in quest_libs for n in names) else "phone"
        info["size_mb"] = path.stat().st_size // (1 << 20)
        if "arm64-v8a" not in info["abis"]:
            info["problems"].append("No 64-bit ARM code (lib/arm64-v8a): not a Quest build of Yeeps")
        if not info["has_bundle"] and not info["has_loose_resources"]:
            info["problems"].append("No game data inside the APK: it probably comes with a separate "
                                    ".obb file, which this kit cannot patch. Use a full single-file APK.")
        if info["package"] == BUDDY_PACKAGE or info["versionName"].endswith(("-buddy", "-trass")):
            info["kind"] = "patched"
            info["problems"].append("This APK was already built by this kit. Start from the original APK.")
            return info
        if "Yeeps" not in info["package"] and "yeeps" not in info["package"].lower():
            info["notes"].append(f"Package {info['package']} does not look like Yeeps")
        if KIT_CONFIG in names:
            info["kind"] = "kit131"
        elif MOD_LIB in names:
            info["mod_sha256"] = _sha256(z, MOD_LIB)
            if info["mod_sha256"] == SOURCE_NATIVE_SHA256:
                info["kind"] = "live79"
            else:
                try:
                    elf = Elf(z.read(MOD_LIB))
                    present = [s for s in BLAZE_SYMBOLS if s in elf.symbols and elf.symbols[s][0] in elf.relocations]
                    info["mod_symbols"] = present
                    if "_ZL9kSelfBase" in present:
                        info["kind"] = "blaze"
                        info["old_server"] = elf.pointer_string("_ZL9kSelfBase")
                    else:
                        info["problems"].append("The mod library in this APK has no server setting this kit "
                                                "can find (stripped or a different mod).")
                except Exception as e:
                    info["problems"].append(f"The mod library could not be read: {e}")
        else:
            info["kind"] = "stock"
            if info["has_metadata"]:
                try:
                    with z.open(METADATA) as f:
                        head = f.read(8)
                    sanity, version = struct.unpack("<II", head)
                    info["metadata_version"] = version if sanity == METADATA_SANITY else None
                    if sanity != METADATA_SANITY:
                        info["problems"].append("The game code's text table is encrypted or obfuscated; "
                                                "its server addresses cannot be changed.")
                except Exception:
                    info["problems"].append("The game code's text table could not be read")
            else:
                info["problems"].append("No global-metadata.dat: the game code cannot be repointed")
    return info


def describe(info: dict) -> str:
    kinds = {
        "kit131": "Blaze 1.31 kit template (fully supported)",
        "live79": "Blaze 2.32.0 live79 build (fully supported, builds Yeeps Buddy)",
        "blaze": "Blaze-modded build (supported: server and Photon settings are repointed)",
        "stock": "Original unmodded Yeeps (EXPERIMENTAL: may stop at Meta's entitlement check)",
        "stock-phone": "Yeeps phone app (EXPERIMENTAL: needs an https server address)",
        "patched": "Already patched by this kit",
        "bundle": "App bundle / split APK",
        "unknown": "Not recognized",
    }
    kind = "stock-phone" if info["kind"] == "stock" and info.get("platform") == "phone" else info["kind"]
    lines = [f"  Type:     {kinds.get(kind, kind)}"]
    if info.get("package"):
        lines.append(f"  Package:  {info['package']}")
        lines.append(f"  Version:  {info.get('versionName')} (code {info.get('versionCode')})")
        lines.append(f"  Size:     {info.get('size_mb')} MB")
    if info.get("old_server"):
        host = urlsplit(info["old_server"]).hostname
        lines.append(f"  Mod's server now: {host}")
    for n in info.get("notes", []):
        lines.append(f"  Note: {n}")
    for p in info.get("problems", []):
        lines.append(f"  Problem: {p}")
    return "\n".join(lines)


# ── Blaze-modded builds: repoint by symbol name ─────────────────────────────

def patch_blaze_native(data: bytes, server: str, realtime: str, voice: str) -> tuple[bytes, list]:
    """Point a symbol-carrying Blaze mod library at this server and Photon apps.

    New strings go in a new read-only segment (made from the PT_NOTE header,
    page-aligned for 16 KB devices); each relocation and stored pointer is moved
    to it and the old text is erased, so a missed reference fails locally rather
    than reaching someone else's server."""
    elf = Elf(data)
    if "_ZL9kSelfBase" not in elf.symbols:
        raise ValueError("This mod library has no kSelfBase setting")
    host = urlsplit(server).hostname
    present = [s for s in BLAZE_SYMBOLS if s in elf.symbols and elf.symbols[s][0] in elf.relocations]
    olds = {s: elf.pointer_string(s) for s in present}
    # Keep the mod's own path after the host (live79: /xxxxxxxxxxxxxxxxxx).
    base_path = urlsplit(olds["_ZL9kSelfBase"]).path.rstrip("/") if "_ZL9kSelfBase" in olds else PREFIX
    values = {"server+prefix": server + base_path, "host": host, "realtime": realtime, "voice": voice}
    for s in ("_ZL15kOurPhotonAppId", "_ZL14kOurVoiceAppId"):
        if s in olds and olds[s].lower() in (realtime.lower(), voice.lower()):
            raise ValueError("Use your own Photon app ids, not the ones already in this APK")
    page = 0x4000
    align = lambda n: (n + page - 1) & -page
    notes = [i for i, h in enumerate(elf.programs) if h[0] == 4]
    if len(notes) != 1:
        raise ValueError("Unexpected ELF program-header layout (no single PT_NOTE)")
    mem_end = max(h[3] + h[5] for h in elf.programs if h[0] == 1)
    address_start, file_start = align(mem_end), align(len(data))
    result = bytearray(data)
    strings = bytearray()
    changed = []
    for symbol in present:
        value = values[BLAZE_SYMBOLS[symbol]]
        location = elf.symbols[symbol][0]
        reloc_offset, old_address = elf.relocations[location]
        new_address = address_start + len(strings)
        strings += value.encode() + b"\0"
        struct.pack_into("<q", result, reloc_offset + 16, new_address)
        struct.pack_into("<Q", result, elf.offset(location), new_address)
        old_offset = elf.offset(old_address)
        old_len = len(olds[symbol].encode())
        result[old_offset:old_offset + old_len] = b"\0" * old_len
        changed.append(symbol.split("L", 1)[1].lstrip("0123456789"))
    # Optional phone-home features (remote feed, log upload) of the original
    # author: their servers are not ours, so turn them off (void functions).
    for symbol in BLAZE_REMOTE_INSTALLERS:
        if symbol in elf.symbols:
            off = elf.offset(elf.symbols[symbol][0])
            result[off:off + 4] = bytes.fromhex("c0035fd6")  # RET
            changed.append("off:" + symbol.split("L", 1)[1].lstrip("0123456789"))
    programs = list(elf.programs)
    programs[notes[0]] = (1, 4, file_start, address_start, address_start, len(strings), len(strings), page)
    phdrs = [h for h in programs if h[0] == 6]
    loads = sorted((h for h in programs if h[0] == 1), key=lambda h: h[3])
    rest = [h for h in programs if h[0] not in (1, 6)]
    for i, h in enumerate(phdrs + loads + rest):
        struct.pack_into("<II6Q", result, elf.phoff + i * elf.phsize, *h)
    result += b"\0" * (file_start - len(result)) + strings
    for symbol in present:
        old_host = urlsplit(olds[symbol]).hostname if "://" in olds[symbol] else None
        if old_host and old_host != host and old_host.encode() in result[:len(data)]:
            changed.append(f"note: {old_host} still appears elsewhere in the library")
    return bytes(result), changed


# ── Stock builds: il2cpp string literals ────────────────────────────────────

class Metadata:
    """il2cpp global-metadata.dat string literals (versions 24 to 31).

    A changed literal's new bytes are appended at the end of the file and only
    its table entry is repointed: il2cpp reads literals as
    stringLiteralDataOffset + dataIndex with no bounds check, and no other
    section moves, so nothing else in the file needs to change."""

    def __init__(self, data: bytes):
        sanity, self.version = struct.unpack_from("<II", data)
        if sanity != METADATA_SANITY:
            raise ValueError("global-metadata.dat is encrypted or obfuscated")
        if not 24 <= self.version <= 31:
            raise ValueError(f"Unsupported il2cpp metadata version {self.version}")
        self.data = bytearray(data)
        (self.table, self.table_size, self.blob, self.blob_size) = struct.unpack_from("<4i", data, 8)
        count = self.table_size // 8
        if self.table + self.table_size > len(data) or self.blob + self.blob_size > len(data):
            raise ValueError("global-metadata.dat header does not match the file")
        self.entries = [struct.unpack_from("<Ii", data, self.table + 8 * i) for i in range(count)]
        for length, index in self.entries[:64]:
            if index < 0 or self.blob + index + length > len(data):
                raise ValueError("global-metadata.dat string table does not validate")

    def literal(self, i: int) -> bytes:
        length, index = self.entries[i]
        start = self.blob + index
        return bytes(self.data[start:start + length])

    def literals(self):
        for i in range(len(self.entries)):
            yield i, self.literal(i)

    def replace(self, i: int, value: bytes) -> None:
        index = len(self.data) - self.blob
        self.data += value
        self.entries[i] = (len(value), index)
        struct.pack_into("<Ii", self.data, self.table + 8 * i, len(value), index)


def scan_metadata(data: bytes) -> dict:
    """Interesting literals: AWS endpoints, Trass/Yeeps hosts, GUIDs."""
    md = Metadata(data)
    out = {"version": md.version, "aws": [], "hosts": [], "guids": []}
    for i, raw in md.literals():
        try:
            s = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if "amazonaws" in s:
            out["aws"].append(s)
        elif re.search(r"https?://", s) and re.search(r"yeeps|trass", s, re.I):
            out["hosts"].append(s)
        elif GUID.fullmatch(s):
            out["guids"].append(s)
    return out


def patch_metadata(data: bytes, server: str, id_map: dict | None = None) -> tuple[bytes, list]:
    """Point every AWS URL literal at server + PREFIX (the server routes
    DynamoDB/Lambda/API Gateway calls by path and headers, not host), and swap
    any Photon app id literal listed in id_map."""
    md = Metadata(data)
    id_map = {k.lower(): v for k, v in (id_map or {}).items()}
    changed = []
    for i, raw in md.literals():
        try:
            s = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        new = AWS_URL.sub(lambda m: server + PREFIX, s) if "amazonaws.com" in s else s
        if new == s and AWS_HOST.match(s):
            # A host with no scheme or path: only a bare https address can go here.
            u = urlsplit(server)
            if u.scheme == "https" and not u.port:
                new = u.hostname
        if GUID.fullmatch(s) and s.lower() in id_map:
            new = id_map[s.lower()]
        if new != s:
            md.replace(i, new.encode("utf-8"))
            changed.append(f"{s}  ->  {new}")
    return bytes(md.data), changed


# ── Photon settings in Unity data (any version) ─────────────────────────────

def _unity_str(raw, at):
    n = struct.unpack_from("<i", raw, at)[0]
    if n < 0 or at + 4 + n > len(raw):
        raise ValueError("bad string")
    return raw[at + 4:at + 4 + n].decode("utf-8"), at + 4 + ((n + 3) & ~3)


def _pack_str(value: str) -> bytes:
    b = value.encode()
    return struct.pack("<i", len(b)) + b + b"\0" * (-len(b) % 4)


def mono_name(raw: bytes) -> str:
    """m_Name of a serialized MonoBehaviour: GameObject pptr (12), enabled
    (aligned to 4), script pptr (12), then the name."""
    try:
        return _unity_str(raw, 28)[0]
    except Exception:
        return ""


def parse_photon_settings(raw: bytes) -> dict:
    """PUN 2 AppSettings after the name: AppIdRealtime, [AppIdFusion],
    AppIdChat, AppIdVoice, AppVersion, UseNameServer, FixedRegion."""
    name, at = _unity_str(raw, 28)
    guidish = lambda v: v == "" or bool(GUID.fullmatch(v))

    def attempt(count):
        """count = number of id strings before AppVersion (4 with AppIdFusion)."""
        pos, fields = at, []
        for _ in range(count + 1):                # ids + AppVersion
            value, nxt = _unity_str(raw, pos)
            fields.append((pos, value))
            pos = nxt
        if not all(guidish(v) for _, v in fields[:count]):
            return None
        flag = raw[pos:pos + 4]                   # UseNameServer: bool padded to 4
        if len(flag) != 4 or flag[0] > 1 or flag[1:] != b"\0\0\0":
            return None
        region, _ = _unity_str(raw, pos + 4)
        if not re.fullmatch(r"[a-z0-9/;*-]{0,16}", region):
            return None
        return fields, count - 1, pos + 4, region

    found = []
    for count in (4, 3):
        try:
            got = attempt(count)
        except (ValueError, UnicodeDecodeError, struct.error):
            got = None
        if got:
            found.append(got)
    if not found:
        raise ValueError("PhotonServerSettings layout not recognized")
    # Prefer the layout whose voice slot actually holds an app id.
    found.sort(key=lambda g: not GUID.fullmatch(g[0][g[1]][1]))
    fields, voice_index, region_at, region = found[0]
    return {"name": name, "realtime": fields[0][1], "voice": fields[voice_index][1],
            "realtime_at": fields[0][0], "voice_at": fields[voice_index][0],
            "region": region, "region_at": region_at}


def _rewrite(raw: bytes, edits: list) -> bytes:
    """Replace Unity strings at the given offsets (sorted, non-overlapping)."""
    out, last = bytearray(), 0
    for at, value in sorted(edits):
        _, end = _unity_str(raw, at)
        out += raw[last:at] + _pack_str(value)
        last = end
    return bytes(out + raw[last:])


def patch_photon_env(env, realtime: str, voice: str, region: str | None) -> list:
    """Point PhotonServerSettings (and any object holding its app ids, such as
    the voice settings asset) at the host's Photon apps. Edits UnityPy env in
    place; returns a list of what changed."""
    monos = [o for o in env.objects if o.type.name == "MonoBehaviour"]
    settings = []
    for obj in monos:
        raw = obj.get_raw_data()
        if mono_name(raw) == "PhotonServerSettings":
            settings.append((obj, raw))
    if len(settings) != 1:
        raise ValueError(f"Expected one PhotonServerSettings asset, found {len(settings)}")
    obj, raw = settings[0]
    parsed = parse_photon_settings(raw)
    old = {parsed["realtime"].lower(), parsed["voice"].lower()} - {""}
    if realtime.lower() in old or voice.lower() in old:
        raise ValueError("Use your own Photon app ids, not the ones already in this APK")
    edits = [(parsed["realtime_at"], realtime), (parsed["voice_at"], voice)]
    if region is not None and parsed["region_at"] is not None:
        edits.append((parsed["region_at"], region))
    obj.set_raw_data(_rewrite(raw, edits))
    changed = [f"PhotonServerSettings: realtime, voice{', region' if len(edits) == 3 else ''}"]
    id_map = {}
    if parsed["realtime"] and parsed["realtime"] != "0" * 8 + "-0000-0000-0000-" + "0" * 12:
        id_map[parsed["realtime"].lower().encode()] = realtime.encode()
    if parsed["voice"]:
        id_map[parsed["voice"].lower().encode()] = voice.encode()
    for other in monos:
        if other is obj:
            continue
        data = other.get_raw_data()
        if b"\x24\x00\x00\x00" not in data:
            continue
        is_voice = "voice" in mono_name(data).lower()
        new = bytearray(data)
        hit = False
        for m in UNITY_GUID.finditer(data):
            current = m.group(1).lower()
            repl = id_map.get(current)
            if repl is None and is_voice:
                repl = voice.encode()
            if repl is not None and repl.lower() != current:
                new[m.start(1):m.end(1)] = repl
                hit = True
        if hit:
            other.set_raw_data(bytes(new))
            changed.append(f"{mono_name(data) or 'asset'}: Photon app id")
    return changed


def photon_ids(env) -> dict:
    for obj in env.objects:
        if obj.type.name == "MonoBehaviour":
            raw = obj.get_raw_data()
            if mono_name(raw) == "PhotonServerSettings":
                p = parse_photon_settings(raw)
                return {"realtime": p["realtime"], "voice": p["voice"], "region": p["region"]}
    return {}
