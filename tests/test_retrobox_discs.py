import configparser
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BOX = Path(__file__).resolve().parents[1] / "modules/repo/retrobox"


class Discs(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("discs", BOX / "discs.py")
        assert spec is not None and spec.loader is not None
        self.discs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.discs)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.profile = self.root / "Test & TV"
        self.rom = self.root / "-Disc $1 (USA).iso"
        self.rom.touch()
        self.work = self.profile / "work/game"
        self.save = self.profile / "save/game = 1"
        self.save.mkdir(parents=True)
        self.exe = self.script("dolphin-emu", "raise SystemExit(12)")

    def script(self, name, body):
        # Exercise subprocess argv, cwd, environment and real paths, never hardware.
        path = self.root / name
        path.write_text(f"#!{sys.executable} -B\n" + '''
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
env = {k: v for k, v in os.environ.items() if k.startswith('XDG_') or k in ('HOME', 'DOLPHIN_EMU_USERPATH')}
with Path(__file__).with_suffix('.log').open('a') as out:
    print(json.dumps([args, os.getcwd(), env]), file=out)
''' + body)
        path.chmod(0o700)
        return path

    def launch(self, system):
        with patch.dict(os.environ, HOME="/other", XDG_CACHE_HOME="/other",
                        XDG_RUNTIME_DIR="/run/session", DOLPHIN_EMU_USERPATH="/other"):
            return self.discs.run(system, self.exe, self.rom, self.profile, self.work, self.save)

    def calls(self, exe):
        calls = []
        for line in exe.with_suffix(".log").read_text().splitlines():
            args, cwd, env = json.loads(line)
            self.assertEqual(Path(cwd), self.work)
            self.assertEqual(Path(env["HOME"]), self.work)
            for key in ("CONFIG", "CACHE", "DATA", "STATE"):
                self.assertIn(self.work, Path(env[f"XDG_{key}_HOME"]).parents)
            self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/session")
            self.assertNotEqual(env.get("DOLPHIN_EMU_USERPATH"), "/other")
            calls.append(args)
        return calls

    def dolphin(self):
        args, = self.calls(self.exe)
        self.assertEqual(args, ["--batch", "--user", str(self.work / "Dolphin"), "--exec", str(self.rom)])
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read(Path(args[2]) / "Config/Dolphin.ini")
        self.assertTrue(cfg.getboolean("Analytics", "PermissionAsked"))
        self.assertFalse(cfg.getboolean("Analytics", "Enabled"))
        self.assertTrue(cfg.getboolean("Display", "Fullscreen"))
        self.assertFalse(cfg.getboolean("Interface", "ConfirmStop"))
        self.assertFalse(cfg.getboolean("Core", "WiiSDCard"))
        self.assertEqual(cfg.getint("Core", "SlotB"), 255)
        return cfg

    def test_gc_native_card_exact_directory_including_equals(self):
        (self.save / "existing.gci").write_bytes(b"restored")
        self.assertEqual(self.launch("gc"), 12)
        cfg = self.dolphin()
        self.assertEqual(cfg.getint("Core", "SlotA"), 8)
        folder = Path(cfg["Core"]["GCIFolderAPathOverride"])
        self.assertEqual(folder, self.save)
        self.assertEqual((folder / "existing.gci").read_bytes(), b"restored")
        self.assertEqual(list(self.save.iterdir()), [self.save / "existing.gci"])

    def test_wii_only_actual_title_data_is_shared(self):
        # Disc-with-channel prefix; don't guess the title from filename or game ID.
        tool = self.script("dolphin-tool", 'print(json.dumps({"title_id": 0x0001000454455354}))')
        (self.save / "banner.bin").write_bytes(b"restored")
        self.assertEqual(self.launch("wii"), 12)
        self.assertEqual(self.calls(tool), [["header", "--json", "--input", str(self.rom)]])
        cfg = self.dolphin()
        self.assertEqual(cfg.getint("Core", "SlotA"), 255)
        self.assertNotIn("GCIFolderAPathOverride", cfg["Core"])
        self.assertFalse(cfg.getboolean("BluetoothPassthrough", "Enabled"))
        user = self.work / "Dolphin"
        title = user / "Wii/title/00010004/54455354"
        data = title / "data"
        self.assertEqual((data / "banner.bin").read_bytes(), b"restored")
        (title / "content").mkdir()
        (title / "content/title.tmd").touch()
        (user / "Wii/fst.bin").touch()
        (data / "slot").write_bytes(b"updated")
        self.assertEqual(self.launch("wii"), 12)
        self.assertEqual({p.name: p.read_bytes() for p in self.save.iterdir()},
                         {"banner.bin": b"restored", "slot": b"updated"})

    def test_wii_rejects_non_disc_title_and_header_errors(self):
        self.script("dolphin-tool", 'print(json.dumps({"title_id": 0x0000000100000002}))')
        with self.assertRaisesRegex(ValueError, "Wii"):
            self.launch("wii")
        self.script("dolphin-tool", "raise SystemExit(7)")
        self.assertEqual(self.launch("wii"), 7)
        self.assertFalse(self.exe.with_suffix(".log").exists())

    def test_wii_does_not_overwrite_a_different_data_directory(self):
        self.script("dolphin-tool", 'print(json.dumps({"title_id": 0x0001000054455354}))')
        data = self.work / "Dolphin/Wii/title/00010000/54455354/data"
        data.mkdir(parents=True)
        (data / "old").touch()
        with self.assertRaises(FileExistsError):
            self.launch("wii")
        self.assertTrue((data / "old").exists())
        self.assertFalse(self.exe.with_suffix(".log").exists())

    def test_ps2_bootstrap_once_and_use_local_firmware_sidecars(self):
        firmware = self.profile / "system/ps2"
        firmware.mkdir(parents=True)
        (firmware / "my dump.BIN").write_bytes(b"bios fixture")
        (firmware / "my dump.nvm").write_bytes(b"private")
        (self.save / "Mcd001.ps2").write_bytes(b"restored")
        self.exe = self.script("pcsx2-qt", r'''
root = Path(args[1]) / 'PCSX2'
if '-testconfig' in args:
    ini = root / 'inis/PCSX2.ini'
    ini.parent.mkdir(parents=True, exist_ok=True)
    ini.write_text('[UI]\nSettingsVersion = 1\nSetupWizardIncomplete = true\n'
                   '[Folders]\nBios = bios\nMemoryCards = memcards\n'
                   '[MemoryCards]\nSlot1_Enable = true\nSlot1_Filename = Mcd001.ps2\nSlot2_Enable = true\n'
                   '[Hotkeys]\nOpenPauseMenu = Keyboard/Escape\n')
    raise SystemExit(0)
raise SystemExit(13)
''')
        self.assertEqual(self.launch("ps2"), 13)
        user = self.work / "PCSX2"
        cfg = configparser.ConfigParser(interpolation=None)
        ini = user / "inis/PCSX2.ini"
        cfg.read(ini)
        self.assertEqual(cfg.getint("UI", "SettingsVersion"), 1)
        self.assertFalse(cfg.getboolean("UI", "SetupWizardIncomplete"))
        self.assertFalse(cfg.getboolean("UI", "ConfirmShutdown"))
        self.assertEqual(cfg["Hotkeys"]["OpenPauseMenu"], "Keyboard/Escape")
        self.assertTrue(cfg.getboolean("MemoryCards", "Slot1_Enable"))
        self.assertFalse(cfg.getboolean("MemoryCards", "Slot2_Enable"))
        cards = user / cfg["Folders"]["MemoryCards"]
        card = cards / cfg["MemoryCards"]["Slot1_Filename"]
        self.assertEqual(card.read_bytes(), b"restored")
        card.write_bytes(b"updated")
        bios = user / cfg["Folders"]["Bios"]
        image, = bios.iterdir()
        self.assertEqual(image.read_bytes(), b"bios fixture")
        image.with_suffix(".nvm").write_bytes(b"local")
        self.assertEqual(self.launch("ps2"), 13)
        args = ["-datapath", str(self.work)]
        boot = args + ["-nogui", "-fullscreen", "--", str(self.rom)]
        self.assertEqual(self.calls(self.exe), [args + ["-testconfig"], boot, boot])
        self.assertEqual((firmware / "my dump.nvm").read_bytes(), b"private")
        self.assertEqual({p.name: p.read_bytes() for p in self.save.iterdir()}, {"Mcd001.ps2": b"updated"})

    def test_ps2_requires_bios_and_propagates_config_failure(self):
        self.exe = self.script("pcsx2-qt", "raise SystemExit(9)")
        with self.assertRaisesRegex(ValueError, "system/ps2"):
            self.launch("ps2")
        self.assertFalse(self.exe.with_suffix(".log").exists())
        firmware = self.profile / "system/ps2"
        firmware.mkdir(parents=True, exist_ok=True)
        (firmware / "bios.bin").touch()
        self.assertEqual(self.launch("ps2"), 9)
        self.assertEqual(self.calls(self.exe), [["-datapath", str(self.work), "-testconfig"]])
        self.assertEqual(list(self.save.iterdir()), [])

    def test_refuses_unsafe_paths_before_boot(self):
        initial = self.save
        for path in (self.work, self.work / "nested", self.profile / "save\n[Core]"):
            self.save = path
            self.save.mkdir(parents=True, exist_ok=True)
            with self.assertRaises(ValueError):
                self.launch("gc")
        self.save = initial
        (self.work / "Dolphin").mkdir()
        (self.work / "Dolphin/Config").symlink_to(self.save)
        with self.assertRaises(ValueError):
            self.launch("gc")
        self.assertFalse(self.exe.with_suffix(".log").exists())
        self.assertEqual(list(self.save.iterdir()), [])

    def test_wii_fresh_client_and_recreated_save_directory(self):
        self.script("dolphin-tool", 'print(json.dumps({"title_id": 0x0001000054455354}))')
        self.exe = self.script("dolphin-emu", '''
slot = Path(args[2]) / 'Wii/title/00010000/54455354/data/sub/slot'
slot.parent.mkdir(exist_ok=True)
slot.write_bytes(slot.read_bytes() + b'!' if slot.exists() else b'1')
''')
        self.assertEqual(self.launch("wii"), 0)
        saved = (self.save / "sub/slot").read_bytes()
        self.assertEqual(saved, b"1")
        self.work = self.profile / "other/work"
        self.save = self.profile / "other/pending"
        (self.save / "sub").mkdir(parents=True)
        (self.save / "sub/slot").write_bytes(saved)
        self.assertEqual(self.launch("wii"), 0)
        self.assertEqual((self.save / "sub/slot").read_bytes(), b"1!")
