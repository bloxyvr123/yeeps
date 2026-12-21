"""TrassEngine server additions: proxy header trust and the panel's guard."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
os.environ.setdefault('CLIENT_PROFILE', 'buddy232')

from services.ip_bans import client_ip  # noqa: E402


def request(peer, **headers):
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)


class ClientIpTests(unittest.TestCase):
    def test_tunnel_headers_trusted_only_from_this_pc(self):
        self.assertEqual(client_ip(request('127.0.0.1', **{'cf-connecting-ip': '203.0.113.7'})), '203.0.113.7')
        self.assertEqual(client_ip(request('127.0.0.1', **{'x-forwarded-for': '198.51.100.2, 10.0.0.1'})),
                         '198.51.100.2')
        # A player on the LAN or internet cannot pick their own address.
        self.assertEqual(client_ip(request('192.168.1.40', **{'x-forwarded-for': '1.2.3.4'})), '192.168.1.40')
        self.assertEqual(client_ip(request('203.0.113.9', **{'cf-connecting-ip': '1.2.3.4'})), '203.0.113.9')

    def test_hosted_proxy_opt_in(self):
        os.environ['TRUST_PROXY_HEADERS'] = '1'
        try:
            self.assertEqual(client_ip(request('10.0.0.5', **{'x-forwarded-for': '198.51.100.2'})), '198.51.100.2')
        finally:
            os.environ.pop('TRUST_PROXY_HEADERS')


class PanelGuardTests(unittest.TestCase):
    def test_cookie_must_match_password(self):
        from routers import panel_router as panel
        os.environ['ADMIN_PASSWORD'] = 'secret-pw'
        try:
            good = SimpleNamespace(cookies={panel.COOKIE: panel._token('secret-pw')})
            bad = SimpleNamespace(cookies={panel.COOKIE: panel._token('other')})
            self.assertTrue(panel._authed(good))
            self.assertFalse(panel._authed(bad))
            os.environ['ADMIN_PASSWORD'] = 'off'
            self.assertFalse(panel._authed(good))
        finally:
            os.environ.pop('ADMIN_PASSWORD')


if __name__ == '__main__':
    unittest.main()
