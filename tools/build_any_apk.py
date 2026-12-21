#!/usr/bin/env python3
"""Make a playable APK for YOUR server from (almost) any Yeeps APK.

    python tools/build_any_apk.py --apk "C:/Users/me/Downloads/Yeeps.apk" \\
        --server https://your-name.trycloudflare.com \\
        --photon-app-id <Realtime/PUN app id> --photon-voice-app-id <Voice app id>

    python tools/build_any_apk.py --apk Yeeps.apk --inspect     (only say what it is)

It looks at the APK first (tools/apk_generic.py) and picks the right patcher:
the Blaze 1.31 kit, the Blaze 2.32.0 live79 build (Yeeps Buddy), any other
Blaze-modded build, or (experimental) an original unmodded game. The source
APK is never changed. Java and the Android build-tools are downloaded into
tools/.deps/ when they are missing.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import apk_generic as ag                                    # noqa: E402
from apk_sign import DEFAULT_KEYSTORE, align_sign_verify    # noqa: E402
from buddy_apk import AndroidXml, patch_network_security, validate_settings  # noqa: E402


def _unity_patch(blob: bytes, realtime: str, voice: str, region: str | None) -> tuple[bytes, list]:
    import UnityPy
    env = UnityPy.load(blob)
    changed = ag.patch_photon_env(env, realtime, voice, region)
    try:
        out = env.file.save(packer="original")
    except TypeError:
        out = env.file.save()
    check = UnityPy.load(out)
    ids = ag.photon_ids(check)
    if ids.get("realtime") != realtime or ids.get("voice") != voice:
        raise ValueError("Photon settings did not read back correctly after patching")
    return out, changed


def _network_policy(z: zipfile.ZipFile, server: str) -> dict:
    out = {}
    for name in z.namelist():
        if name.startswith("res/") and name.endswith(".xml"):
            try:
                xml = AndroidXml(z.read(name))
            except Exception:
                continue
            if "network-security-config" in xml.strings:
                try:
                    out[name] = patch_network_security(z.read(name), server.startswith("http://"))
                except ValueError:
                    pass
    return out


def build_generic(info: dict, output: Path, server: str, realtime: str, voice: str,
                  region: str = "", keystore: Path = DEFAULT_KEYSTORE, ask=None) -> dict:
    """blaze and stock kinds."""
    source = Path(info["path"])
    report = {"changes": [], "warnings": []}
    with zipfile.ZipFile(source) as zin:
        names = set(zin.namelist())
        changes = {}
        if info["kind"] == "blaze":
            print("Repointing the mod library (server and Photon ids)...", flush=True)
            changes[ag.MOD_LIB], changed = ag.patch_blaze_native(zin.read(ag.MOD_LIB), server, realtime, voice)
            report["changes"] += changed
        print("Repointing Photon settings in the game data (takes a minute)...", flush=True)
        data_entry = ag.BUNDLE if ag.BUNDLE in names else ag.LOOSE_RESOURCES
        old_ids = {}
        try:
            changes[data_entry], changed = _unity_patch(zin.read(data_entry), realtime, voice, region)
            report["changes"] += changed
        except Exception as e:
            if info["kind"] == "stock":
                raise ValueError(f"Could not change the Photon settings: {e}")
            report["warnings"].append(f"Photon settings in the game data were left as they are ({e}); "
                                      "the mod library sets your ids when the game connects.")
        if info["kind"] == "stock":
            import UnityPy
            old_ids = ag.photon_ids(UnityPy.load(zin.read(data_entry)))
            print("Repointing the game's AWS addresses to your server...", flush=True)
            id_map = {v: (realtime if k == "realtime" else voice)
                      for k, v in old_ids.items() if k in ("realtime", "voice") and v}
            found = ag.locate_metadata(zin)
            changes[found["entry"]], changed = ag.patch_located(found, server, id_map)
            if not any("amazonaws" in c for c in changed):
                raise ValueError("No AWS address was found in the game code, so this APK cannot be "
                                 "pointed at your server without a mod library.")
            report["changes"] += changed
            if info.get("platform") == "phone":
                report["warnings"].append(
                    "Phone app: players sign in with the 4-digit code their headset shows on your server. "
                    "Phones must uninstall the official app first (different signature).")
            else:
                report["warnings"].append(
                    "Original game, no mod library: after re-signing, Meta's entitlement check may stop the "
                    "game, and the headset must uninstall the official Yeeps first (different signature).")
        policy = _network_policy(zin, server)
        if server.startswith("http://") and not policy:
            report["warnings"].append("This APK has no network-security file to allow plain http://; "
                                      "use an https:// server address (the free Cloudflare tunnel).")
        changes.update(policy)
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.resolve().parent) as work:
            raw = Path(work) / "raw.apk"
            print("Writing the APK (original compression kept)...", flush=True)
            with zipfile.ZipFile(raw, "w") as zout:
                for entry in zin.infolist():
                    name = entry.filename
                    if name.startswith("META-INF/") and name.rsplit(".", 1)[-1].upper() in {"SF", "RSA", "DSA", "EC", "MF"}:
                        continue
                    zout.writestr(entry, changes[name] if name in changes else zin.read(entry),
                                  compress_type=entry.compress_type)
            print("Aligning, signing and verifying...", flush=True)
            align_sign_verify(raw, output, keystore, page16=True, ask=ask)
    return report


def build_kit131(info: dict, output: Path, server: str, realtime: str, voice: str, region: str, ask=None) -> dict:
    """The legacy 1.31 template: its settings live in a text file in the APK."""
    import deps
    tools = deps.apk_tools(ask)
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(Path(tools["java"]).parent), str(Path(tools["zipalign"]).parent),
                                   env.get("PATH", "")])
    env["ANDROID_HOME"] = str(Path(tools["zipalign"]).parent.parent.parent)
    subprocess.run([sys.executable, str(HERE / "configure_apk.py"), "--apk", info["path"],
                    "--server", server, "--photon-app-id", realtime, "--photon-voice-app-id", voice,
                    "--photon-region", region, "--out", str(output)], check=True, env=env)
    return {"changes": ["libblazeconfig.so settings"], "warnings": []}


def build(apk: str, server: str, realtime: str, voice: str, region: str = "", out: str = "",
          ask=None) -> dict:
    """Inspect, pick the patcher, build. Returns a summary dict."""
    server = server.strip().rstrip("/")
    validate_settings(server, realtime, voice)
    info = ag.inspect_apk(apk)
    if info["kind"] in ("patched", "bundle", "unknown") or (info["problems"] and info["kind"] == "stock"):
        raise ValueError("This APK can't be patched:\n" + ag.describe(info))
    version = info.get("versionName", "")
    if info["kind"] == "live79":
        version = "2.32.0-buddy"
    output = Path(out or (HERE.parent / "build" / f"Yeeps-{version or 'custom'}-trass.apk"))
    if Path(apk).resolve() == output.resolve():
        raise ValueError("The output must not overwrite the original APK")
    if info["kind"] == "live79":
        import configure_buddy_apk
        configure_buddy_apk.build(SimpleNamespace(
            apk=apk, server=server, photon_app_id=realtime, photon_voice_app_id=voice,
            photon_region=region, data=None, out=str(output), keystore=str(DEFAULT_KEYSTORE)), ask=ask)
        report = {"changes": ["Yeeps Buddy build (com.BuddyGames.Buddy)"], "warnings": []}
    elif info["kind"] == "kit131":
        version = "1.31.0-blaze"
        report = build_kit131(info, output, server, realtime, voice, region, ask)
    else:
        report = build_generic(info, output, server, realtime, voice, region, ask=ask)
    profile = "legacy" if version.startswith("1.") else "buddy232"
    if info.get("platform") == "phone":
        # Phone and headset builds of one game version share the server.
        profile = "buddy232"
    summary = {"apk": str(output), "kind": info["kind"], "source": str(apk), "server": server,
               "client_version": version, "client_profile": profile,
               "package": "com.BuddyGames.Buddy" if info["kind"] == "live79" else info.get("package"),
               **report}
    Path(str(output) + ".json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apk", required=True, help="the Yeeps APK you have")
    ap.add_argument("--inspect", action="store_true", help="only say what kind of APK it is")
    ap.add_argument("--server", help="your server address, e.g. https://name.trycloudflare.com")
    ap.add_argument("--photon-app-id", help="your Photon Realtime (PUN) app id")
    ap.add_argument("--photon-voice-app-id", help="your Photon Voice app id")
    ap.add_argument("--photon-region", default="", help="optional fixed region (us, eu, ...); blank = best")
    ap.add_argument("--out", default="", help="output APK (default build/Yeeps-<version>-trass.apk)")
    a = ap.parse_args()
    info = ag.inspect_apk(a.apk)
    print(ag.describe(info))
    if a.inspect:
        if info["kind"] == "stock" and not info["problems"]:
            with zipfile.ZipFile(a.apk) as z:
                found = ag.scan_metadata(ag.locate_metadata(z)["data"])
            print(f"  il2cpp metadata v{found['version']}: {len(found['aws'])} AWS addresses")
            for s in found["aws"][:20]:
                print("    " + s)
        return
    if not (a.server and a.photon_app_id and a.photon_voice_app_id):
        ap.error("--server, --photon-app-id and --photon-voice-app-id are needed to build")
    summary = build(a.apk, a.server, a.photon_app_id, a.photon_voice_app_id, a.photon_region, a.out)
    print(f"\nDone: {summary['apk']}")
    for w in summary["warnings"]:
        print("Warning: " + w)
    print(f"Set REQUIRED_CLIENT_VERSION={summary['client_version']} and "
          f"CLIENT_PROFILE={summary['client_profile']} in server/.env (the wizard does this for you).")


if __name__ == "__main__":
    main()
