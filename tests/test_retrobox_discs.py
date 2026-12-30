import configparser
import ctypes as c
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BOX = Path(__file__).resolve().parents[1] / "modules/repo/retrobox"


class Gamepads(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("gamepads", BOX / "gamepads.py")
        assert spec is not None and spec.loader is not None
        self.gamepads = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.gamepads)
        self.sdl = self.enterContext(patch("ctypes.CDLL")).return_value
        self.sdl.SDL_Init.return_value = True

    def devices(self, indices, names):
        ids = (c.c_uint32 * (len(indices) + 1))(*indices)

        def joysticks(count):
            c.cast(count, c.POINTER(c.c_int))[0] = len(indices)
            return ids

        self.sdl.SDL_GetJoysticks.side_effect = joysticks
        self.sdl.SDL_IsGamepad.side_effect = names.__contains__
        self.sdl.SDL_GetJoystickPlayerIndexForID.side_effect = indices.__getitem__
        self.sdl.SDL_GetGamepadNameForID.side_effect = names.__getitem__
        return ids

    def test_raw_joystick_reserves_slot_before_gamepads(self):
        self.devices({2: 0, 1: -1, 3: 1}, {2: b"One", 3: b"Two"})
        self.assertEqual(self.gamepads.detect(BOX), [(1, "One"), (2, "Two")])
        self.assertIs(self.sdl.SDL_IsGamepad.restype, c.c_bool)

    def test_duplicate_indices_and_late_joystick_do_not_limit_slots_to_four(self):
        self.devices({7: 3, 2: 3, 4: -1, 8: 0, 5: 6, 9: -1},
                     {7: b"A", 2: b"B", 4: b"C", 8: b"D", 5: b"E"})
        self.assertEqual(self.gamepads.detect(BOX), [(3, "A"), (1, "B"), (2, "C"), (4, "D")])

    def test_empty_device_list(self):
        self.devices({}, {})
        self.assertEqual(self.gamepads.detect(BOX), [])

    def test_missing_name_releases_joysticks_and_quits(self):
        ids = self.devices({1: 0}, {1: None})
        with self.assertRaisesRegex(ValueError, "gamepad name"):
            self.gamepads.detect(BOX)
        self.sdl.SDL_free.assert_called_once_with(ids)
        self.sdl.SDL_Quit.assert_called_once_with()

    def test_failed_enumeration_quits(self):
        self.sdl.SDL_GetJoysticks.return_value = None
        with self.assertRaisesRegex(RuntimeError, "Cannot list SDL"):
            self.gamepads.detect(BOX)
        self.sdl.SDL_Quit.assert_called_once_with()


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

    def launch(self, system, pads=()):
        with patch.dict(os.environ, HOME="/other", XDG_CACHE_HOME="/other",
                        XDG_RUNTIME_DIR="/run/session", DOLPHIN_EMU_USERPATH="/other"):
            return self.discs.run(system, self.exe, self.rom, self.profile, self.work, self.save, pads=pads)

    def calls(self, exe, *, pads=False):
        work = self.work / "pads" if pads else self.work
        calls = []
        for line in exe.with_suffix(".log").read_text().splitlines():
            args, cwd, env = json.loads(line)
            self.assertEqual(Path(cwd), work)
            self.assertEqual(Path(env["HOME"]), work)
            for key in ("CONFIG", "CACHE", "DATA", "STATE"):
                self.assertIn(work, Path(env[f"XDG_{key}_HOME"]).parents)
            self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/session")
            self.assertNotEqual(env.get("DOLPHIN_EMU_USERPATH"), "/other")
            calls.append(args)
        return calls

    def dolphin(self, *, pads=False):
        args, = self.calls(self.exe, pads=pads)
        work = self.work / "pads" if pads else self.work
        self.assertEqual(args, ["--batch", "--user", str(work / "Dolphin"), "--exec", str(self.rom)])
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read(Path(args[2]) / "Config/Dolphin.ini")
        self.assertTrue(cfg.getboolean("Analytics", "PermissionAsked"))
        self.assertFalse(cfg.getboolean("Analytics", "Enabled"))
        self.assertTrue(cfg.getboolean("Display", "Fullscreen"))
        self.assertFalse(cfg.getboolean("Interface", "ConfirmStop"))
        self.assertFalse(cfg.getboolean("Core", "WiiSDCard"))
        self.assertEqual(cfg.getint("Core", "SlotB"), 255)
        return cfg

    def test_gc_assigns_each_same_name_pad_and_refreshes_devices(self):
        pads = [(0, "Xbox One"), (1, "Xbox One"), (2, "Other")]
        self.assertEqual(self.launch("gc", pads), 12)
        cfg = self.dolphin(pads=True)
        self.assertEqual([cfg.getint("Core", f"SIDevice{i}") for i in range(4)], [6, 6, 6, 0])
        folder = self.work / "pads/Dolphin/Config"
        inputs = configparser.ConfigParser()
        inputs.read([folder / "GCPadNew.ini", folder / "Hotkeys.ini"])
        self.assertEqual([inputs[f"GCPad{i}"]["Device"] for i in range(1, 4)],
                         ["SDL/0/Xbox One", "SDL/1/Xbox One", "SDL/0/Other"])
        self.assertEqual(inputs["GCPad2"]["Buttons/A"], "`Button S`")
        self.assertEqual(inputs["GCPad1"]["Main Stick/Up"], "`Left Y+`")
        self.assertEqual(inputs["GCPad1"]["Triggers/L-Analog"], "`Trigger L`")
        self.assertEqual(inputs["Hotkeys"]["Device"], "SDL/0/Xbox One")
        self.assertEqual(inputs["Hotkeys"]["General/Exit"], "`Back` & `Thumb R`")
        self.assertEqual(self.launch("gc", [(0, "8BitDo")]), 12)
        self.assertNotIn("Xbox One", (folder / "GCPadNew.ini").read_text())
        self.assertIn("SDL/0/8BitDo", (folder / "Hotkeys.ini").read_text())
        self.assertEqual(list(self.save.iterdir()), [])

    def test_desktop_keyboard_settings_survive_dolphin_rewriting_pad_files(self):
        folder = self.work / "Dolphin/Config"
        folder.mkdir(parents=True)
        ini = folder / "GCPadNew.ini"
        keyboard = "[GCPad1]\nDevice = Keyboard\nButtons/A = K\n"
        ini.write_text(keyboard)
        self.exe = self.script("dolphin-emu", """
ini = Path(args[2]) / 'Config/GCPadNew.ini'
if 'SDL/' in ini.read_text():
    ini.write_text('[GCPad1]\\nDevice = SDL/0/One\\n')
""")
        self.assertEqual(self.launch("gc", [(0, "One")]), 0)
        self.assertEqual(self.launch("gc"), 0)
        self.assertEqual(ini.read_text(), keyboard)

    def test_wii_emulates_separate_remotes_with_nunchuks(self):
        self.script("dolphin-tool", 'print(json.dumps({"title_id": 0x0001000054455354}))')
        self.assertEqual(self.launch("wii", [(0, "One"), (1, "One")]), 12)
        inputs = configparser.ConfigParser()
        inputs.read(self.work / "pads/Dolphin/Config/WiimoteNew.ini")
        for port in (1, 2):
            pad = inputs[f"Wiimote{port}"]
            self.assertEqual(pad["Device"], f"SDL/{port - 1}/One")
            self.assertEqual(pad["Source"], "1")
            self.assertEqual(pad["Extension"], "Nunchuk")
            self.assertEqual(pad["Nunchuk/Stick/Up"], "`Left Y+`")
            self.assertEqual(pad["IR/Up"], "`Right Y+`")
        self.assertEqual(list(self.save.iterdir()), [])

    def test_controller_files_cannot_redirect_to_saves_or_inject_config(self):
        folder = self.work / "pads/Dolphin/Config"
        folder.mkdir(parents=True)
        with self.assertRaises(ValueError):
            self.launch("gc", [(0, "Pad\n[Core]\nSlotA = 0")])
        (folder / "GCPadNew.ini").symlink_to(self.save / "unexpected")
        with self.assertRaises(ValueError):
            self.launch("gc", [(0, "Pad")])
        self.assertEqual(list(self.save.iterdir()), [])
        self.assertFalse(self.exe.with_suffix(".log").exists())

    def test_ps2_assigns_sdl_slots_and_preserves_keyboard_without_pads(self):
        firmware = self.profile / "system/ps2"
        firmware.mkdir(parents=True)
        (firmware / "image.bin").touch()
        ini = self.work / "PCSX2/inis/PCSX2.ini"
        ini.parent.mkdir(parents=True)
        ini.write_text("[UI]\nSettingsVersion = 1\n[Pad1]\nCross = Keyboard/K\n"
                       "[Hotkeys]\nOpenPauseMenu = Keyboard/Escape\n")
        keyboard = ini
        ini = self.work / "pads/PCSX2/inis/PCSX2.ini"
        ini.parent.mkdir(parents=True)
        ini.write_bytes(keyboard.read_bytes())
        self.assertEqual(self.launch("ps2", [(1, "One"), (3, "Two")]), 12)
        cfg = configparser.ConfigParser()
        cfg.read(ini)
        self.assertEqual(cfg["Pad1"]["Cross"], "SDL-1/FaceSouth")
        self.assertEqual(cfg["Pad2"]["Type"], "DualShock2")
        self.assertEqual(cfg["Pad2"]["LUp"], "SDL-3/-LeftY")
        self.assertEqual(cfg["Pad2"]["R2"], "SDL-3/+RightTrigger")
        self.assertEqual(cfg["Hotkeys"]["ShutdownVM"], "SDL-1/Back & SDL-1/RightStick")
        self.assertEqual(cfg["Hotkeys"]["OpenPauseMenu"], "Keyboard/Escape")
        self.assertEqual(self.launch("ps2", [(0, "Local")]), 12)
        cfg.read(ini)
        self.assertEqual(cfg["Pad2"]["Type"], "None")
        self.assertEqual(cfg["Pad1"]["Cross"], "SDL-0/FaceSouth")
        self.assertEqual(self.launch("ps2"), 12)
        cfg = configparser.ConfigParser()
        cfg.read(keyboard)
        self.assertEqual(cfg["Pad1"]["Cross"], "Keyboard/K")
        self.assertNotIn("ShutdownVM", cfg["Hotkeys"])
        self.assertEqual(list(self.save.iterdir()), [])

    def test_firmware_runs_after_eligibility_checks_but_before_pending(self):
        from unittest.mock import Mock

        with patch.object(sys, "path", [str(BOX), *sys.path]):
            native = importlib.import_module("native")
        bundle = self.root / "bundle"
        pads, firmware = Mock(), Mock()
        with patch.dict(sys.modules, discs=self.discs, gamepads=pads, firmware=firmware), \
                patch.dict(os.environ, RETROBOX_CLIENT="Wolf"):
            pads.detect.return_value = []
            with self.assertRaisesRegex(ValueError, "Moonlight"):
                native.run(self.profile, bundle, "ps2", "8", self.rom)
            firmware.ensure.assert_not_called()
            pads.detect.return_value = [(0, "Wolf")]

            def interrupt(home, name):
                self.assertFalse((home / "native" / name / "8/pending").exists())
                raise KeyboardInterrupt

            for system, ext in [("ps2", "iso"), ("xbox", "iso"), ("dreamcast", "chd")]:
                rom = self.rom.with_suffix("." + ext)
                rom.touch()
                pending = self.profile / "native" / system / "8/pending"
                fetch = firmware.optional if system == "dreamcast" else firmware.ensure
                fetch.reset_mock()
                pending.mkdir(parents=True, exist_ok=True)
                with self.assertRaisesRegex(ValueError, "Interrupted save"):
                    native.run(self.profile, bundle, system, "8", rom)
                fetch.assert_not_called()
                pending.rmdir()

                fetch.side_effect = interrupt
                with self.assertRaises(KeyboardInterrupt):
                    native.run(self.profile, bundle, system, "8", rom)
                fetch.assert_called_once_with(self.profile, system)
                self.assertFalse(pending.exists())
                self.assertFalse((pending.parent / "current.sav").exists())

    def test_wolf_requires_a_pad_and_only_seals_game_data(self):
        from unittest.mock import Mock

        spec = importlib.util.spec_from_file_location("native", BOX / "native.py")
        native = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(native)
        gamepads = Mock()
        exe = self.script("dolphin-emu", """
import configparser
config = Path(args[2]) / 'Config'
ini = configparser.ConfigParser()
ini.read([config/'Dolphin.ini', config/'GCPadNew.ini'])
assert ini['GCPad1']['Device'] == 'SDL/0/' + os.environ['RETROBOX_CLIENT']
card = Path(ini['Core']['GCIFolderAPathOverride']) / 'slot.gci'
card.write_bytes((card.read_bytes() if card.exists() else b'') + b'progress')
""")
        bundle = self.root / "bundle"
        (bundle / "bin").mkdir(parents=True)
        (bundle / "bin/dolphin-emu").symlink_to(exe)
        with patch.dict(sys.modules, discs=self.discs, gamepads=gamepads), \
                patch.dict(os.environ, RETROBOX_CLIENT="Wolf"):
            path = self.profile / "native/gc/8"
            gamepads.detect.return_value = []
            with self.assertRaisesRegex(ValueError, "Moonlight"):
                native.run(self.profile, bundle, "gc", "8", self.rom)
            self.assertFalse((path / "pending").exists())
            self.assertFalse((bundle / "bin/dolphin-emu.log").exists())
            gamepads.detect.return_value = [(0, "Wolf")]
            native.run(self.profile, bundle, "gc", "8", self.rom)
            gamepads.detect.assert_called_with(bundle)
            saved = (path / "current.sav").read_bytes()
            self.assertNotIn(b"Wolf", saved)
            desktop = self.root / "PC"
            dest = desktop / "native/gc/8"
            dest.mkdir(parents=True)
            (dest / "current.sav").write_bytes(saved)
            os.environ["RETROBOX_CLIENT"] = "Desktop"
            gamepads.detect.return_value = [(0, "Desktop")]
            native.run(desktop, bundle, "gc", "8", self.rom)
            with native.session(dest) as view:
                self.assertEqual([p.name for p in view.iterdir()], ["slot.gci"])
                self.assertEqual((view / "slot.gci").read_bytes(), b"progressprogress")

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
