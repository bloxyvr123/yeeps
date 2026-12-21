#!/usr/bin/env python3
"""Copy maps from the official Yeeps game into your server.

You sign in with YOUR OWN account: your Meta username and the 4-digit code
from your headset's real Yeeps (Settings, the code used for the Yeeps phone
app). The tool then only READS from the official game: any function that is
not a fetch... call is refused before anything is sent.

    python tools/grab_map.py --apk Yeeps.apk --user MyMetaName --code 1234 rooms --world c_FREEBLOCKS
    python tools/grab_map.py --apk Yeeps.apk --user MyMetaName --code 1234 room --room c_FREEBLOCKS_sandbox --into official_1
    python tools/grab_map.py --apk Yeeps.apk --user MyMetaName --code 1234 world --world c_FREEBLOCKS
    ... --dry-run    only show what would be copied
    ... --json out.json   also save the blocks as YeepsMapLoader JSON

--apk is any original Yeeps APK: the game's sign-in settings (its Cognito pool
and API address) are read out of it once and remembered in tools/.wizard.json.
Maps are copied byte for byte (signs, screens and other block settings kept).
If a map holds blocks your game version doesn't have, those blocks are left
out instead (that copy is re-encoded), so the room still loads.

Respect the official game: copy only what you are allowed to, keep it to a few
rooms at a time, and expect its rate limits (wait 15-30 minutes if told to).
"""
import argparse
import asyncio
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "server"))
STATE = HERE / ".wizard.json"

DEFAULT_API = "https://eb1v6k1091.execute-api.us-west-1.amazonaws.com"
DISPATCHER = "g2_mobileInvokeFunction"
TRUE_VERSION = "2.28.1"
POOL_RE = re.compile(r"^((?:us|eu|ap|ca|sa|me|af)-[a-z]+-\d):[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
API_RE = re.compile(r"^https://[a-z0-9]{6,12}\.execute-api\.[a-z0-9-]+\.amazonaws\.com")
HEADERS = {"Accept": "*/*", "Content-Type": "application/json", "X-Unity-Version": "6000.1.17f1",
           "User-Agent": "Yeeps/0 CFNetwork/3860.400.51 Darwin/25.3.0"}


class GrabError(Exception):
    pass


# ── Settings read from the game ──────────────────────────────────────────────

def game_settings(apk: str | None, pool: str = "", api: str = "") -> dict:
    if pool:
        m = POOL_RE.match(pool)
        if not m:
            raise GrabError("--pool looks like us-west-1:1234abcd-....")
        return {"pool": pool, "region": m.group(1), "api": api or DEFAULT_API}
    state = {}
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    saved = state.get("official") or {}
    if saved.get("pool") and not apk:
        return saved
    if not apk:
        raise GrabError("Give --apk (any original Yeeps APK) once, so the sign-in settings can be read from it")
    import apk_generic as ag
    with zipfile.ZipFile(apk) as z:
        try:
            md = ag.Metadata(ag.locate_metadata(z)["data"])
        except ValueError as e:
            raise GrabError(f"{e}\n{getattr(e, 'report', '')}\nGive the settings by hand instead: "
                            "--pool <region:identity-pool-id> (from someone who has them)")
    pools, apis = [], []
    for _, raw in md.literals():
        try:
            s = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if POOL_RE.match(s):
            pools.append(s)
        m = API_RE.match(s)
        if m:
            apis.append(m.group(0))
    if not pools:
        raise GrabError("No Cognito identity pool found in this APK's game code")
    found = {"pool": pools[0], "region": POOL_RE.match(pools[0]).group(1),
             "api": apis[0] if apis else DEFAULT_API}
    state["official"] = found
    STATE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    return found


# ── Official API (read-only) ────────────────────────────────────────────────

def _post(url: str, body: dict, headers: dict) -> tuple[int, str]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _cognito(region: str, target: str, payload: dict) -> dict:
    status, text = _post(f"https://cognito-identity.{region}.amazonaws.com/", payload, {
        "Content-Type": "application/x-amz-json-1.1",
        "X-Amz-Target": f"AWSCognitoIdentityService.{target}"})
    if status != 200:
        raise GrabError(f"Cognito {target} answered {status}: {text[:200]}")
    return json.loads(text)


def guest_credentials(settings: dict) -> dict:
    ident = _cognito(settings["region"], "GetId", {"IdentityPoolId": settings["pool"]})["IdentityId"]
    c = _cognito(settings["region"], "GetCredentialsForIdentity", {"IdentityId": ident})["Credentials"]
    return {"key": c["AccessKeyId"], "secret": c["SecretKey"], "token": c["SessionToken"]}


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def lambda_invoke(creds: dict, region: str, function: str, payload: dict) -> dict:
    """AWS Signature V4 Lambda Invoke (no boto3 needed)."""
    host = f"lambda.{region}.amazonaws.com"
    path = f"/2015-03-31/functions/{function}/invocations"
    body = json.dumps(payload).encode()
    now = dt.datetime.now(dt.timezone.utc)
    amz_date, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    headers = {"content-type": "application/json", "host": host, "x-amz-date": amz_date,
               "x-amz-security-token": creds["token"]}
    signed = ";".join(sorted(headers))
    canonical = "\n".join(["POST", path.replace(":", "%3A"), "",
                           "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)), signed,
                           hashlib.sha256(body).hexdigest()])
    scope = f"{date}/{region}/lambda/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = _sign(_sign(_sign(_sign(("AWS4" + creds["secret"]).encode(), date), region), "lambda"), "aws4_request")
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = (f"AWS4-HMAC-SHA256 Credential={creds['key']}/{scope}, "
                                f"SignedHeaders={signed}, Signature={signature}")
    req = urllib.request.Request(f"https://{host}{path}", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            outer = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise GrabError(f"Lambda answered {e.code}: {e.read()[:200]!r}")
    inner = outer.get("body")
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except ValueError:
            pass
    return {"statusCode": outer.get("statusCode"), "body": inner}


LINK_ERRORS = {
    "OUT_OF_ATTEMPTS": "Yeeps has rate-limited this account. Wait 15 to 30 minutes.",
    "INCORRECT_CODE": "Wrong 4-digit code. Make a fresh one in your headset and try again.",
    "BANNED": "The official game says this account is banned.",
}


class Official:
    def __init__(self, settings: dict, user: str, code: str, password: str = ""):
        if not re.fullmatch(r"\d{4}", code or ""):
            raise GrabError("--code must be the 4 digits from your headset")
        self.settings, self.password = settings, password
        api = settings["api"]
        status, text = _post(api + "/mobileLinkAccount", {
            "oculusID": user, "mobileCode": code, "linkVersion": 0, "mobilePassword": "",
            "password": password}, HEADERS)
        if status != 200:
            err = ""
            try:
                err = json.loads(text).get("err_type", "")
            except ValueError:
                pass
            raise GrabError(LINK_ERRORS.get(err, f"Sign-in refused ({status} {err or text[:120]})"))
        data = json.loads(text).get("data") or {}
        self.account, self.mobile_password = data.get("accountID"), data.get("mobilePassword")
        status, text = _post(api + "/mobileLogIntoAccount", {
            "accountID": self.account, "mobilePassword": self.mobile_password, "mobileID": uuid.uuid4().hex,
            "dataVersion": 2, "trueVersion": TRUE_VERSION, "propertiesToGet": ["displayName"],
            "nonce": str(random.randint(100000, 999999)), "hashBase": str(random.randint(1000, 9999)),
            "password": password}, HEADERS)
        if status != 200:
            raise GrabError(f"Sign-in step 2 refused ({status}): {text[:160]}")
        self.session = (json.loads(text).get("data") or {}).get("gameSessionID")
        if not self.session:
            raise GrabError("The official game gave no session")
        self.creds = guest_credentials(settings)
        print(f"Signed in to the official game as {user} ({self.account}).")

    def call(self, function: str, **extra) -> dict:
        if not function.startswith("fetch"):
            raise PermissionError(f"refused to call {function}: this tool only reads")
        payload = {"accountID": self.account, "gameSessionID": self.session,
                   "mobilePassword": self.mobile_password, "dataVersion": 2, "functionName": function,
                   "applicationVersion": TRUE_VERSION, **extra}
        time.sleep(0.4)                           # be gentle with the official servers
        r = lambda_invoke(self.creds, self.settings["region"], DISPATCHER, payload)
        if r["statusCode"] != 200:
            raise GrabError(f"{function} answered {r['statusCode']}: {str(r['body'])[:200]}")
        return (r["body"] or {}).get("data") or {}

    def world_rooms(self, world: str) -> list:
        data = self.call("fetchRoomMapData", roomMapKey=world, propertiesToGet=["uniqueID", "data", "version"])
        return [n for n in data.get("data") or [] if isinstance(n, dict)]

    ROOM_FIELDS = ["roomName", "themeKey", "dimensions", "floorDepth", "lobbyDirection",
                   "lastEditedSessionID", "lastEditedTerrainSessionID", "liquidType", "liquidLevel",
                   "liquidColor", "customLightingKey", "door_up", "door_down", "door_left", "door_right"]

    def room(self, room_key: str) -> dict:
        info = self.call("fetchRoomData", roomKey=room_key, propertiesToGet=self.ROOM_FIELDS)
        sid = info.get("lastEditedSessionID") or 0
        chunks, previous = [], None
        for offset in range(64):
            part = self.call("fetchMapData", roomKey=room_key, targetSessionID=sid, saveOffset=offset, isTerrain=0)
            save = part.get("saveData") or ""
            if not save or save == previous:
                break
            chunks.append({"saveData": save, "saveInternalStates": part.get("saveInternalStates") or "",
                           "mapDataVersion": part.get("mapDataVersion") or 3})
            previous = save
        terrain = {}
        tsid = info.get("lastEditedTerrainSessionID")
        if tsid:
            t = self.call("fetchMapData", roomKey=room_key, targetSessionID=tsid, saveOffset=0, isTerrain=1)
            terrain = {"terrainSaveData": t.get("saveData") or "", "terrainDataVersion": t.get("mapDataVersion") or 1}
        return {"roomKey": room_key, "info": info, "sessionID": sid, "chunks": chunks, "terrain": terrain}


# ── Into this server ─────────────────────────────────────────────────────────

def decode_blocks(chunks: list) -> list:
    from services.mapsync_decoder import decode_map
    blocks = []
    for c in chunks:
        try:
            blocks += decode_map(c["saveData"])
        except Exception:
            pass
    return blocks


async def store_room(grabbed: dict, local_key: str, dry_run: bool) -> dict:
    from services.db import globals_col, maps, rooms
    from services.dynamo_ops import _full_room
    blocks = decode_blocks(grabbed["chunks"])
    ov = await globals_col.find_one({"key": "valid_mapobject_keys"}, {"_id": 0, "value": 1})
    allow = set(ov["value"]) if ov and isinstance(ov.get("value"), list) else None
    unknown = sorted({str(b.get("name")) for b in blocks if allow is not None and b.get("name") not in allow})
    report = {"room": local_key, "from": grabbed["roomKey"], "blocks": len(blocks),
              "chunks": len(grabbed["chunks"]), "unknownKinds": unknown, "lossless": not unknown}
    if dry_run:
        return report
    info = grabbed["info"]
    dims = info.get("dimensions") or [80, 80, 80]
    existing = await rooms.find_one({"roomKey": local_key}, {"_id": 0})
    doc = existing or _full_room(local_key, info.get("roomName") or local_key, dims,
                                 theme=info.get("themeKey") or "suburb", lobby=info.get("lobbyDirection") or 1)
    for k in Official.ROOM_FIELDS:
        if k in info and info[k] not in (None, "") and not k.startswith("lastEdited"):
            doc[k] = info[k]
    session = int(time.time())
    if unknown:
        # Blocks this game version doesn't know would break the room: keep the rest.
        from services.map_import import import_map
        await rooms.update_one({"roomKey": local_key}, {"$set": {k: v for k, v in doc.items() if k != "_id"}},
                               upsert=True)
        result = await import_map(local_key, {"blocks": blocks})
        report["blocks"] = result["kept"]
        return report
    for i, chunk in enumerate(grabbed["chunks"]):
        await maps.update_one({"mapKey": f"{local_key}$map_{session}_save{i}"},
                              {"$set": {"mapKey": f"{local_key}$map_{session}_save{i}", "roomKey": local_key,
                                        **chunk}}, upsert=True)
    first = grabbed["chunks"][0] if grabbed["chunks"] else {
        "saveData": "U1BBTQMAAAAA", "saveInternalStates": "U1BBTQMAAAAA", "mapDataVersion": 3}
    await maps.update_one({"mapKey": f"{local_key}$current"}, {"$set": {
        "mapKey": f"{local_key}$current", "roomKey": local_key, **first, **grabbed["terrain"],
        "gameSessionID": session, "grabbedFrom": grabbed["roomKey"]}}, upsert=True)
    doc.update(lastEditedSessionID=session, previousEditedSessionID=session,
               lastValidSaveOffset=max(0, len(grabbed["chunks"]) - 1))
    if grabbed["terrain"]:
        doc["lastEditedTerrainSessionID"] = session
    await rooms.update_one({"roomKey": local_key}, {"$set": {k: v for k, v in doc.items() if k != "_id"}},
                           upsert=True)
    return report


def loader_json(grabbed: dict) -> dict:
    return {"ok": True, "roomKey": grabbed["roomKey"], "dimensions": grabbed["info"].get("dimensions"),
            "blocks": decode_blocks(grabbed["chunks"])}


def print_report(r: dict) -> None:
    line = f"  {r['from']} -> {r['room']}: {r['blocks']} blocks in {r['chunks']} chunk(s)"
    if r["unknownKinds"]:
        line += f"; left out kinds your game version lacks: {', '.join(r['unknownKinds'][:8])}"
    print(line)


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apk", help="an original Yeeps APK (needed once)")
    ap.add_argument("--user", required=True, help="your Meta username (as in Yeeps)")
    ap.add_argument("--code", required=True, help="the 4-digit code from your headset's Yeeps")
    ap.add_argument("--game-password", default=os.getenv("YEEPS_PASSWORD", ""),
                    help="only if the official sign-in asks for the game's client password")
    ap.add_argument("--pool", default="", help="the game's Cognito identity pool, if the APK can't be read")
    ap.add_argument("--api", default="", help="the game's API Gateway address (default: the known one)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", help="also write the blocks as YeepsMapLoader JSON")
    sub = ap.add_subparsers(dest="what", required=True)
    s = sub.add_parser("rooms", help="list a world's rooms")
    s.add_argument("--world", required=True, help="c_<CODE> or p_o_<account> (a world map key)")
    s = sub.add_parser("room", help="copy one room")
    s.add_argument("--room", required=True, help="the official room key, e.g. c_FREEBLOCKS_sandbox")
    s.add_argument("--into", help="your room to put it in (default: same key)")
    s = sub.add_parser("world", help="copy a whole community world")
    s.add_argument("--world", required=True, help="c_<CODE>")
    s.add_argument("--as", dest="as_name", help="local world code (default: the same code)")
    s.add_argument("--admin", default="", help="your account ID on your server, to be its admin")
    a = ap.parse_args()
    try:
        official = Official(game_settings(a.apk, a.pool, a.api), a.user, a.code, a.game_password)
        if a.what == "rooms":
            for n in official.world_rooms(a.world):
                print(f"  {n.get('roomKey') or '(doorway)':40} grid {n.get('gridPosition')} theme {n.get('themeKey')}")
            return 0
        if a.what == "room":
            grabbed = official.room(a.room)
            report = await store_room(grabbed, a.into or a.room, a.dry_run)
            print_report(report)
            if a.json:
                Path(a.json).write_text(json.dumps(loader_json(grabbed)), encoding="utf-8")
            print("Dry run: nothing changed." if a.dry_run else
                  "Copied. Players see it the next time they load that room.")
            return 0
        # Whole community world
        from services import community_worlds as cw
        name = cw.world_name(a.as_name or a.world)
        if not name or not a.world.startswith("c_"):
            raise GrabError("--world must be a community world key like c_FREEBLOCKS")
        nodes = official.world_rooms(a.world)
        rename = lambda k: f"c_{name}" + k[len(a.world):] if isinstance(k, str) and k.startswith(a.world) else k
        local_nodes = []
        for n in nodes:
            if not n.get("roomKey"):
                continue                 # 2.x clients reject a node without a roomKey
            m = {k: v for k, v in n.items() if k != "transitionKey"}
            m["roomKey"] = rename(n["roomKey"])
            if isinstance(m.get("passagewayLinks"), list):
                m["passagewayLinks"] = [{**l, "targetRoomKey": rename(l.get("targetRoomKey")),
                                         "targetRoomMapKey": rename(l.get("targetRoomMapKey"))}
                                        if isinstance(l, dict) else l for l in m["passagewayLinks"]]
            local_nodes.append(m)
        print(f"{a.world}: {len(local_nodes)} rooms")
        reports = []
        for n, original in zip(local_nodes, [n for n in nodes if n.get("roomKey")]):
            grabbed = official.room(original["roomKey"])
            reports.append(await store_room(grabbed, n["roomKey"], a.dry_run))
            print_report(reports[-1])
        if not a.dry_run:
            if await cw.find_world(name):
                print(f"World {name} already exists on your server: its rooms were updated.")
            else:
                await cw.create_world(name, a.admin, nodes=local_nodes, source=f"grabbed from {a.world}")
                print(f"Created world {name}. Players enter it with the code {name}.")
        return 0
    except (GrabError, PermissionError, ValueError) as e:
        print(f"Stopped: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
