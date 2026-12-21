"""Phone-app sign-in and locally stored community worlds, against the Mongo test double."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
os.environ['CLIENT_PROFILE'] = 'buddy232'

from mongomock_motor import AsyncMongoMockClient  # noqa: E402
import services.db as storage  # noqa: E402

if not isinstance(storage.client, AsyncMongoMockClient):
    storage.client = AsyncMongoMockClient()
    storage.db = storage.client['buddy_tests']
    for attr in ['accounts', 'rooms', 'room_maps', 'maps', 'player_statuses',
                 'bundles', 'debug_logs', 'imported_maps']:
        setattr(storage, attr, storage.db[attr])
    storage.globals_col = storage.db['globals']
    for table, key in storage.TABLE_KEY_FIELDS.items():
        collection = {'accountID': 'accounts', 'roomKey': 'rooms', 'versionKey': 'room_maps',
                      'mapKey': 'maps', 'key': 'globals_col', 'bundleKey': 'bundles'}[key]
        if table == 'G2_PlayerStatuses':
            collection = 'player_statuses'
        storage.TABLE_MAP[table] = getattr(storage, collection)

from seed.load_world import load_world  # noqa: E402


class _Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from services import community_worlds, mobile, device_auth
        from handlers import maps as map_handlers, rooms as room_handlers
        for module, names in ((community_worlds, ('accounts', 'rooms', 'room_maps')),
                              (mobile, ('accounts',)),
                              (map_handlers, ('maps', 'rooms', 'accounts')),
                              (room_handlers, ('rooms', 'room_maps'))):
            for name in names:
                if hasattr(module, name):
                    self.enterContext(patch.object(module, name, getattr(storage, name)))
        for name in await storage.db.list_collection_names():
            await storage.db[name].delete_many({})
        device_auth._cache.clear()
        await load_world()


class MobileTests(_Base):
    async def test_link_once_then_login_and_dispatcher(self):
        from handlers.login import handle_login
        from services import mobile
        await handle_login({'accountID': 'o_phone', 'oculusID': 'PhoneUser', '_clientIP': '127.0.0.1',
                            '_deviceKey': 'b' * 64, 'trueVersion': '2.32.0-buddy'})
        code = await mobile.code_for('o_phone')
        wrong = await mobile.link({'oculusID': 'PhoneUser', 'mobileCode': '0000'})
        self.assertEqual(wrong['err_type'], 'INCORRECT_CODE')
        linked = await mobile.link({'oculusID': 'phoneuser', 'mobileCode': code})
        password = linked['data']['mobilePassword']
        self.assertEqual(linked['data']['accountID'], 'o_phone')
        # The code works once.
        again = await mobile.link({'oculusID': 'PhoneUser', 'mobileCode': code})
        self.assertIn('err_type', again)
        bad = await mobile.login({'accountID': 'o_phone', 'mobilePassword': 'nope'})
        self.assertEqual(bad['err_type'], 'INVALID_CREDENTIALS')
        ok = await mobile.login({'accountID': 'o_phone', 'mobilePassword': password,
                                 'mobileID': 'x', 'propertiesToGet': ['displayName']})
        self.assertEqual(ok['data']['accountID'], 'o_phone')
        self.assertTrue(ok['data']['gameSessionID'])
        doc = await storage.accounts.find_one({'accountID': 'o_phone'})
        self.assertNotIn(password, str(doc))

    async def test_wrong_codes_lock_out(self):
        from services import mobile
        await storage.accounts.insert_one({'accountID': 'o_lock', 'displayName': 'Lock', 'mobileCode': '1234'})
        results = [await mobile.link({'oculusID': 'Lock', 'mobileCode': '9999'}) for _ in range(6)]
        self.assertEqual(results[-1]['err_type'], 'OUT_OF_ATTEMPTS')
        right = await mobile.link({'oculusID': 'Lock', 'mobileCode': '1234'})
        self.assertEqual(right['err_type'], 'OUT_OF_ATTEMPTS')


class CommunityWorldTests(_Base):
    async def test_open_mode_creates_world_and_serves_rooms(self):
        from services import community_worlds as cw
        from handlers.rooms import handle_room_data, handle_room_map_data
        from services.dynamo_ops import handle_get_item
        import json
        r = await cw.can_enter({'accountID': 'o_admin', 'worldName': 'fun1'})
        self.assertEqual(r['canEnter'], 1)
        world = await cw.find_world('c_FUN1_sandbox')
        self.assertEqual(world['cw_adminAccountID'], 'o_admin')
        admin = await storage.accounts.find_one({'accountID': 'o_admin'})
        self.assertIsNone(admin)                     # no account doc to update yet: fine
        graph = (await handle_room_map_data({'roomMapKey': 'c_FUN1'}))['data']
        keys = [n.get('roomKey') for n in graph['data']]
        self.assertIn('c_FUN1_sandbox', keys)
        room = await handle_room_data({'roomKey': 'c_FUN1_sandbox', 'propertiesToGet': ['isCreative', 'dimensions']})
        self.assertEqual(room['isCreative'], 1)
        text, _ = await handle_get_item({'TableName': 'G2_RoomMap', 'Key': {'versionKey': {'S': 'c_FUN1'}},
                                         'AttributesToGet': ['cw_adminAccountID', 'cw_isLocked', 'data']})
        item = json.loads(text)['Item']
        self.assertEqual(item['cw_adminAccountID'], {'S': 'o_admin'})

    async def test_saves_only_from_builders(self):
        from services import community_worlds as cw
        from handlers.maps import handle_save_room_map
        await cw.create_world('BUILD', 'o_admin')
        save = {'roomKey': 'c_BUILD_sandbox', 'mapData': 'U1BBTQMAAAAA', 'mapDataVersion': 3,
                'gameSessionID': 5}
        await handle_save_room_map({**save, 'accountID': 'o_guest'})
        self.assertIsNone(await storage.maps.find_one({'mapKey': 'c_BUILD_sandbox$current'}))
        await handle_save_room_map({**save, 'accountID': 'o_admin'})
        self.assertIsNotNone(await storage.maps.find_one({'mapKey': 'c_BUILD_sandbox$current'}))

    async def test_lists_lock_and_delete(self):
        from services import community_worlds as cw
        await cw.create_world('ONE', 'o_a')
        await cw.create_world('TWO', 'o_b')
        await cw.track_visit({'worldName': 'TWO'})
        popular = await cw.world_list('popular')
        self.assertEqual([w['worldName'] for w in popular['worlds']], ['TWO', 'ONE'])
        await storage.room_maps.update_one({'versionKey': 'c_ONE'}, {'$set': {'cw_isLocked': 1}})
        self.assertEqual((await cw.can_enter({'accountID': 'o_x', 'worldName': 'ONE'}))['canEnter'], 0)
        self.assertEqual((await cw.can_enter({'accountID': 'o_a', 'worldName': 'ONE'}))['canEnter'], 1)
        await cw.delete_world('TWO')
        self.assertIsNone(await cw.find_world('TWO'))
        self.assertIsNone(await storage.rooms.find_one({'roomKey': 'c_TWO_sandbox'}))


if __name__ == '__main__':
    unittest.main()
