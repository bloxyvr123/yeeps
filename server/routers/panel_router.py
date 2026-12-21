"""TrassEngine control panel: a small web page for the host at /panel.

Sign-in is the ADMIN_PASSWORD from server/.env (created on first run; "off"
turns the panel off). Everything here writes Mongo directly, the same way the
command-line tools do; it never goes through the game API.
"""
import hashlib
import hmac
import os
import re
import time
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from services.db import accounts, db, rooms

router = APIRouter()
PAGE = Path(__file__).resolve().parents[1] / "static" / "panel.html"
COOKIE = "trass_panel"
ROOM_FLAGS = ("isCreative", "noSave", "isModeLocked", "isFreebuild", "isOfficial", "isSolo")
HIDDEN = re.compile(r"(?i)(secret|session|token|password|mobile|devicekey|accesskey|attest|^lastip|recentips)")
_fails: dict = {}


def _password() -> str:
    pw = (os.getenv("ADMIN_PASSWORD") or "").strip()
    return "" if pw.lower() == "off" else pw


def _token(pw: str) -> str:
    return hmac.new(pw.encode(), b"trassengine-panel", hashlib.sha256).hexdigest()


def _authed(request: Request) -> bool:
    pw = _password()
    return bool(pw) and hmac.compare_digest(request.cookies.get(COOKIE, ""), _token(pw))


def _deny():
    return JSONResponse({"error": "Sign in first"}, status_code=401)


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
async def page():
    if not _password():
        return HTMLResponse("The control panel is off (ADMIN_PASSWORD=off in server/.env).", status_code=404)
    return HTMLResponse(PAGE.read_text(encoding="utf-8"))


@router.post("/api/login")
async def login(request: Request):
    from services.ip_bans import client_ip
    ip = client_ip(request) or "?"
    now = time.time()
    recent = [t for t in _fails.get(ip, []) if now - t < 300]
    if len(recent) >= 8:
        return JSONResponse({"error": "Too many wrong passwords; wait 5 minutes"}, status_code=429)
    body = await request.json()
    pw = _password()
    if not pw or not hmac.compare_digest(str(body.get("password") or ""), pw):
        _fails[ip] = recent + [now]
        return JSONResponse({"error": "Wrong password (ADMIN_PASSWORD in server/.env)"}, status_code=403)
    _fails.pop(ip, None)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE, _token(pw), httponly=True, samesite="strict", max_age=30 * 86400)
    return resp


@router.post("/api/logout")
async def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


@router.get("/api/overview")
async def overview(request: Request):
    if not _authed(request):
        return _deny()
    import config
    from services.kick import online_account_ids
    try:
        await db.command("ping")
        database = "ok"
    except Exception as e:
        database = f"unavailable: {e}"
    tunnel = ""
    try:
        tunnel = (Path(__file__).resolve().parents[1] / "tunnel_url.txt").read_text().strip()
    except OSError:
        pass
    return {
        "database": database, "dbName": config.DB_NAME, "profile": config.CLIENT_PROFILE,
        "clientVersion": config.REQUIRED_CLIENT_VERSION, "port": config.SERVER_PORT,
        "players": await accounts.count_documents({}), "rooms": await rooms.count_documents({}),
        "online": len(await online_account_ids()), "tunnel": tunnel,
        "unlockAllModes": config.UNLOCK_ALL_MODES,
    }


@router.get("/api/players")
async def players(request: Request, q: str = "", limit: int = 50):
    if not _authed(request):
        return _deny()
    query = {}
    if q.strip():
        pattern = re.escape(q.strip())
        query = {"$or": [{"accountID": {"$regex": pattern, "$options": "i"}},
                         {"displayName": {"$regex": pattern, "$options": "i"}}]}
    fields = {"_id": 0, "accountID": 1, "displayName": 1, "roleKeys": 1, "adminBlocked": 1,
              "isPermabanned": 1, "banReason": 1, "lastClientVersion": 1}
    out = []
    async for a in accounts.find(query, fields).sort("_id", -1).limit(max(1, min(limit, 200))):
        out.append(a)
    return {"players": out}


@router.get("/api/player/{account_id}")
async def player(request: Request, account_id: str):
    if not _authed(request):
        return _deny()
    doc = await accounts.find_one({"accountID": account_id}, {"_id": 0})
    if not doc:
        return JSONResponse({"error": "No such player"}, status_code=404)
    shown = {}
    for k, v in doc.items():
        if HIDDEN.search(k):
            continue
        if k == "ownedPatterns" and isinstance(v, list):
            shown[k] = f"{len(v)} items"
            continue
        shown[k] = v
    return {"player": shown}


@router.post("/api/player/{account_id}")
async def player_action(request: Request, account_id: str):
    if not _authed(request):
        return _deny()
    body = await request.json()
    action = body.get("action")
    reason = str(body.get("reason") or "").strip()
    if not await accounts.find_one({"accountID": account_id}, {"_id": 1}):
        return JSONResponse({"error": "No such player"}, status_code=404)
    if action == "ban":
        await accounts.update_one({"accountID": account_id}, {
            "$set": {"adminBlocked": 1, "blockReason": reason or "Banned by the host",
                     "banReason": reason or "Banned by the host", "banCategory": "blocked",
                     "banExpireTimestamp": "", "shouldForceRefresh": 1},
            "$inc": {"banCount": 1}})
    elif action == "unban":
        await accounts.update_one({"accountID": account_id}, {
            "$set": {"adminBlocked": 0, "isPermabanned": 0, "banReason": "", "blockReason": "",
                     "banExpireTimestamp": "", "shouldForceRefresh": 1}})
    elif action == "kick":
        from services.kick import kick_account
        await kick_account(account_id, reason)
    elif action == "reset_headset":
        from services import device_auth
        await device_auth.reset(account_id)
    elif action == "set_roles":
        roles = sorted({r.strip() for r in body.get("roles") or [] if isinstance(r, str) and r.strip()})
        await accounts.update_one({"accountID": account_id},
                                  {"$set": {"roleKeys": roles, "shouldForceRefresh": 1}})
        try:
            from services.role_locks import set_blaze_holder
            await set_blaze_holder(account_id, "blaze" in roles)
        except Exception as e:
            print(f"[panel] blaze holder update failed: {e}")
    elif action == "sign_out_phones":
        from services import mobile
        await mobile.revoke(account_id)
    elif action == "rename":
        name = str(body.get("name") or "").strip()
        if not 1 <= len(name) <= 24:
            return JSONResponse({"error": "Names are 1 to 24 characters"}, status_code=400)
        await accounts.update_one({"accountID": account_id},
                                  {"$set": {"displayName": name, "shouldForceRefresh": 1}})
    else:
        return JSONResponse({"error": "Unknown action"}, status_code=400)
    print(f"[panel] {action} {account_id}")
    return {"ok": True}


@router.post("/api/kick_all")
async def kick_everyone(request: Request):
    if not _authed(request):
        return _deny()
    from services.kick import kick_all
    body = await request.json()
    return {"kicked": len(await kick_all(str(body.get("reason") or "")))}


@router.get("/api/rooms")
async def room_list(request: Request):
    if not _authed(request):
        return _deny()
    fields = {"_id": 0, "roomKey": 1, "roomName": 1, **{f: 1 for f in ROOM_FLAGS}}
    out = [r async for r in rooms.find({"roomKey": {"$not": {"$regex": "^(p_|c_)"}}}, fields).sort("roomKey", 1)]
    return {"rooms": out, "flags": ROOM_FLAGS}


@router.post("/api/room/{room_key}")
async def room_update(request: Request, room_key: str):
    if not _authed(request):
        return _deny()
    body = await request.json()
    changes = {k: (1 if v in (1, True, "1") else 0) for k, v in body.items() if k in ROOM_FLAGS}
    if not changes:
        return JSONResponse({"error": "Nothing to change"}, status_code=400)
    res = await rooms.update_one({"roomKey": room_key}, {"$set": changes})
    if not res.matched_count:
        return JSONResponse({"error": "No such room"}, status_code=404)
    print(f"[panel] room {room_key}: {changes}")
    return {"ok": True}


@router.post("/api/map/import")
async def map_import(request: Request):
    if not _authed(request):
        return _deny()
    body = await request.json()
    from services.map_import import import_map
    try:
        return await import_map(str(body.get("roomKey") or ""), body.get("map"), bool(body.get("dryRun")))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.get("/api/worlds")
async def worlds(request: Request):
    if not _authed(request):
        return _deny()
    from services import community_worlds as cw
    fields = {"_id": 0, "versionKey": 1, "cw_name": 1, "cw_adminAccountID": 1, "cw_staffAccountIDs": 1,
              "cw_isLocked": 1, "cw_isOfficial": 1, "cw_visits_total": 1, "cw_description": 1,
              "cw_source": 1, "cw_permissions": 1, "data.roomKey": 1}
    out = [d async for d in db["room_maps"].find({"cw_name": {"$exists": True}}, fields).sort("cw_name", 1)]
    for d in out:
        d["rooms"] = [n.get("roomKey") for n in d.pop("data", []) if n.get("roomKey")]
    return {"worlds": out, "mode": cw.MODE}


@router.post("/api/world")
async def world_action(request: Request):
    if not _authed(request):
        return _deny()
    from services import community_worlds as cw
    body = await request.json()
    action, name = body.get("action"), str(body.get("name") or "")
    try:
        if action == "create":
            await cw.create_world(name, str(body.get("admin") or "").strip(),
                                  description=str(body.get("description") or ""))
        elif action == "delete":
            return {"ok": True, **await cw.delete_world(name)}
        else:
            world = await cw.find_world(name)
            if not world:
                raise ValueError("No such world")
            key = world["versionKey"]
            if action in ("lock", "unlock"):
                change = {"$set": {"cw_isLocked": 1 if action == "lock" else 0}}
            elif action in ("feature", "unfeature"):
                change = {"$set": {"cw_isOfficial": 1 if action == "feature" else 0}}
            elif action == "set_admin":
                change = {"$set": {"cw_adminAccountID": str(body.get("admin") or "").strip()}}
            elif action == "set_staff":
                staff = sorted({s.strip() for s in body.get("staff") or [] if isinstance(s, str) and s.strip()})
                change = {"$set": {"cw_staffAccountIDs": staff}}
            elif action == "open_building":
                change = {"$set": {"cw_permissions": 1 if body.get("on") else 0}}
            else:
                raise ValueError("Unknown action")
            await db["room_maps"].update_one({"versionKey": key}, change)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    print(f"[panel] world {action} {name}")
    return {"ok": True}
