"""Community worlds (c_<NAME>) stored on this server.

The Blaze server mirrored community worlds live from the official game; this
kit keeps them local instead. A world is a G2_RoomMap document (room_maps,
versionKey "c_<NAME>") carrying the same cw_* attributes the official backend
stores, plus one G2_Rooms document per room. Blocks are saved like any other
room (maps collection), so in-game building, the control panel and
tools/grab_map.py all work on them.

COMMUNITY_WORLDS in server/.env:
  open  (default) entering an unknown code in game creates that world; the
        player who entered it becomes its admin
  host  only worlds made in the control panel or grabbed with grab_map.py
  off   no community worlds

Who may save a world's rooms: its admin, its staff (cw_staffAccountIDs), the
host's MOD_STAFF and MAP_EDIT_ROLES holders, everyone while
UNLOCK_ALL_MODES=1, and everyone when the world's admin set cw_permissions to a
non-zero value in game. Everyone else's saves are acknowledged and dropped.
"""
import os
import re
import time
from datetime import datetime, timezone

from services.db import accounts, room_maps, rooms

MODE = (os.getenv("COMMUNITY_WORLDS") or "open").strip().lower()
NAME_RE = re.compile(r"^[A-Za-z0-9]{1,24}$")
KEY_RE = re.compile(r"^c_([A-Za-z0-9]{1,24})(?:_|$)")
FOREVER = "2099 01/01 00:00:00"


def enabled() -> bool:
    return MODE != "off"


def world_name(key_or_name: str) -> str:
    """"c_FOO_sandbox" / "c_FOO" / "FOO" -> "FOO" (upper case), "" if invalid."""
    s = str(key_or_name or "").strip()
    m = KEY_RE.match(s)
    if m:
        return m.group(1).upper()
    return s.upper() if NAME_RE.match(s) else ""


def world_key(name: str) -> str:
    return f"c_{world_name(name)}"


def name_from_body(body: dict) -> str:
    for field in ("worldName", "worldKey", "roomMapKey", "communityWorldName", "roomKey", "code"):
        value = body.get(field)
        if isinstance(value, str) and world_name(value):
            return world_name(value)
    return ""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y %m/%d %H:%M:%S")


def default_graph(key: str, main_theme: str = "suburb", sandbox_theme: str = "sandbox") -> list:
    """<key>_sandbox -> <key>, the private-world layout without its doorway
    node: the Blaze server found that 2.x clients reject a community world's
    whole room map when it holds a node with no roomKey."""
    from services.dynamo_ops import _sandbox_room_map
    nodes = _sandbox_room_map(key, main_theme=main_theme, sandbox_theme=sandbox_theme)["data"]
    return [n for n in nodes if n.get("roomKey")]


async def find_world(key_or_name: str) -> dict | None:
    """The stored world document, whatever letter case the code was typed in."""
    name = world_name(key_or_name)
    if not name:
        return None
    doc = await room_maps.find_one({"versionKey": f"c_{name}"}, {"_id": 0})
    if doc is None:
        doc = await room_maps.find_one({"cw_name": name}, {"_id": 0})
    return doc


async def create_world(name: str, admin_account_id: str = "", *, nodes: list | None = None,
                       description: str = "", source: str = "created", room_docs: list | None = None) -> dict:
    """Create a world (and its rooms). Refuses an existing name."""
    name = world_name(name)
    if not name:
        raise ValueError("World codes are 1 to 24 letters or digits")
    if await find_world(name):
        raise ValueError(f"A world called {name} already exists")
    key = f"c_{name}"
    graph = nodes if nodes else default_graph(key)
    doc = {
        "versionKey": key, "uniqueID": key, "version": 1, "data": graph, "cw_name": name,
        "cw_initialized": 1, "cw_adminAccountID": admin_account_id or "",
        "cw_staffAccountIDs": [], "cw_payout_staffAccountIDs": {}, "cw_payout_coins": {},
        "cw_staffPermissions": {}, "cw_isOfficial": 0, "cw_isLocked": 0,
        "cw_fuelExpireTimestamp": FOREVER, "cw_visits_total": 0, "cw_permissions": 0,
        "cw_category": "", "cw_description": description, "thumbnail_s3_uri": "",
        "worldRanking": 0, "worldCategory": "", "cw_source": source, "cw_createdAt": _now(),
    }
    await room_maps.insert_one(dict(doc))
    from services.dynamo_ops import _full_room
    for node in graph:
        rk = node.get("roomKey")
        if not rk or await rooms.find_one({"roomKey": rk}, {"_id": 1}):
            continue
        stored = next((r for r in room_docs or [] if r.get("roomKey") == rk), None)
        if stored is None:
            if rk.endswith("_sandbox"):
                stored = _full_room(rk, f"{name} Sandbox", [32, 80, 32],
                                    theme=node.get("themeKey") or "sandbox")
            else:
                stored = _full_room(rk, name.title(), [80, 80, 80],
                                    theme=node.get("themeKey") or "suburb", lobby=3)
        await rooms.insert_one(dict(stored))
    if admin_account_id:
        await accounts.update_one({"accountID": admin_account_id}, {"$addToSet": {"cw_admin": name}})
    print(f"[cw] created world {key} (admin {admin_account_id or '-'}, {source}, {len(graph)} nodes)")
    return doc


async def room_map_for(key: str) -> dict | None:
    """G2_RoomMap document for a c_ key typed in any case (None if unknown)."""
    doc = await find_world(key)
    if doc is None:
        return None
    return {**doc, "versionKey": key}


async def room_doc(room_key: str) -> dict | None:
    """G2_Rooms document for a room of a known world that has none stored."""
    world = await find_world(room_key)
    if world is None:
        return None
    stored = await rooms.find_one({"roomKey": room_key}, {"_id": 0})
    if stored:
        return stored
    from services.dynamo_ops import _full_room
    name = world["cw_name"]
    if room_key.endswith("_sandbox"):
        return _full_room(room_key, f"{name} Sandbox", [32, 80, 32])
    return _full_room(room_key, name.title(), [80, 80, 80], theme="suburb", lobby=3)


async def may_build(account_id: str, room_key: str) -> bool:
    world = await find_world(room_key)
    if world is None or not account_id:
        return False
    if account_id == world.get("cw_adminAccountID") or account_id in (world.get("cw_staffAccountIDs") or []):
        return True
    try:
        if int(world.get("cw_permissions") or 0) and not world.get("cw_isLocked"):
            return True
    except (TypeError, ValueError):
        pass
    from config import UNLOCK_ALL_MODES
    if UNLOCK_ALL_MODES:
        return True
    try:
        from handlers.moderation import MOD_STAFF
        if account_id in MOD_STAFF:
            return True
        from handlers.maps import MAP_EDIT_ROLES
        acc = await accounts.find_one({"accountID": account_id}, {"_id": 0, "roleKeys": 1})
        return bool(set((acc or {}).get("roleKeys") or []) & MAP_EDIT_ROLES)
    except Exception:
        return False


async def can_enter(body: dict) -> dict:
    """g2_cwGetCanEnter. Creates the world in "open" mode."""
    if not enabled():
        return {"canEnter": 0, "reason": "Community worlds are off on this server."}
    name = name_from_body(body)
    if not name:
        return {"canEnter": 0, "reason": "That is not a valid world code."}
    world = await find_world(name)
    account_id = str(body.get("accountID") or "")
    if world is None:
        if MODE != "open" or not account_id:
            return {"canEnter": 0, "reason": "There is no world with that code on this server."}
        try:
            world = await create_world(name, account_id)
        except ValueError as e:
            return {"canEnter": 0, "reason": str(e)}
    if world.get("cw_isLocked") and account_id != world.get("cw_adminAccountID") \
            and account_id not in (world.get("cw_staffAccountIDs") or []):
        return {"canEnter": 0, "reason": "This world is locked."}
    return {"canEnter": 1, "reason": ""}


async def track_visit(body: dict) -> None:
    name = name_from_body(body)
    if name:
        await room_maps.update_one({"versionKey": f"c_{name}"}, {"$inc": {"cw_visits_total": 1}})


async def edit_permissions(body: dict) -> bool:
    name = name_from_body(body)
    world = await find_world(name) if name else None
    if not world or str(body.get("accountID") or "") != world.get("cw_adminAccountID"):
        return False
    try:
        value = int(body.get("newPermissions", body.get("permissions", 0)) or 0)
    except (TypeError, ValueError):
        return False
    await room_maps.update_one({"versionKey": world["versionKey"]}, {"$set": {"cw_permissions": value}})
    return True


def _list_entry(doc: dict) -> dict:
    return {"worldName": doc.get("cw_name"), "worldKey": doc.get("versionKey"),
            "roomMapKey": doc.get("versionKey"), "description": doc.get("cw_description", ""),
            "category": doc.get("cw_category", ""), "visits": doc.get("cw_visits_total", 0),
            "adminAccountID": doc.get("cw_adminAccountID", ""), "isOfficial": doc.get("cw_isOfficial", 0),
            "thumbnail_s3_uri": doc.get("thumbnail_s3_uri", "")}


async def world_list(kind: str, category: str = "", limit: int = 50) -> dict:
    """Popular (most visits), featured (cw_isOfficial, optionally by category)
    and random lists of unlocked worlds."""
    query = {"cw_name": {"$exists": True}, "cw_isLocked": {"$ne": 1}}
    if kind == "featured":
        query["cw_isOfficial"] = 1
        if category:
            query["$or"] = [{"cw_category": category}, {"cw_category": ""}]
    docs = [d async for d in room_maps.find(query, {"_id": 0, "data": 0})]
    if kind == "random":
        import random
        random.shuffle(docs)
    else:
        docs.sort(key=lambda d: int(d.get("cw_visits_total") or 0), reverse=True)
    expire = datetime.fromtimestamp(time.time() + 600, timezone.utc).strftime("%Y %m/%d %H:%M:%S")
    return {"worlds": [_list_entry(d) for d in docs[:limit]], "expireTime": expire}


async def delete_world(name: str) -> dict:
    """Remove a world, its rooms and their saved blocks."""
    world = await find_world(name)
    if world is None:
        raise ValueError("No such world")
    key = world["versionKey"]
    from services.db import imported_maps, maps
    keys = [n.get("roomKey") for n in world.get("data") or [] if n.get("roomKey")]
    pattern = "^" + re.escape(key) + "(_|$)"
    await rooms.delete_many({"roomKey": {"$regex": pattern}})
    await maps.delete_many({"mapKey": {"$regex": pattern}})
    await imported_maps.delete_many({"roomKey": {"$regex": pattern}})
    await room_maps.delete_one({"versionKey": key})
    if world.get("cw_adminAccountID"):
        await accounts.update_one({"accountID": world["cw_adminAccountID"]},
                                  {"$pull": {"cw_admin": world["cw_name"]}})
    return {"deleted": key, "rooms": len(keys)}
