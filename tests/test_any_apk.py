"""Generic APK patching: il2cpp string literals, Photon settings layout and
symbol-based Blaze mod repointing, on small synthetic inputs."""
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

import apk_generic as ag  # noqa: E402
from buddy_apk import Elf  # noqa: E402

SERVER = 'https://host.example.org'
REALTIME = '11111111-2222-3333-4444-555555555555'
VOICE = '66666666-7777-8888-9999-000000000000'
OLD_RT = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
OLD_VOICE = 'bbbbbbbb-cccc-dddd-eeee-ffffffffffff'


def metadata(literals, version=29):
    blob = b''.join(literals)
    table, index = b'', 0
    for lit in literals:
        table += struct.pack('<Ii', len(lit), index)
        index += len(lit)
    header = 8 + 4 * 4 + 64                       # room for the rest of a header
    data = struct.pack('<II', ag.METADATA_SANITY, version)
    data += struct.pack('<4i', header, len(table), header + len(table), len(blob))
    data = data.ljust(header, b'\0') + table + blob + b'TAIL'
    return data


def unity_str(s):
    b = s.encode()
    return struct.pack('<i', len(b)) + b + b'\0' * (-len(b) % 4)


def photon_raw(with_fusion=True, region='eu'):
    head = b'\0' * 12 + b'\1\0\0\0' + b'\0' * 12 + unity_str('PhotonServerSettings')
    ids = [OLD_RT] + ([''] if with_fusion else []) + ['', OLD_VOICE, '']
    return head + b''.join(unity_str(v) for v in ids) + b'\1\0\0\0' + unity_str(region) + b'REST'


class MetadataTests(unittest.TestCase):
    def test_aws_literals_and_ids_are_repointed_without_moving_other_data(self):
        lits = [b'hello', b'https://abc123.execute-api.us-east-1.amazonaws.com/prod/',
                b'https://dynamodb.{Region}.amazonaws.com', OLD_RT.encode(), b'keep me']
        data = metadata(lits)
        out, changed = ag.patch_metadata(data, SERVER, {OLD_RT: REALTIME})
        self.assertEqual(len(changed), 3)
        md = ag.Metadata(out)
        self.assertEqual(md.literal(0), b'hello')
        self.assertEqual(md.literal(1), (SERVER + ag.PREFIX + '/prod/').encode())
        self.assertEqual(md.literal(2), (SERVER + ag.PREFIX).encode())
        self.assertEqual(md.literal(3), REALTIME.encode())
        self.assertEqual(md.literal(4), b'keep me')
        # Everything before the appended strings is untouched except the table.
        self.assertTrue(out.startswith(data[:md.table]))
        self.assertIn(b'TAIL', out)

    def test_encrypted_or_unknown_metadata_is_refused(self):
        with self.assertRaises(ValueError):
            ag.Metadata(b'\0' * 64)
        with self.assertRaises(ValueError):
            ag.Metadata(metadata([b'x'], version=39))

    def test_scan_reports_aws(self):
        found = ag.scan_metadata(metadata([b'https://lambda.us-east-1.amazonaws.com', b'x']))
        self.assertEqual(found['aws'], ['https://lambda.us-east-1.amazonaws.com'])


class PhotonLayoutTests(unittest.TestCase):
    def test_both_pun_layouts_parse_and_rewrite(self):
        for fusion in (True, False):
            raw = photon_raw(fusion)
            p = ag.parse_photon_settings(raw)
            self.assertEqual((p['realtime'], p['voice'], p['region']), (OLD_RT, OLD_VOICE, 'eu'))
            new = ag._rewrite(raw, [(p['realtime_at'], REALTIME), (p['voice_at'], VOICE),
                                    (p['region_at'], 'usw')])
            q = ag.parse_photon_settings(new)
            self.assertEqual((q['realtime'], q['voice'], q['region']), (REALTIME, VOICE, 'usw'))
            self.assertTrue(new.endswith(b'REST'))
            self.assertEqual(ag.mono_name(new), 'PhotonServerSettings')


class InspectTests(unittest.TestCase):
    def test_bundles_and_non_apks_are_explained(self):
        with tempfile.TemporaryDirectory() as tmp:
            x = Path(tmp, 'Yeeps.xapk')
            x.write_bytes(b'PK')
            self.assertEqual(ag.inspect_apk(x)['kind'], 'bundle')
            z = Path(tmp, 'split.apk')
            with zipfile.ZipFile(z, 'w') as zf:
                zf.writestr('base.apk', b'')
            self.assertEqual(ag.inspect_apk(z)['kind'], 'bundle')
            bad = Path(tmp, 'bad.apk')
            bad.write_bytes(b'not a zip')
            self.assertEqual(ag.inspect_apk(bad)['kind'], 'unknown')


SOURCE = r'''
__attribute__((used)) static const char* kSelfBase = "https://live.yeeps-tools.example/xxxxxxxxxxxxxxxxxx";
__attribute__((used)) static const char* kOurPhotonAppId = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
__attribute__((used)) static const char* kOurVoiceAppId = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff";
__attribute__((used)) static const char* kDevlogHost = "live.yeeps-tools.example";
__attribute__((used)) static void InstallRemoteClient() { asm volatile("nop"); }
extern "C" const char* server() { return kSelfBase; }
'''


@unittest.skipUnless(shutil.which('clang') and shutil.which('ld.lld'), 'needs clang and ld.lld')
class BlazeNativeTests(unittest.TestCase):
    def test_symbols_are_repointed_into_a_new_segment(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, lib = Path(tmp, 'mod.cpp'), Path(tmp, 'libmod.so')
            src.write_text(SOURCE)
            subprocess.run(['clang', '--target=aarch64-linux-gnu', '-shared', '-fPIC', '-nostdlib', '-O1',
                            '-fuse-ld=lld', '-Wl,--build-id', '-Wl,-z,max-page-size=16384',
                            '-o', str(lib), str(src)], check=True)
            data = lib.read_bytes()
            out, changed = ag.patch_blaze_native(data, SERVER, REALTIME, VOICE)
        elf = Elf(out)
        self.assertEqual(elf.pointer_string('_ZL9kSelfBase'), SERVER + '/xxxxxxxxxxxxxxxxxx')
        self.assertEqual(elf.pointer_string('_ZL15kOurPhotonAppId'), REALTIME)
        self.assertEqual(elf.pointer_string('_ZL14kOurVoiceAppId'), VOICE)
        self.assertEqual(elf.pointer_string('_ZL11kDevlogHost'), 'host.example.org')
        self.assertNotIn(b'live.yeeps-tools.example', out)
        off = elf.offset(elf.symbols['_ZL19InstallRemoteClientv'][0])
        self.assertEqual(out[off:off + 4], bytes.fromhex('c0035fd6'))
        loads = [h for h in elf.programs if h[0] == 1]
        self.assertTrue(all(h[7] >= 0x4000 or h[7] == 0 for h in loads[-1:]))
        self.assertIn('off:InstallRemoteClientv', changed)
        with self.assertRaises(ValueError):
            ag.patch_blaze_native(data, SERVER, OLD_RT, VOICE)


if __name__ == '__main__':
    unittest.main()


class LocateTests(unittest.TestCase):
    def _apk(self, tmp, files):
        path = Path(tmp, 'g.apk')
        with zipfile.ZipFile(path, 'w') as z:
            for name, data in files.items():
                z.writestr(name, data)
        return zipfile.ZipFile(path)

    def test_plain_xor_moved_and_hidden(self):
        plain = metadata([b'https://lambda.us-west-1.amazonaws.com', b'keep'])
        with tempfile.TemporaryDirectory() as tmp:
            with self._apk(tmp, {ag.METADATA: plain}) as z:
                self.assertEqual(ag.locate_metadata(z)['key'], b'')
            for key in (b'\x5a', b'\x13\x37', b'k3y!', b'8bytekey'):
                scrambled = ag._xor(plain, key)
                with self._apk(tmp, {ag.METADATA: scrambled}) as z:
                    found = ag.locate_metadata(z)
                    self.assertEqual(found['data'], plain)
                    out, changed = ag.patch_located(found, SERVER)
                # Written back scrambled with the same key, and it unscrambles to the patched table.
                md = ag.Metadata(ag._xor(out, found['key']))
                self.assertEqual(md.literal(0), (SERVER + ag.PREFIX).encode())
                self.assertEqual(md.literal(1), b'keep')
            big = plain + b'\0' * (1 << 20)
            with self._apk(tmp, {ag.METADATA: os.urandom(4096), 'assets/bin/Data/Managed/x.bin': big}) as z:
                self.assertEqual(ag.locate_metadata(z)['entry'], 'assets/bin/Data/Managed/x.bin')
            with self._apk(tmp, {ag.METADATA: os.urandom(4096)}) as z:
                with self.assertRaises(ag.MetadataError) as err:
                    ag.locate_metadata(z)
                self.assertIn('entropy', err.exception.report)


def metadata_v39(literals):
    """A minimal Unity 6 (v39) metadata: 31 (offset, size, count) triplets."""
    blob = b''.join(literals)
    bounds, at = [0], 0
    for lit in literals:
        at += len(lit)
        bounds.append(at)
    table = struct.pack(f'<{len(bounds)}I', *bounds)
    head = 8 + 12 * 31
    data = bytearray(head) + table + blob + b'REST'
    struct.pack_into('<II', data, 0, ag.METADATA_SANITY, 39)
    struct.pack_into('<iii', data, 8, head, len(table), len(bounds))
    struct.pack_into('<iii', data, 20, head + len(table), len(blob), len(blob))
    struct.pack_into('<iii', data, 32, head + len(table) + len(blob), 4, 4)
    return bytes(data)


class V39Tests(unittest.TestCase):
    def test_unity6_literals_are_rebuilt(self):
        lits = [b'a', b'https://abc123.execute-api.us-west-1.amazonaws.com/prod', b'', b'last one']
        out, changed = ag.patch_metadata(metadata_v39(lits), SERVER)
        self.assertEqual(len(changed), 1)
        md = ag.Metadata(out)
        self.assertEqual([md.literal(i) for i in range(4)],
                         [b'a', (SERVER + ag.PREFIX + '/prod').encode(), b'', b'last one'])
        # The next section's entry and bytes are untouched.
        self.assertEqual(struct.unpack_from('<iii', out, 32), struct.unpack_from('<iii', metadata_v39(lits), 32))
        self.assertIn(b'REST', out)

    def test_decryptor_loads(self):
        try:
            import capstone  # noqa: F401
        except ImportError:
            self.skipTest('capstone not installed')
        import metadata_decrypt
        with self.assertRaises(ValueError):
            metadata_decrypt.decrypt(os.urandom(4096), b'\x7fELF' + b'\x02\x01' + b'\0' * 200)
