import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

BOX = Path(__file__).resolve().parents[1] / "modules/repo/retrobox"


def load(name):
    spec = importlib.util.spec_from_file_location(name, BOX / (name + ".py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Cloud(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a = self.root / "desktop/native/gc/13"
        self.b = self.root / "wolf/native/gc/13"
        self.a.mkdir(parents=True)
        self.b.mkdir(parents=True)
        self.m = load("native")

    def test_two_clients_one_cloud_artifact(self):
        card = Path("Card A/データ.gci")
        with self.m.session(self.a) as saves:
            (saves / card).parent.mkdir()
            (saves / card).write_bytes(b"card data")
            (saves / "other.gci").write_bytes(b"two")
        first = (self.a / "current.sav").read_bytes()
        self.assertTrue(first.startswith(b"RBX1 gc 13\n"))
        (self.b / "current.sav").write_bytes(first)
        with self.m.session(self.b) as saves:
            self.assertEqual((saves / card).read_bytes(), b"card data")
            (saves / card).write_bytes(b"TV progress")
        self.assertEqual(first, (self.b / "previous.sav").read_bytes())
        (self.a / "current.sav").write_bytes((self.b / "current.sav").read_bytes())
        old = (self.a / "current.sav").stat().st_mtime_ns
        with self.m.session(self.a) as saves:
            self.assertEqual((saves / card).read_bytes(), b"TV progress")
            self.assertEqual((saves / "other.gci").read_bytes(), b"two")
        self.assertEqual(old, (self.a / "current.sav").stat().st_mtime_ns)

    def test_corrupt_wrong_or_unsafe_archive(self):
        import hashlib
        import struct
        curr = self.a / "current.sav"
        for name in (b"../outside", b"/absolute", b"a//b", b"a/../../b", b"a\\b"):
            body = b"RBX1 gc 13\n" + struct.pack(">HI", len(name), 1) + name + b"!"
            curr.write_bytes(body + hashlib.sha256(body).digest())
            with self.assertRaises(ValueError), self.m.session(self.a):
                self.fail("unsafe save")
        curr.unlink()
        with self.m.session(self.a) as view:
            (view / "slot").write_bytes(b"OK")
        data = curr.read_bytes()
        for invalid in (data[:-1], data[:-1] + bytes([data[-1] ^ 1]), data.replace(b"gc", b"ps2")):
            curr.write_bytes(invalid)
            with self.assertRaises(ValueError), self.m.session(self.a):
                self.fail("invalid save")
        self.assertFalse((self.a / "pending").exists())

    def test_crashed_game_keeps_both_and_blocks_sync(self):
        with self.m.session(self.a) as view:
            (view / "slot").write_bytes(b"old")
        old = (self.a / "current.sav").read_bytes()
        with self.assertRaises(ValueError), self.m.session(self.a) as view:
            (view / "slot").write_bytes(b"new")
            raise RuntimeError("Emulator crashed")
        self.assertEqual((self.a / "current.sav").read_bytes(), old)
        self.assertEqual((self.a / "pending/slot").read_bytes(), b"new")
        with self.assertRaises(ValueError), self.m.session(self.a):
            self.fail("unfinished game not protected")

    def test_empty_and_links_never_uploaded(self):
        with self.m.session(self.a):
            pass
        self.assertFalse((self.a / "current.sav").exists())
        with self.assertRaises(ValueError), self.m.session(self.a) as view:
            (view / "bad").symlink_to(__file__)
        self.assertFalse((self.a / "current.sav").exists())
        with self.m.session(self.b) as view:
            (view / "card").write_bytes(b"prior")
        with self.assertRaises(ValueError), self.m.session(self.b) as view:
            (view / "card").unlink()
        self.assertIn(b"prior", (self.b / "current.sav").read_bytes())

    def test_native_catalog_and_routes(self):
        from xml.etree import ElementTree as ET
        rt = load("runtime")
        names = ["gc", "wii", "ps2", "xbox", "dreamcast", "psp", "megadrive", "gamegear", "mastersystem"]
        for tv in (False, True):
            home = self.root / str(tv)
            rt.prepare(home, self.root / "library", "", "/app", names + ["nes"], tv)
            xml = (home / "ES-DE/custom_systems/es_systems.xml").read_text()
            entries = ET.fromstring("<root>" + xml + "</root>")
            commands = {e.findtext("name"):e.findtext("command") for e in entries.iter("system")}
            for system in names:
                self.assertEqual(commands[system], f"/app/bin/retrobox-native {system} %RETROBOXID% %ROM%")
            self.assertEqual(commands["nes"], "/app/bin/retrobox-native nes %RETROBOXID% %ROM%")

    def test_psp_dispatch_save_only_and_unlinked_rejection(self):
        profile = self.root / "pc"
        bundle = self.root / "app"
        (bundle / "bin").mkdir(parents=True)
        rom = self.root / "Test UMD.iso"
        rom.write_bytes(b"input")
        exe = bundle / "bin/retroarch"
        exe.write_text("#!" + sys.executable + "\n" + """
import sys
from pathlib import Path
cfg = Path(sys.argv[sys.argv.index('--appendconfig')+1]).read_text()
settings = dict(line.split(' = ',1) for line in cfg.splitlines())
assert settings['sort_savefiles_by_content_enable'] == '"false"'
root = Path(settings['savefile_directory'].strip('"')) / 'PSP'
(root / 'SYSTEM').mkdir(exist_ok=True)
(root / 'SYSTEM/prefs').write_bytes(b'local cfg')
p = root / 'SAVEDATA/slot'
p.write_bytes((p.read_bytes() if p.exists() else b'') + b'level')
""")
        exe.chmod(0o700)
        for game in ("0", "../1", "-1", "1a"):
            with self.assertRaises(ValueError):
                self.m.run(profile, bundle, "psp", game, rom)
        for _ in range(2):
            self.m.run(profile, bundle, "psp", "1", rom)
        data = (profile / "native/psp/1/current.sav").read_bytes()
        self.assertIn(b"levellevel", data)
        self.assertNotIn(b"local cfg", data)
    def test_recover_only_with_explicit_command_and_no_dirty_disk(self):
        with self.m.session(self.a) as view:
            (view / "one.gci").write_bytes(b"old")
        with self.assertRaises(ValueError), self.m.session(self.a) as view:
            (view / "one.gci").write_bytes(b"saved just before power loss")
            raise RuntimeError("simulated crash")
        old = (self.a / "current.sav").read_bytes()
        self.m.recover(self.a)
        self.assertFalse((self.a / "pending").exists())
        self.assertEqual((self.a / "previous.sav").read_bytes(), old)
        with self.m.session(self.a) as view:
            self.assertEqual((view / "one.gci").read_bytes(), b"saved just before power loss")
        with self.assertRaises(ValueError):
            self.m.recover(self.a)
        dirty = self.root / "desktop/native/xbox/9"
        (dirty / "pending").mkdir(parents=True)
        (dirty / "local").mkdir()
        (dirty / "local/xbox.raw").touch()
        with self.assertRaises(ValueError):
            self.m.recover(dirty)
        self.assertTrue((dirty / "pending").is_dir())

    def test_verify_uses_same_decoder_and_rejects_duplicate_paths(self):
        import hashlib
        import struct
        import subprocess
        with self.m.session(self.a) as view:
            (view / "slot").write_bytes(b"data")
        path = self.a / "current.sav"
        command = [sys.executable, "-I", "-B", BOX / "native.py", "--verify", "gc", "13", path]
        self.assertEqual(subprocess.run(command, check=False).returncode, 0)
        record = struct.pack(">HI", 1, 1) + b"a!"
        body = b"RBX1 gc 13\n" + record + record
        path.write_bytes(body + hashlib.sha256(body).digest())
        self.assertNotEqual(subprocess.run(command, check=False, capture_output=True).returncode, 0)

    def test_unexpected_replacement_of_save_root_never_exported(self):
        private = self.root / "secret"
        private.mkdir()
        (private / "config").write_text("private")
        with self.assertRaises((OSError, ValueError)), self.m.session(self.a) as view:
            view.rmdir()
            view.symlink_to(private)
        self.assertFalse((self.a / "current.sav").exists())

    def test_empty_or_truncated_card_keeps_last_save(self):
        for i, damaged in enumerate((b"", b"cut")):
            root = self.a.parent / str(200 + i)
            with self.m.session(root) as view:
                (view / "Mcd001.ps2").write_bytes(b"c" * 8192)
            before = (root / "current.sav").read_bytes()
            with self.assertRaises(ValueError), self.m.session(root) as view:
                (view / "Mcd001.ps2").write_bytes(damaged)
                (view / "log").write_bytes(b"other")
            self.assertEqual((root / "current.sav").read_bytes(), before)
            self.assertEqual((root / "pending/Mcd001.ps2").read_bytes(), damaged)
            with self.assertRaises(ValueError):
                self.m.recover(root)

    def test_wii_data_bin_is_not_a_fixed_card(self):
        title = self.root / "native/wii/718"
        for payload in (b"first save", b"next"):
            with self.m.session(title) as view:
                (view / "data.bin").write_bytes(payload)
        with self.m.session(title) as view:
            self.assertEqual((view / "data.bin").read_bytes(), b"next")

    def test_empty_only_save_is_not_progress(self):
        with self.assertRaises(ValueError), self.m.session(self.a) as view:
            (view / "empty").touch()
        self.assertFalse((self.a / "current.sav").exists())

    def test_unchanged_size_and_nonempty_variable_saves(self):
        for payload in [b"abcdefghij", b"xyz"]:
            with self.m.session(self.b) as view:
                (view / "user.sav").write_bytes(payload)
        with self.m.session(self.b) as view:
            self.assertEqual((view / "user.sav").read_bytes(), b"xyz")

    def test_reject_nested_corrupt_delta_and_remote_card_shrink_before_install(self):
        import hashlib
        import struct
        import subprocess
        def verify(system, data, filename="incoming.tmp"):
            name = b"xbox.delta" if system == "xbox" else b"Mcd001.ps2"
            body = b"RBX1 " + system.encode() + b" 47\n" + struct.pack(">HI", len(name), len(data)) + name + data
            path = self.root / filename
            path.write_bytes(body + hashlib.sha256(body).digest())
            return subprocess.run([sys.executable, "-I", "-B", BOX / "native.py", "--verify",
                                   system, "47", path], check=False, capture_output=True).returncode
        self.assertEqual(verify("ps2", b"x" * 8192, "current.sav"), 0)
        self.assertNotEqual(verify("ps2", b"short"), 0)
        (self.root / "current.sav").unlink()
        self.assertNotEqual(verify("xbox", b"not an Xbox delta" * 400), 0)
        data = b"RBXBOX\x01" + b"u" * 32 + struct.pack("<I", 1) + b"D" * 4096
        self.assertEqual(verify("xbox", data + hashlib.sha256(data).digest()), 0)
