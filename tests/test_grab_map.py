"""tools/grab_map.py offline parts: reading sign-in settings from an APK and
storing a copied room (byte for byte, or filtered when it has unknown blocks)."""
import base64
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
import test_mobile_and_worlds as shared  # noqa: E402  (installs the Mongo test double)
sys.path.insert(0, str(ROOT / 'tools'))
import grab_map  # noqa: E402
import test_any_apk  # noqa: E402
import apk_generic as ag  # noqa: E402

storage = shared.storage
POOL = 'us-west-1:12345678-1234-1234-1234-123456789abc'


class SettingsTests(unittest.TestCase):
    def test_pool_and_api_are_read_from_the_apk(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp, 'y.apk')
            md = test_any_apk.metadata([b'x', POOL.encode(), b'https://abcdef1234.execute-api.us-west-1.amazonaws.com/x'])
            with zipfile.ZipFile(apk, 'w') as z:
                z.writestr(ag.METADATA, md)
            with patch.object(grab_map, 'STATE', Path(tmp, 'state.json')):
                s = grab_map.game_settings(str(apk))
                self.assertEqual(s, {'pool': POOL, 'region': 'us-west-1',
                                     'api': 'https://abcdef1234.execute-api.us-west-1.amazonaws.com'})
                self.assertEqual(grab_map.game_settings(None)['pool'], POOL)

    def test_only_fetch_functions_are_sent(self):
        o = grab_map.Official.__new__(grab_map.Official)
        with self.assertRaises(PermissionError):
            o.call('saveRoomMapCompressed')


class StoreTests(shared._Base):
    async def test_known_blocks_are_copied_byte_for_byte(self):
        from services.mapsync_serializer import serialize_blocks_spam
        from services.db import globals_col
        ok = (await globals_col.find_one({'key': 'valid_mapobject_keys'}))['value'][0]
        blob = serialize_blocks_spam([{'name': ok, 'x': 1, 'y': 2, 'z': 3, 'fwd': 4, 'up': 2, 'color': '', 'owner': ''}])
        grabbed = {'roomKey': 'c_REAL_sandbox', 'sessionID': 77,
                   'info': {'dimensions': [32, 80, 32], 'roomName': 'Real', 'themeKey': 'sandbox'},
                   'chunks': [{'saveData': blob, 'saveInternalStates': 'U1BBTQMAAAAA', 'mapDataVersion': 3}],
                   'terrain': {}}
        with patch('services.db.maps', storage.maps), patch('services.db.rooms', storage.rooms):
            report = await grab_map.store_room(grabbed, 'official_1', False)
        self.assertTrue(report['lossless'])
        room = await storage.rooms.find_one({'roomKey': 'official_1'})
        sid = room['lastEditedSessionID']
        self.assertIsInstance(sid, int)
        chunk = await storage.maps.find_one({'mapKey': f'official_1$map_{sid}_save0'})
        self.assertEqual(chunk['saveData'], blob)
        from handlers.maps import handle_fetch_map_data
        served = await handle_fetch_map_data({'roomKey': 'official_1', 'targetSessionID': sid, 'saveOffset': 0})
        self.assertEqual(served['saveData'], blob)


if __name__ == '__main__':
    unittest.main()
