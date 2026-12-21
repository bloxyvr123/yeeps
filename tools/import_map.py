#!/usr/bin/env python3
"""Put a map into one of your server's rooms.

    python tools/import_map.py --room official_1 map.json
    python tools/import_map.py --room official_1 map.json --dry-run

map.json is a room's block list from YeepsMapLoader: the relay's /map reply
{ok, roomKey, dimensions, blocks:[{name,x,y,z,fwd,up,color,owner}, ...]}, or just
the blocks array. Blocks this game version doesn't have, or that sit outside a
room, are left out. The server reads the same database (server/.env), so it can
keep running: players see the new map the next time they load the room.
The control panel (/panel, Maps) does the same from a browser.
"""
import argparse
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("map", help="the map JSON file")
    ap.add_argument("--room", help="room key, e.g. official_1 (default: the roomKey in the file)")
    ap.add_argument("--dry-run", action="store_true", help="only report what would be imported")
    a = ap.parse_args()
    from services.map_import import import_map
    raw = json.load(open(a.map, encoding="utf-8"))
    try:
        r = await import_map(a.room, raw, a.dry_run)
    except ValueError as e:
        print(e)
        return 1
    if not r["roomExists"]:
        print(f"Warning: there's no room {r['roomKey']!r} in the database (check the key).")
    print(f"{r['roomKey']} ({r['roomName'] or '?'}): {r['kept']} of {r['total']} blocks"
          + (f"; left out {len(r['unknownKinds'])} kinds this game doesn't have, e.g. "
             f"{', '.join(r['unknownKinds'][:8])}" if r["unknownKinds"] else ""))
    if r["imported"]:
        print("Imported. Players see it the next time they load that room.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
