"""Put a host-provided map (YeepsMapLoader JSON) into one of the rooms.

Shared by tools/import_map.py and the control panel. Only block kinds this
game version has (globals valid_mapobject_keys) and coordinates inside a room's
grid are kept: one corrupt block breaks the whole room."""
import time
from datetime import datetime, timezone

from services.db import globals_col, imported_maps, rooms


async def import_map(room_key: str, raw, dry_run: bool = False) -> dict:
    from services.mapsync_serializer import extract_blocks, serialize_blocks_spam
    from services.role_locks import DISABLED_PATTERNS

    room_key = (room_key or (raw.get("roomKey") if isinstance(raw, dict) else "") or "").strip()
    if not room_key:
        raise ValueError("Give the room key (e.g. official_1)")
    if room_key.startswith("c_"):
        raise ValueError("Community worlds aren't part of this server")
    room = await rooms.find_one({"roomKey": room_key}, {"_id": 0, "roomName": 1})
    blocks = extract_blocks(raw)
    ov = await globals_col.find_one({"key": "valid_mapobject_keys"}, {"_id": 0, "value": 1})
    allow = set(ov["value"]) if ov and isinstance(ov.get("value"), list) else None
    unknown, kept = set(), []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        name = str(b.get("name") or b.get("key") or "")
        if (allow is not None and name not in allow) or name in DISABLED_PATTERNS:
            unknown.add(name)
            continue
        try:
            if not all(0 <= int(b.get(ax, 0)) < 256 for ax in ("x", "y", "z")):
                continue
        except (TypeError, ValueError):
            continue
        kept.append(b)
    try:
        from services.map_owners import default_block_owners
        await default_block_owners(kept)          # blocks of unknown players -> DEFAULT_MAP_OWNER
    except Exception as e:
        print(f"(owner check skipped: {e})")
    result = {"roomKey": room_key, "roomName": (room or {}).get("roomName") or "",
              "roomExists": bool(room), "total": len(blocks), "kept": len(kept),
              "unknownKinds": sorted(unknown)[:50], "imported": False}
    if dry_run:
        return result
    doc = {
        "roomKey": room_key,
        "blocks": kept,
        "blockCount": len(kept),
        "dimensions": raw.get("dimensions") if isinstance(raw, dict) else None,
        "saveData": serialize_blocks_spam(kept),
        "importedAt": datetime.now(timezone.utc).strftime("%Y %m/%d %H:%M:%S"),
    }
    await imported_maps.update_one({"roomKey": room_key}, {"$set": doc}, upsert=True)
    # A new edit session: the game asks for this session's map, finds no in-game
    # save for it, and gets the imported map. Must stay an int (a string here makes
    # the game fail to load).
    await rooms.update_one({"roomKey": room_key}, {"$set": {"lastEditedSessionID": int(time.time())}})
    result["imported"] = True
    return result
