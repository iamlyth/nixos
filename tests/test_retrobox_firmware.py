"""First-launch firmware contract, using a loopback RomM double and synthetic bytes."""
import hashlib
import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

BOX = Path(__file__).resolve().parents[1] / "modules/repo/retrobox"
# Two ROM directory entries and a version string, not a bootable BIOS.
BIOS = (b"RESET\0".ljust(12, b"\0") + (64).to_bytes(4, "little")
        + b"ROMVER\0".ljust(32, b"\0") + bytes(16) + b"0220AC20060905").ljust(4 << 20, b"\0")


def image(name, data=BIOS, **changes):
    return {"platform_id": 7, "id": 82, "file_name": name, "file_size_bytes": len(data),
            "is_verified": True, "missing_from_fs": False,
            "sha1_hash": hashlib.sha1(data).hexdigest(), "md5_hash": hashlib.md5(data).hexdigest(), **changes}


def bios_zip(content):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('dummy.ic27', content)
    return buffer.getvalue()


class Firmware(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(BOX), *sys.path]))
        self.native = importlib.import_module("native")
        gamepads = importlib.import_module("gamepads")
        self.enterContext(patch.object(gamepads, "detect", return_value=[(0, "Test Pad")]))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.tmp / "Desktop"
        self.lib = self.tmp / "shared"
        self.lib.mkdir()
        self.rom = self.lib / "game.iso"
        self.rom.touch()
        self.bundle = self.tmp / "bundle"
        exe = self.bundle / "bin/pcsx2-qt"
        exe.parent.mkdir(parents=True)
        exe.write_text(f"#!{sys.executable} -B\n" + '''
import sys
from pathlib import Path
user = Path('PCSX2')
assert (user / 'bios/ps2.bin').stat().st_size == 4 << 20
if '-testconfig' in sys.argv:
    (user / 'inis').mkdir()
    (user / 'inis/PCSX2.ini').write_text('[UI]\\nSettingsVersion=1\\n')
else:
    (user / 'memcards/Mcd001.ps2').write_bytes(b'progress')
''')
        exe.chmod(0o700)
        self.platform: dict = {"slug": "ps2", "fs_slug": "PlayStation2", "id": 7,
                         "firmware": [image("Region #1 (US).BIN")]}
        self.platforms = [{"slug": "wii", "id": 3}, self.platform]
        self.data = {82: BIOS}
        self.status = 200
        self.calls = []
        fixture = self

        class Server(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                fixture.calls.append(self.path)
                status = fixture.status
                if self.headers.get('Authorization') != 'Bearer test-pairing':
                    status = 401
                if self.path == '/api/platforms':
                    payload = json.dumps(fixture.platforms).encode()
                elif self.path.startswith('/api/firmware/') and '/content/' in self.path:
                    payload = fixture.data[int(self.path.split('/')[3])]
                else:
                    payload, status = b'', 404
                self.send_response(status)
                if status == 302:
                    self.send_header('Location', '/login')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = self.enterContext(HTTPServer(('127.0.0.1', 0), Server))
        worker = threading.Thread(target=server.serve_forever, args=(0.01,))
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.url = f'http://127.0.0.1:{server.server_port}'
        self.pair(self.home)

    def pair(self, home):
        self.cfg = home / 'ES-DE/settings/es_settings.xml'
        self.cfg.parent.mkdir(parents=True)
        self.cfg.write_text('<?xml version="1.0"?>\n<bool name="Other" value="true"/>\n'
                            f'<string name="RomMServerURL" value="{self.url}/"/>\n'
                            '<string name="RomMToken" value="test-pairing"/>\n')

    def launch(self, game='1'):
        self.native.run(self.home, self.bundle, 'ps2', game, self.rom)

    def test_first_boot_per_profile_not_per_game(self):
        self.platform['firmware'][:0] = [image('other.bin', id=17, is_verified=False),
                                         image('bad.bin', id=19, platform_id=3),
                                         image('gone.bin', id=20, missing_from_fs=True),
                                         image('small.bin', id=21, file_size_bytes=512),
                                         image('unrelated.zip', id=22)]
        for client in ['Desktop', 'Wolf']:
            if client == 'Wolf':
                self.home = self.tmp / 'TV'
                self.pair(self.home)
            with patch.dict(os.environ, RETROBOX_CLIENT=client):
                self.status = 200
                self.launch()
                bios, = (self.home / 'system/ps2').iterdir()
                self.assertEqual(bios.read_bytes(), BIOS)
                self.assertEqual(bios.stat().st_mode & 0o777, 0o600)
                self.cfg.unlink()
                self.status = 403
                self.launch('2')
                saved = (self.home / 'native/ps2/2/current.sav').read_bytes()
                self.assertIn(b'progress', saved)
                self.assertNotIn(b'0220AC20060905', saved)
        self.assertEqual(self.calls, ['/api/platforms', '/api/firmware/82/content/Region%20%231%20%28US%29.BIN'] * 2)
        self.assertEqual(list(self.lib.iterdir()), [self.rom])

    def test_psx_and_dc_are_optional_and_cache_only_known_files(self):
        for system, slug, name, target, size in [
            ('psx', 'psx', 'SCPH5501.BIN', 'scph5501.bin', 512 << 10),
            ('dreamcast', 'dc', 'boot.bin', 'dc/dc_boot.bin', 2 << 20),
        ]:
            self.data[82] = bytes(size)
            self.platform.update(slug=slug, firmware=[image(name, self.data[82]), image('flash.bin', id=12)])
            cmd = [sys.executable, '-I', '-B', BOX / 'firmware.py', system]
            with patch.dict(os.environ, HOME=str(self.home)):
                self.status = 403
                fallback = subprocess.run(cmd, capture_output=True, check=True)
                self.assertIn(b'403', fallback.stderr)
                self.status = 200
                for _ in range(2):
                    subprocess.run(cmd, check=True)
            self.assertEqual((self.home / 'system' / target).read_bytes(), self.data[82])
        self.assertEqual(len(self.calls), 6)

    def test_flycast_caches_only_the_requested_board_zip_intact(self):
        fw = importlib.import_module('firmware')
        folder = self.home / 'system/dc'
        boards = {'naomi': 'naomi.zip', 'naomi2': 'naomi2.zip', 'atomiswave': 'awbios.zip'}
        self.data = {i: bios_zip(board.encode()) for i, board in enumerate(boards, 1)}
        files = [image(name.upper(), self.data[i], id=i) for i, name in enumerate(boards.values(), 1)]
        for i, (board, name) in enumerate(boards.items(), 1):
            with self.subTest(board=board):
                self.calls.clear()
                self.platform.update(slug=board, firmware=files)
                fw.ensure(self.home, board)
                target = folder / name
                self.assertEqual(target.read_bytes(), self.data[i])
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)
                target.write_bytes(b'manual')
                fw.ensure(self.home, board)
                self.assertEqual(target.read_bytes(), b'manual')
                self.assertEqual(self.calls, ['/api/platforms', f'/api/firmware/{i}/content/{name.upper()}'])
        self.assertEqual({p.name for p in folder.iterdir()}, set(boards.values()))

    def test_flycast_skips_unrelated_or_unbounded_candidates_before_download(self):
        fw = importlib.import_module('firmware')
        data = bios_zip(b'test')
        files = [image('naomi.zip', data, file_size_bytes=n) for n in (-1, 0, 1 + (32 << 20))]
        files.extend(image(name, data) for name in ('../naomi.zip', 'naomi2.zip', 'naomi.7z', 'game.zip'))
        self.platform.update(slug='naomi', firmware=files)
        with self.assertRaisesRegex(ValueError, r'naomi\.zip'):
            fw.ensure(self.home, 'naomi')
        self.assertEqual(self.calls, ['/api/platforms'])
        self.assertFalse((self.home / 'system/dc').exists())

    def test_flycast_fetches_only_the_named_board_bios_and_reuses_it_for_clones(self):
        import arcade

        names = ('naomi.zip', 'hod2bios.zip', 'airlbios.zip')
        self.data = {i: bios_zip(name.encode()) for i, name in enumerate(names, 1)}
        self.platform.update(slug='naomi', firmware=[
            image(name, self.data[i], id=i) for i, name in enumerate(names, 1)])
        with patch.object(arcade, 'launch', return_value=0):
            for i, board in enumerate(('hotd2', 'hotd2e', 'hotd2o', 'hotd2p', 'alpilot', 'alpilotj'), 1):
                rom = self.lib / f'{board}.zip'
                rom.touch()
                self.native.run(self.home, self.bundle, 'naomi', str(i), rom, 'flycast')
        self.assertEqual(self.calls, ['/api/platforms', '/api/firmware/2/content/hod2bios.zip',
                                      '/api/platforms', '/api/firmware/3/content/airlbios.zip'])
        folder = self.home / 'system/dc'
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()},
                         {'hod2bios.zip': self.data[2], 'airlbios.zip': self.data[3]})

    def test_naomigd_uses_naomi_bios(self):
        import firmware as fw
        data = bios_zip(b'board')
        self.data = {1: data}
        self.platform.update(slug='naomi', firmware=[image('naomi.zip', data, id=1)])
        fw.ensure(self.home, 'naomigd')
        self.assertEqual((self.home / 'system/dc/naomi.zip').read_bytes(), data)

    def test_flycast_prefers_board_then_shared_naomi_then_dreamcast(self):
        fw = importlib.import_module('firmware')
        data = bios_zip(b'test')
        self.data = dict.fromkeys(range(1, 5), data)
        files = {i: [image('naomi2.zip', data, platform_id=i, id=i, is_verified=i != 4)] for i in self.data}
        self.platforms = [
            {'slug': 'wii', 'id': 1, 'firmware': files[1]},
            {'slug': 'dc', 'id': 2, 'firmware': files[2]},
            {'slug': 'naomi', 'id': 3, 'firmware': files[3]},
            {'slug': 'arcade', 'fs_slug': 'NAOMI2', 'id': 4, 'firmware': files[4]},
        ]
        for expected in (4, 3, 2):
            with self.subTest(expected=expected):
                self.calls.clear()
                fw.ensure(self.home, 'naomi2')
                self.assertEqual(self.calls, ['/api/platforms', f'/api/firmware/{expected}/content/naomi2.zip'])
                (self.home / 'system/dc/naomi2.zip').unlink()
                files[expected].clear()
        self.calls.clear()
        with self.assertRaisesRegex(ValueError, r'naomi2\.zip'):
            fw.ensure(self.home, 'naomi2')
        self.assertEqual(self.calls, ['/api/platforms'])

    def test_flycast_skips_malformed_or_unverifiable_firmware_before_fallback(self):
        fw = importlib.import_module('firmware')
        data = bios_zip(b'test')
        self.data = {1: data, 2: data}
        row = image('awbios.zip', data, platform_id=1, id=1)
        self.platforms = [
            None, {'slug': 'atomiswave'}, {'slug': 'dc', 'id': 4, 'firmware': None},
            {'slug': 'atomiswave', 'id': True, 'firmware': [row]},
            {'slug': 'atomiswave', 'id': 1, 'missing_from_fs': True, 'firmware': [row]},
            {'slug': 'atomiswave', 'id': 1, 'firmware': [
                None, {}, dict(row, file_name=None), dict(row, missing_from_fs=True),
                dict(row, platform_id=2), dict(row, platform_id=True), dict(row, id=True),
                dict(row, file_size_bytes=True), dict(row, sha1_hash='', md5_hash=''),
                dict(row, sha1_hash='bad'), dict(row, md5_hash=42),
            ]},
            {'slug': 'dc', 'id': 3, 'firmware': [dict(row, platform_id=3, is_verified=False)]},
            {'slug': None, 'fs_slug': 'dreamcast', 'id': 2,
             'firmware': [dict(row, platform_id=2, id=2, md5_hash='')]},
        ]
        fw.ensure(self.home, 'atomiswave')
        self.assertEqual(self.calls, ['/api/platforms', '/api/firmware/2/content/awbios.zip'])
        self.assertEqual((self.home / 'system/dc/awbios.zip').read_bytes(), data)

    def test_flycast_tries_verified_then_id_order_until_an_intact_zip(self):
        fw = importlib.import_module('firmware')
        data = bios_zip(b'good')
        self.data = {1: data, 2: data, 3: data, 4: data[:-1], 5: data + b'x', 6: b'not a ZIP', 7: data}
        row = image('naomi.zip', data)
        self.platform.update(slug='naomi', firmware=[
            dict(row, id=1, is_verified=False), dict(row, id=7),
            image('naomi.zip', self.data[6], id=6), dict(row, id=5), dict(row, id=4),
            dict(row, id=3, md5_hash='0' * 32), dict(row, id=2, sha1_hash='0' * 40),
        ])
        fw.ensure(self.home, 'naomi')
        self.assertEqual(self.calls, ['/api/platforms'] + [
            f'/api/firmware/{i}/content/naomi.zip' for i in range(2, 8)])
        target, = (self.home / 'system/dc').iterdir()
        self.assertEqual(target.read_bytes(), data)

    def test_flycast_skips_broken_members_even_with_matching_hashes(self):
        import firmware as fw
        good = bios_zip(b'good')
        self.data = {1: good.replace(b'good', b'oops'), 2: good.replace(b'PK\x01\x02', b'junk'), 3: good}
        self.platform.update(slug='naomi', firmware=[
            image('naomi.zip', data, id=i) for i, data in self.data.items()])
        fw.ensure(self.home, 'naomi')
        self.assertEqual(self.calls, ['/api/platforms'] + [
            f'/api/firmware/{i}/content/naomi.zip' for i in self.data])
        target, = (self.home / 'system/dc').iterdir()
        self.assertEqual(target.read_bytes(), good)

    def test_flycast_rejects_empty_zip_even_with_matching_hashes(self):
        fw = importlib.import_module('firmware')
        empty = io.BytesIO()
        with zipfile.ZipFile(empty, 'w'):
            pass
        for data in (empty.getvalue(), b'PK\x03\x04' + empty.getvalue(), bios_zip(b'')):
            with self.subTest(size=len(data)):
                self.data = {82: data}
                self.platform.update(slug='dc', firmware=[image('awbios.zip', data)])
                with self.assertRaisesRegex(ValueError, r'awbios\.zip'):
                    fw.ensure(self.home, 'atomiswave')
                self.assertFalse((self.home / 'system/dc').exists())

    def test_flycast_bounds_zip_before_reading_members(self):
        import firmware as fw

        def archive(count, comment=b''):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, 'w') as z:
                for i in range(count):
                    chip = zipfile.ZipInfo(f'chip{i}')
                    chip.comment = comment
                    z.writestr(chip, b'chip')
            return buffer.getvalue()

        large = bios_zip(b'chip')
        size = large.index(b'PK\x01\x02') + 24
        self.data = {1: archive(1025), 2: archive(17, bytes(65535)),
                     3: large[:size] + (1 << 30).to_bytes(4, 'little') + large[size + 4:]}
        self.platform.update(slug='naomi', firmware=[
            image('naomi.zip', data, id=i) for i, data in self.data.items()])
        with (patch.object(zipfile.ZipFile, 'open', side_effect=AssertionError('unbounded ZIP')),
              self.assertRaisesRegex(ValueError, r'naomi\.zip')):
            fw.ensure(self.home, 'naomi')
        self.assertFalse((self.home / 'system/dc').exists())

    def test_xbox_does_not_fetch_a_disk_or_identity(self):
        fw = importlib.import_module('firmware')
        self.data = {82: bytes(512), 83: bytes(1 << 20)}
        self.platform.update(slug='xbox', firmware=[image('mcpx_1.0.bin', self.data[82]),
                             image('Complex_4627.bin', self.data[83], id=83),
                             image('eeprom.bin', bytes(256), id=84), image('xbox_hdd.raw', id=85)])
        for _ in range(2):
            fw.ensure(self.home, 'xbox')
        self.assertEqual(len(self.calls), 3)
        self.assertEqual({p.name for p in (self.home / 'system/xbox').iterdir()}, {'Complex.bin', 'mcpx_1.0.bin'})

    def test_local_bios_wins_and_multiple_are_not_replaced(self):
        folder = self.home / 'system/ps2'
        folder.mkdir(parents=True)
        (folder / 'manual.BIN').write_bytes(BIOS)
        self.launch()
        (folder / 'extra.bin').touch()
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            self.launch('2')
        self.assertEqual(self.calls, [])
        self.assertEqual((folder / 'manual.BIN').read_bytes(), BIOS)

    def test_manual_override_after_cache_or_return_to_romm(self):
        self.platform['firmware'] = [image('early.bin', id=11), image('ps2-0220a-20060905.bin')]
        self.launch()
        folder = self.home / 'system/ps2'
        link = self.home / 'native/ps2/1/local/pads/PCSX2/bios/ps2.bin'
        cache = folder / 'romm.bin'
        override = folder / 'mine.bin'
        cache.rename(override)
        self.launch()
        self.assertEqual(link.resolve(), override)
        self.assertEqual(len(self.calls), 2)
        override.rename(self.tmp / 'backup')
        self.launch()
        self.assertEqual(link.resolve(), cache)
        self.assertEqual(len(self.calls), 4)
        link.unlink()
        link.symlink_to(self.tmp / 'unmanaged')
        with self.assertRaises(FileExistsError):
            self.launch()
        self.assertEqual(link.readlink(), self.tmp / 'unmanaged')

    def test_missing_pairing_and_unknown_platform_leave_no_state(self):
        self.platform.update(slug='psx', fs_slug='psx')
        with self.assertRaisesRegex(ValueError, 'platform'):
            self.launch()
        self.cfg.write_text('<string name="RomMToken" value="test-pairing"/>')
        with self.assertRaisesRegex(ValueError, 'Pair'):
            self.launch()
        self.assertEqual(self.calls, ['/api/platforms'])
        self.assertFalse((self.home / 'native/ps2/1/pending').exists())
        self.assertFalse((self.home / 'system/ps2/romm.bin').exists())

    def test_rejected_download_never_installs_or_alters_a_save(self):
        root = self.home / 'native/ps2/1'
        folder = self.home / 'system/ps2'
        for data, entry in [(BIOS[:-1], image('short.bin')), (BIOS, image('wrong.bin', sha1_hash='0'*40)),
                            (bytes(len(BIOS)), image('not-bios.bin', bytes(len(BIOS)))),
                            (BIOS, image('no-hash.bin', sha1_hash='', md5_hash=''))]:
            with self.subTest(name=entry['file_name']):
                self.data[82] = data
                self.platform['firmware'] = [entry]
                with self.assertRaisesRegex(ValueError, 'firmware|BIOS'):
                    self.launch()
                self.assertFalse((root / 'pending').exists())
                self.assertFalse((root / 'current.sav').exists())
                self.assertFalse(folder.exists() and list(folder.iterdir()))

    def test_no_redirects_or_token_in_error(self):
        for self.status in (302, 401, 403):
            with self.assertRaisesRegex(ValueError, str(self.status)) as error:
                self.launch()
            self.assertNotIn('test-pairing', str(error.exception))
        self.assertEqual(self.calls, ['/api/platforms'] * 3)

    def test_foreign_or_unsafe_firmware_is_not_requested(self):
        for row in [image('../bios.bin'), image('folder\\bios.bin'), image('huge.bin', file_size_bytes=1 << 29),
                    image('absent.bin', missing_from_fs=True), image('bad.bin', id=True)]:
            self.platform['firmware'] = [row]
            with self.assertRaisesRegex(ValueError, 'BIOS|firmware'):
                self.launch()
        self.assertEqual(self.calls, ['/api/platforms'] * 5)
        (self.home / 'system').symlink_to(self.lib, target_is_directory=True)
        self.platform['firmware'] = [image('good.bin')]
        with self.assertRaisesRegex(ValueError, 'redirect|link'):
            self.launch()
        self.assertEqual(list(self.lib.iterdir()), [self.rom])

    def test_firmware_links_rejected_even_with_another_local_image(self):
        fw = importlib.import_module('firmware')
        root = self.home / 'system'
        (root / 'ps2').mkdir(parents=True)
        (root / 'ps2/local.bin').touch()
        (root / 'scph5501.bin').write_bytes(bytes(512 << 10))
        for system, name in [('ps2', 'ps2/EXTRA.BIN'), ('ps2', 'ps2/romm.bin'),
                             ('psx', 'Scph5502.BIN'), ('psx', 'SCPH7502.bin'),
                             ('psx', 'psxonpsp660.bin'), ('psx', 'PS1_ROM.BIN'),
                             ('dreamcast', 'dc/dc_boot.bin'),
                             ('naomi', 'dc/naomi.zip'), ('naomi2', 'dc/naomi2.zip'),
                             ('atomiswave', 'dc/awbios.zip'),
                             ('xbox', 'xbox/Complex.bin'), ('xbox', 'xbox/mcpx_1.0.bin')]:
            path = root / name
            path.parent.mkdir(exist_ok=True)
            for target in (self.rom, self.lib / 'missing'):
                with self.subTest(name=name, target=target):
                    path.symlink_to(target)
                    try:
                        with self.assertRaisesRegex(ValueError, 'link|redirect'):
                            fw.ensure(self.home, system)
                        self.assertEqual(path.readlink(), target)
                    finally:
                        path.unlink()
        self.assertEqual(self.calls, [])

    def test_unrelated_links_do_not_block_local_firmware(self):
        fw = importlib.import_module('firmware')
        root = self.home / 'system'
        for name in ['scph5501.bin', 'ps2/manual.bin', 'dc/dc_boot.bin', 'xbox/Complex.bin', 'xbox/mcpx_1.0.bin']:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bytes(512 << 10) if name == 'scph5501.bin' else b'local')
        for name in ['other.bin', 'ps2/notes.txt', 'dc/dc_flash.bin', 'xbox/xbox_hdd.raw']:
            (root / name).symlink_to(self.rom)
        for system in ['ps2', 'psx', 'dreamcast', 'xbox']:
            fw.ensure(self.home, system)
        self.assertEqual(self.calls, [])

    def test_optional_helpers_do_not_fall_back_on_unsafe_paths(self):
        fw = importlib.import_module('firmware')
        for system, name in [('psx', 'system'), ('psx', 'system/scph5501.bin'),
                             ('dreamcast', 'system/dc'), ('dreamcast', 'system/dc/dc_boot.bin')]:
            with self.subTest(name=name):
                link = self.home / name
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(self.lib if link.suffix == '' else self.lib / 'missing')
                result = subprocess.run([sys.executable, '-I', '-B', BOX / 'firmware.py', system],
                                        env={**os.environ, 'HOME': str(self.home)},
                                        capture_output=True, text=True, check=False)
                link.unlink()
                self.assertNotEqual(result.returncode, 0)
                self.assertRegex(result.stderr, 'link|redirect')
                self.assertNotIn('continuing', result.stderr)
                link.symlink_to(self.lib / 'missing')
                try:
                    with self.assertRaisesRegex(fw.UnsafeFirmwarePath, 'link|redirect'):
                        fw.optional(self.home, system)
                finally:
                    link.unlink()
        self.assertEqual(self.calls, [])

    def test_directory_swapped_during_download_cannot_redirect_bios(self):
        fw = importlib.import_module('firmware')
        for name in ('', 'system', 'system/ps2'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                home = Path(temp) / 'profile'
                self.pair(home)
                (home / 'system/ps2').mkdir(parents=True)
                folder = home / name
                outside = Path(temp) / 'outside'
                outside.mkdir()

                def swap(_, folder=folder, outside=outside):
                    folder.rename(outside.parent / 'original')
                    folder.symlink_to(outside)
                    return BIOS

                with patch.object(fw.RomM, 'download', side_effect=swap), self.assertRaises(fw.UnsafeFirmwarePath):
                    fw.ensure(home, 'ps2')
                self.assertEqual(list(outside.iterdir()), [])

    def test_optional_rechecks_links_after_successful_and_failed_downloads(self):
        fw = importlib.import_module('firmware')
        data = bytes(512 << 10)
        self.platform.update(slug='psx', firmware=[image('scph5501.bin', data)])
        for name, offline in [('scph5501.bin', False), ('PS1_ROM.BIN', True), ('PS1_ROM.BIN', False)]:
            with self.subTest(name=name, offline=offline):
                home = self.tmp / f'{name}-{offline}'
                self.pair(home)
                folder = home / 'system'
                folder.mkdir()
                link = folder / name

                def insert_link(_, link=link, offline=offline):
                    link.symlink_to(self.lib / 'missing')
                    if offline:
                        raise OSError('offline')
                    return data

                with (patch.object(fw.RomM, 'download', side_effect=insert_link),
                      self.assertRaises(fw.UnsafeFirmwarePath)):
                    fw.optional(home, 'psx')
                self.assertEqual(link.readlink(), self.lib / 'missing')
                self.assertEqual(list(self.lib.iterdir()), [self.rom])
                if name == 'scph5501.bin':
                    self.assertEqual(list(folder.iterdir()), [link])

    def test_retroarch_wrapper_only_preflights_psx_and_stops_on_unsafe_paths(self):
        # Run the module's shell body with local stand-ins for the Nix store paths.
        nix = BOX.with_suffix('.nix').read_text()
        script = nix.split('writeShellScript "retrobox-retroarch"', 1)[1].split("''", 2)[1]
        script = (script.replace('${pkgs.python3}/bin/python3', '"$PYTHON"')
                  .replace('${./retrobox}', '"$BOX"')
                  .replace('${pkgs.retroarch}/bin/retroarch', 'printf "%s\\n"'))

        def run(*args):
            env = {**os.environ, 'PYTHON': sys.executable, 'BOX': str(BOX), 'HOME': str(self.home)}
            return subprocess.run(['bash', '-c', script, 'retroarch', *args], env=env,
                                  capture_output=True, text=True, check=False)

        psx = ['-L', '/cores/pcsx_rearmed_libretro.so', 'game one.chd']
        dc = ['--appendconfig', 'cfg', '-L', '/cores/flycast_libretro.so', 'game.chd']
        self.status = 403
        self.assertEqual(run(*dc).stdout.splitlines(), dc)
        self.assertEqual(self.calls, [])
        fallback = run(*psx)
        self.assertIn('403', fallback.stderr)
        self.assertEqual(fallback.stdout.splitlines(), psx)
        (self.home / 'system').symlink_to(self.lib)
        refused = run(*psx)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(refused.stdout, '')
        self.assertRegex(refused.stderr, 'link|redirect')
        self.assertEqual(self.calls, ['/api/platforms'])

    def test_psx_cache_requires_a_supported_name_and_size(self):
        fw = importlib.import_module('firmware')
        folder = self.home / 'system'
        folder.mkdir()
        self.data[82] = bytes(512 << 10)
        self.platform.update(slug='psx', firmware=[image('SCPH5501.BIN', self.data[82])])
        for name, data in [('scph-backup.bin', self.data[82]), ('SCPH-39001.bin', BIOS),
                           ('psxonpsp660.bin', b''), ('scph5502.bin', BIOS)]:
            with self.subTest(name=name):
                self.calls.clear()
                manual = folder / name
                manual.write_bytes(data)
                fw.ensure(self.home, 'psx')
                self.assertEqual(manual.read_bytes(), data)
                cached = folder / 'scph5501.bin'
                self.assertEqual(cached.read_bytes(), self.data[82])
                mixed = cached.rename(folder / 'ScPh5501.BIN')
                fw.ensure(self.home, 'psx')
                self.assertEqual(self.calls, ['/api/platforms', '/api/firmware/82/content/SCPH5501.BIN'])
                mixed.unlink()
                manual.unlink()

    def test_psx_skips_occupied_invalid_destination_without_overwriting(self):
        fw = importlib.import_module('firmware')
        folder = self.home / 'system'
        folder.mkdir()
        manual = folder / 'scph5501.bin'
        manual.touch()
        self.data = {82: bytes(512 << 10), 83: b'x' * (512 << 10)}
        self.platform.update(slug='psx', firmware=[image('scph5501.bin', self.data[82]),
                                                   image('scph5500.BIN', self.data[83], id=83)])
        fw.ensure(self.home, 'psx')
        self.assertEqual(manual.read_bytes(), b'')
        self.assertEqual((folder / 'scph5500.bin').read_bytes(), self.data[83])
        self.assertEqual(self.calls, ['/api/platforms', '/api/firmware/83/content/scph5500.BIN'])

    def test_ps2_tries_ranked_candidates_until_verified_bios(self):
        self.data.update({11: bytes(len(BIOS)), 12: BIOS, 13: BIOS[:-1], 14: BIOS + b'x', 15: BIOS})
        self.platform['firmware'] = [image('z.bin'), image('a.bin', self.data[11], id=11),
                                     image('short.bin', id=13), image('long.bin', id=14),
                                     image('bad.bin', id=12, md5_hash='0' * 32),
                                     image('early.bin', id=15, is_verified=False)]
        self.launch()
        self.assertEqual(self.calls, ['/api/platforms', '/api/firmware/11/content/a.bin',
                                     '/api/firmware/12/content/bad.bin', '/api/firmware/14/content/long.bin',
                                     '/api/firmware/13/content/short.bin', '/api/firmware/82/content/z.bin'])
        cached, = (self.home / 'system/ps2').iterdir()
        self.assertEqual(cached.name, 'romm.bin')
        self.assertEqual(cached.read_bytes(), BIOS)

    def test_ps2_does_not_retry_other_candidates_after_http_error(self):
        fw = importlib.import_module('firmware')
        self.data[11] = b''
        catalog = [image('z.bin'), image('a.bin', id=11)]
        # Deliver HTTP errors on the content endpoint, after catalog selection.
        with patch.object(fw.RomM, 'catalog', return_value=catalog):
            for self.status in (302, 403, 500):
                with self.subTest(status=self.status):
                    self.calls.clear()
                    with self.assertRaisesRegex(ValueError, f'HTTP {self.status}'):
                        self.launch()
                    self.assertEqual(self.calls, ['/api/firmware/11/content/a.bin'])
                    self.assertFalse((self.home / 'system/ps2/romm.bin').exists())
