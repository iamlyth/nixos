import hashlib
import importlib.util
import struct
import sys
import tempfile
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "modules/repo/retrobox/xbox.py"
E = 32768
SIZE = 65536


class Xbox(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("xbox", MODULE)
        assert spec is not None and spec.loader is not None
        self.xbox = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.xbox)
        # Scale the stock partition map down, not the delta format.
        vars(self.xbox).update(E_START=E, E_SIZE=SIZE)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / 'Home, with "quotes"'
        self.system = self.home / "system/xbox"
        self.system.mkdir(parents=True)
        self.work = self.home / "work,1"
        self.saves = self.home / "saves"
        self.saves.mkdir()
        self.save = self.saves / "xbox.delta"
        self.base = self.system / "xbox_hdd.raw"
        self.base.write_bytes(bytes(E) + b"FATX" + bytes(SIZE + 4096 - 4))
        (self.system / "mcpx_1.0.bin").write_bytes(b"M" * 512)
        (self.system / "Complex.bin").write_bytes(b"B" * 262144)
        self.rom = self.home / "game, readonly=off.iso"
        self.rom.write_bytes(b"disc")
        self.exe = self.home / "fake-xemu"

    def launch(self, actions):
        # Exercise argv, TOML, process exit and on-disk I/O across a real exec.
        self.exe.write_text(f'''#!{sys.executable}
import json, os, sys, tomllib
from pathlib import Path
argv = sys.argv
assert '-full-screen' in argv and '-snapshot' not in argv
cfg = tomllib.loads(Path(argv[argv.index('-config_path') + 1]).read_text())
assert not cfg['general']['show_welcome']
files = cfg['sys']['files']
assert not files.get('hdd_path')
assert files['bootrom_path'] == {str(self.system / 'mcpx_1.0.bin')!r}
assert files['flashrom_path'] == {str(self.system / 'Complex.bin')!r}
eeprom = Path(files['eeprom_path'])
assert eeprom.parent == Path.cwd() == Path(os.environ['HOME'])
if not eeprom.exists():
    eeprom.write_bytes(b'K' * 256)
dvd = argv[argv.index('-dvd_path') + 1]
assert dvd.startswith('json:')
assert json.loads(dvd[5:]) == dict(driver='raw', file=dict(driver='file', filename={str(self.rom)!r}))
drive = argv[argv.index('-drive') + 1]
opts, filename = drive.split(',file=', 1)
assert set(opts.split(',')) == {{'index=0', 'media=disk', 'format=raw', 'locked=on'}}
path = Path(filename.replace(',,', ','))
assert path.parent == Path.cwd()
E, SIZE = {E}, {SIZE}
with path.open('r+b') as disk:
    {actions}
''')
        self.exe.chmod(0o700)
        return self.xbox.run(self.exe, self.rom, self.home, self.work, self.saves)


    def test_erased_partition_is_never_an_automatic_upload(self):
        self.launch("disk.seek(E+4096); disk.write(b'progress')")
        old = self.save.read_bytes()
        with self.assertRaisesRegex(ValueError, "pristine"):
            self.launch("disk.seek(E+4096); disk.write(bytes(8))")
        self.assertEqual(old, self.save.read_bytes())
        self.assertTrue((self.work / "xbox.raw").exists())

    def test_only_changed_game_blocks_round_trip_to_a_fresh_workdir(self):
        original = self.base.read_bytes()
        self.assertEqual(self.launch('''disk.write(b"not a save")
    disk.seek(E + 4096)
    disk.write(b'progress')
    disk.seek(E + SIZE - 1)
    disk.write(b'!outside')'''), 0)
        self.assertEqual(list(self.saves.iterdir()), [self.save])
        delta = self.save.read_bytes()
        self.assertLess(len(delta), 9000)
        for private in (b'not a save', b'outside', b'K' * 32, b'M' * 32, b'B' * 32):
            self.assertNotIn(private, delta)
        self.assertEqual(self.base.read_bytes(), original)
        self.assertFalse(list(self.work.glob('*.raw')))
        self.work = self.home / 'client two'
        self.assertEqual(self.launch('''assert disk.read(10) == bytes(10)
    disk.seek(E + 4096)
    assert disk.read(8) == b'progress'
    disk.seek(E + SIZE - 1)
    assert disk.read(8) == b'!' + bytes(7)'''), 0)
        self.assertEqual(self.save.read_bytes(), delta)
        self.assertEqual(self.base.read_bytes(), original)

    def test_rejects_bad_delta_before_launch_and_cleans_unused_clone(self):
        self.assertEqual(self.launch("disk.seek(E + 4096); disk.write(b'saved')"), 0)
        data = self.save.read_bytes()
        header = data[:len(self.xbox.MAGIC) + 32]
        record = data[len(header):-32]

        def signed(records):
            return header + records + hashlib.sha256(header + records).digest()

        for malformed in (b'QFI\xfb', data[:-1], signed(record[:-1]), signed(record * 2),
                          signed(struct.pack('<I', SIZE // 4096) + record[4:]),
                          signed(struct.pack('<I', 0) + record[4:])):
            with self.subTest(length=len(malformed)):
                self.save.write_bytes(malformed)
                with self.assertRaises(ValueError):
                    self.launch("raise AssertionError('must not launch')")
                self.assertEqual(self.save.read_bytes(), malformed)
                self.assertFalse((self.work / 'xbox.raw').exists())
        self.save.write_bytes(data)
        with self.base.open('r+b') as base:
            base.seek(4096)  # Even a difference outside E: invalidates the base.
            base.write(b'changed')
        with self.assertRaisesRegex(ValueError, 'template'):
            self.launch('pass')
        self.assertFalse((self.work / 'xbox.raw').exists())
        self.assertEqual(self.save.read_bytes(), data)

    def test_fail_closed_on_nonraw_inputs_firmware_and_unknown_cloud_files(self):
        for path, invalid in ((self.rom, b'QFI\xfb'), (self.system / 'Complex.bin', b''),
                              (self.system / 'mcpx_1.0.bin', b'short'),
                              (self.base, b'QFI\xfb' + self.base.read_bytes()[4:]),
                              (self.base, bytes(self.base.stat().st_size)),
                              (self.base, self.base.read_bytes()[:E + 4096])):
            with self.subTest(path=path):
                valid = path.read_bytes()
                path.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    self.launch('pass')
                path.write_bytes(valid)
        (self.saves / 'hdd.qcow2').write_bytes(b'QFI\xfb')
        with self.assertRaises(ValueError):
            self.launch('pass')
        (self.saves / 'hdd.qcow2').unlink()
        self.save.symlink_to(self.base)
        with self.assertRaises(ValueError):
            self.launch('pass')
        self.save.unlink()
        self.assertFalse((self.work / 'eeprom.bin').exists())
        self.work = self.saves / 'nested'
        with self.assertRaises(ValueError):
            self.launch('pass')
        self.assertEqual(list(self.saves.iterdir()), [])

    def test_crash_and_failed_exports_keep_only_private_recovery_disk(self):
        self.assertEqual(self.launch("disk.seek(E + 4096); disk.write(b'saved')"), 0)
        prior = self.save.read_bytes()
        vars(self.xbox).update(MAX_DELTA=len(prior))
        for i, action in enumerate(('sys.exit(17)', 'disk.truncate(E)',
                                    'disk.seek(E + 8192); disk.write(b"oversized")',
                                    'disk.seek(E); disk.write(b"oops")')):
            with self.subTest(action=action):
                self.work = self.home / str(i)
                if not i:
                    self.assertEqual(self.launch(action), 17)
                else:
                    with self.assertRaises(ValueError):
                        self.launch(action)
                dirty = self.work / 'xbox.raw'
                retained = dirty.read_bytes()
                with self.assertRaisesRegex(FileExistsError, 'xbox.raw'):
                    self.launch('pass')
                self.assertEqual(dirty.read_bytes(), retained)
                self.assertEqual(set(self.work.iterdir()), {dirty, self.work / 'eeprom.bin'})
                self.assertEqual(self.save.read_bytes(), prior)
        self.save.write_bytes(prior + b'excess')
        self.work = self.home / 'limit'
        with self.assertRaisesRegex(ValueError, 'limit'):
            self.launch('pass')
        self.assertFalse((self.work / 'xbox.raw').exists())

    def test_preseed_eeprom_once_locally_and_skip_empty_save(self):
        seed = self.system / 'eeprom.bin'
        seed.write_bytes(b'Z' * 256)
        self.assertEqual(self.launch("assert eeprom.read_bytes() == b'Z' * 256; eeprom.write_bytes(b'P' * 256)"), 0)
        self.assertEqual(seed.read_bytes(), b'Z' * 256)
        self.assertEqual(self.launch("assert eeprom.read_bytes() == b'P' * 256"), 0)
        self.assertEqual(list(self.saves.iterdir()), [])
        local = self.work / 'eeprom.bin'
        local.unlink()
        local.symlink_to(seed)
        with self.assertRaises(ValueError):
            self.launch('pass')

    def test_sparse_template_matches_dense_copy_and_restores_zeroed_blocks(self):
        with self.base.open('r+b') as base:
            base.seek(E + 4096)
            base.write(b'original')
            base.truncate(2 << 20)
        self.assertEqual(self.launch('''assert path.stat().st_blocks * 512 < path.stat().st_size
    disk.seek(E + 4096)
    disk.write(bytes(4096))'''), 0)
        prior = self.save.read_bytes()
        self.base.write_bytes(self.base.read_bytes())
        self.assertEqual(self.launch("disk.seek(E + 4096); assert disk.read(4096) == bytes(4096)"), 0)
        self.assertEqual(self.save.read_bytes(), prior)

    def test_never_delete_a_replacement_or_sync_against_mutated_template(self):
        self.assertEqual(self.launch("disk.seek(E + 4096); disk.write(b'saved')"), 0)
        prior = self.save.read_bytes()
        with self.assertRaisesRegex(ValueError, 'replaced'):
            self.launch("path.rename('moved'); path.write_bytes(b'unrelated')")
        self.assertEqual((self.work / 'xbox.raw').read_bytes(), b'unrelated')
        self.work = self.home / 'second'
        with self.assertRaisesRegex(ValueError, 'template'):
            self.launch(f"Path({str(self.base)!r}).touch()")
        self.assertTrue((self.work / 'xbox.raw').is_file())
        self.assertEqual(self.save.read_bytes(), prior)
