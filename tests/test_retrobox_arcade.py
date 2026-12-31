"""ES-DE arcade routes and automatic checkpoints, without any commercial ROMs."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

BOX = Path(__file__).resolve().parents[1] / "modules/repo/retrobox"
MAME = ["mame2003_plus", "mame2003"]
FBA = ["fbneo", "fbalpha2012_cps1", "fbalpha2012_cps2"]
WEB = {"arcade": MAME + FBA, "mame": MAME, "fbneo": ["fbneo"], "fba": FBA,
       "neogeoaes": ["fbneo"], "neogeomvs": ["fbneo"]}


class Arcade(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(BOX), *sys.path]))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_emulatorjs_choices_and_default_order(self):
        import runtime
        self.assertLessEqual(WEB.keys(), runtime.CATALOG.keys())
        for tv in (False, True):
            profile = self.root / ("tv" if tv else "pc")
            runtime.prepare(profile, self.root / "roms", "", "/app", list(WEB), tv)
            xml = (profile / "ES-DE/custom_systems/es_systems.xml").read_text()
            systems = ET.fromstring("<root>" + xml + "</root>").findall("systemList/system")
            self.assertEqual([e.findtext("name") for e in systems], list(WEB))
            for node, (system, choices) in zip(systems, WEB.items(), strict=True):
                self.assertEqual(node.findtext("platform"), "arcade")
                self.assertEqual(node.findtext("extension"), ".zip .ZIP")
                self.assertEqual([e.get("label") for e in node.findall("command")], choices)
                self.assertEqual([e.text for e in node.findall("command")], [
                    f"/app/bin/retrobox-native {system} %RETROBOXID% %ROM% {core}" for core in choices])
                self.assertEqual(runtime.CATALOG[system]["native"], "retroarch")

    def test_flycast_console_and_arcade_routes(self):
        import runtime
        systems = ["dreamcast", "naomi", "naomi2", "naomigd", "atomiswave"]
        self.assertTrue(set(systems) <= runtime.CATALOG.keys())
        for tv in (False, True):
            profile = self.root / ("tv" if tv else "pc")
            runtime.prepare(profile, self.root / "roms", "", "/app", systems, tv)
            xml = (profile / "ES-DE/custom_systems/es_systems.xml").read_text()
            nodes = ET.fromstring("<root>" + xml + "</root>").findall("systemList/system")
            for name, node in zip(systems, nodes, strict=True):
                console = name == "dreamcast"
                self.assertEqual(node.findtext("theme"), name)
                self.assertEqual(node.findtext("platform"), name if console else "arcade")
                self.assertEqual(node.findtext("extension"), ".chd .CHD .cdi .CDI" if console else ".zip .ZIP")
                self.assertEqual(node.findtext("command"),
                                 f"/app/bin/retrobox-native {name} %RETROBOXID% %ROM%" +
                                 ("" if console else " flycast"))
                self.assertIn('label="flycast"', ET.tostring(node, encoding="unicode"))

    def set_game(self):
        self.bundle = self.root / "bundle"
        self.pc = self.root / "pc"
        self.tv = self.root / "tv"
        self.rom = self.root / "board.zip"
        self.rom.write_bytes(b"synthetic board v1")
        self.exe = self.bundle / "bin/retroarch"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_text('''#!/usr/bin/env python3
import sys
from pathlib import Path
settings = dict(s.split(" = ", 1) for s in Path(sys.argv[sys.argv.index("--appendconfig") + 1]).read_text().splitlines())
for flag in ("savestate_auto_save", "savestate_auto_load", "stdin_cmd_enable"):
    assert settings[flag] == '"true"'
assert settings["network_cmd_enable"] == '"false"'
assert settings["state_slot"] == '"0"'
folder = Path(settings["savestate_directory"].strip('"'))
state = folder / (Path(sys.argv[-1]).stem + ".state.auto")
if state.exists() and "--verbose" in sys.argv:
    assert settings["user_language"] == '"0"'
    print(f'[INFO] [State] Auto-loading save state from "{state}" succeeded.', file=sys.stderr)
old = state.read_bytes()[16] if state.exists() else 0
Path("loaded").write_text(str(old))
state.write_bytes(b"RASTATE\\x01MEM \\x08\\0\\0\\0" + bytes([old + 1])*8 + b"END \\0\\0\\0\\0")
''')
        self.exe.chmod(0o755)

    def test_flycast_requires_arcade_bios_before_staging_and_resumes(self):
        import shutil

        import firmware
        import native
        self.set_game()
        self.exe.write_text(self.exe.read_text() + '''
assert Path(sys.argv[-2]).name == "flycast_libretro.so"
nvram = Path(settings["savefile_directory"].strip('"')) / "reicast/board.zip.nvmem"
nvram.parent.mkdir(exist_ok=True)
if old:
    assert nvram.read_bytes() == b"score"
nvram.write_bytes(b"score")
''')
        for system in ("naomi", "naomi2", "naomigd", "atomiswave"):
            key = Path("native") / system / "18"
            args = self.bundle, system, "18", self.rom, "flycast"
            with patch.object(firmware, "ensure", side_effect=ValueError("No BIOS")) as fetch:
                with self.assertRaisesRegex(ValueError, "No BIOS"):
                    native.run(self.pc, *args)
                fetch.assert_called_once_with(self.pc, system)
                self.assertFalse((self.pc / key / "pending").exists())
            with patch.object(firmware, "ensure") as fetch:
                native.run(self.pc, *args)
                (self.tv / key).mkdir(parents=True)
                shutil.copy(self.pc / key / "current.sav", self.tv / key)
                native.run(self.tv, *args)
                fetch.assert_called_with(self.tv, system)
                self.assertEqual((self.tv / key / "local/loaded").read_text(), "1")
                sizes = {}
                native.read_bundle(self.tv / key, self.tv / key / "current.sav", sizes=sizes)
                self.assertEqual(sizes[Path("flycast/saves/reicast/board.zip.nvmem")], 5)

    def test_flycast_special_board_requires_its_own_bios_instead_of_naomi(self):
        import native
        self.set_game()
        folder = self.pc / "system/dc"
        folder.mkdir(parents=True)
        default = folder / "naomi.zip"
        default.write_bytes(b"generic")
        rom = self.rom.rename(self.root / "hotd2.ZIP")
        args = (self.pc, self.bundle, "naomi", "18", rom, "flycast")
        with self.assertRaisesRegex(ValueError, "Pair"):
            native.run(*args)
        self.assertFalse((self.pc / "native/naomi/18/pending").exists())
        default.unlink()
        (folder / "hod2bios.zip").write_bytes(b"manual")
        native.run(*args)
        self.assertTrue((self.pc / "native/naomi/18/current.sav").exists())
        other = rom.rename(self.root / "hotd2x.zip")
        with self.assertRaisesRegex(ValueError, "Pair"):
            native.run(self.pc, self.bundle, "naomi", "19", other, "flycast")

    def test_flycast_preserves_board_memory_and_rejects_core_load_errors(self):
        import firmware
        import native
        self.set_game()
        args = (self.pc, self.bundle, "atomiswave", "31", self.rom, "flycast")
        root = self.pc / "native/atomiswave/31"
        for ext in ("nvmem", "nvmem2", "eeprom"):
            chip = Path(f"flycast/saves/reicast/board.zip.{ext}")
            with self.assertRaisesRegex(ValueError, "truncated"):
                native.check_sizes({chip: 1}, {chip: 64}, "atomiswave")
        with patch.object(firmware, "ensure"):
            native.run(*args)
            before = (root / "current.sav").read_bytes()
            self.exe.write_text(self.exe.read_text() +
                                'print("[libretro ERROR] Loading state failed: test", file=sys.stderr)\n')
            with self.assertRaisesRegex(ValueError, "state error"):
                native.run(*args)
            with self.assertRaisesRegex(ValueError, "state error"):
                native.recover(root)
            self.assertEqual((root / "current.sav").read_bytes(), before)

    def test_gdrom_resume_is_bound_to_disc_and_romm_id(self):
        import firmware
        import native
        self.set_game()
        folder = self.root / "roms/naomi/board.zip"
        (folder / "board").mkdir(parents=True)
        self.rom = self.rom.rename(folder / "board.zip")
        marker = folder / ".retrobox-6"
        marker.touch()
        disc = folder / "board/gdl-0001.chd"
        disc.write_bytes(b"first")
        args = (self.pc, self.bundle, "naomi", "6", self.rom, "flycast")
        root = self.pc / "native/naomi/6"
        with patch.object(firmware, "ensure"):
            native.run(*args)
            before = (root / "current.sav").read_bytes()
            disc.write_bytes(b"other")
            with self.assertRaisesRegex(ValueError, "ROM set"):
                native.run(*args)
            disc.write_bytes(b"first")
            marker.unlink()
            with self.assertRaisesRegex(ValueError, "GD-ROM"):
                native.run(*args)
            self.assertEqual((root / "current.sav").read_bytes(), before)
            self.assertFalse((root / "pending").exists())

    def test_resume_after_sync_and_separate_core_slots(self):
        import shutil

        import native
        self.set_game()
        key = Path("native/arcade/76")
        native.run(self.pc, self.bundle, "arcade", "76", self.rom, "fbneo")
        self.assertEqual((self.pc / key / "local/loaded").read_text(), "0")
        (self.tv / key).mkdir(parents=True)
        shutil.copy(self.pc / key / "current.sav", self.tv / key)
        for core, start in (("fbneo", 1), ("mame2003", 0), ("fbneo", 2)):
            native.run(self.tv, self.bundle, "arcade", "76", self.rom, core)
            self.assertEqual((self.tv / key / "local/loaded").read_text(), str(start))
        self.assertTrue((self.tv / key / "previous.sav").exists())
        for core in ("../fbneo", "flycast", "", None):
            with self.assertRaises(ValueError):
                native.run(self.tv, self.bundle, "arcade", "76", self.rom, core)
    def test_periodic_saves_use_one_process_private_pipe(self):
        import arcade
        import native
        self.set_game()
        code = self.exe.read_text().replace('old = state.', '''assert sys.stdin.readline() == "SAVE_STATE\\n"
assert sys.stdin.readline() == "SAVE_STATE\\n"
old = state.''')
        self.exe.write_text(code)
        with patch.object(arcade, "INTERVAL", 0.03):
            native.run(self.pc, self.bundle, "mame", "9", self.rom, "mame2003")
        self.assertTrue((self.pc / "native/mame/9/current.sav").is_file())

    def test_truncated_resume_never_replaces_last_score(self):
        import native
        self.set_game()
        args = (self.pc, self.bundle, "arcade", "4", self.rom, "fbneo")
        native.run(*args)
        root = self.pc / "native/arcade/4"
        before = (root / "current.sav").read_bytes()
        self.exe.write_text(self.exe.read_text() + '\nstate.write_bytes(state.read_bytes()[:-1])\n')
        with self.assertRaises(ValueError):
            native.run(*args)
        self.assertEqual((root / "current.sav").read_bytes(), before)
        with self.assertRaises(ValueError):
            native.recover(root)
        self.assertEqual((root / "current.sav").read_bytes(), before)

    def test_different_board_or_renamed_archive_does_not_silently_reset(self):
        import native
        self.set_game()
        args = (self.pc, self.bundle, "arcade", "6", self.rom, "fbneo")
        native.run(*args)
        root = self.pc / "native/arcade/6"
        before = (root / "current.sav").read_bytes()
        self.rom.write_bytes(b"replacement set")
        with self.assertRaisesRegex(ValueError, "ROM set"):
            native.run(*args)
        self.assertFalse((root / "pending").exists())
        self.assertEqual((root / "current.sav").read_bytes(), before)

    def test_first_launch_failures_do_not_leave_board_only_pending(self):
        import native
        self.set_game()
        args = (self.pc, self.bundle, "fba", "8", self.rom, "fbneo")
        root = self.pc / "native/fba/8"
        share = self.root / "controls"
        share.mkdir()
        (share / "fba-8-fbneo.rmp").write_text('FinalBurn Neo\n#include "bad.cfg"\n')
        with (patch.dict("os.environ", RETROBOX_CONTROLS=str(share)),
              self.assertRaisesRegex(ValueError, "remap format")):
            native.run(*args)
        self.assertFalse((root / "pending").exists())
        self.exe.unlink()
        with self.assertRaises(FileNotFoundError):
            native.run(*args)
        self.assertFalse((root / "pending").exists())
        self.assertFalse((root / "current.sav").exists())

    def test_first_launch_scan_error_keeps_unverified_state_blocked(self):
        import errno
        import os

        import native
        self.set_game()
        root = self.pc / "native/fba/8"
        folder = root / "pending/fbneo"
        states = folder / "states"
        self.exe.write_text(self.exe.read_text() +
                            '\nprint("[ERROR] [State] Failed to save state", file=sys.stderr)\n')
        scandir = os.scandir
        injected = False

        def transient_error(path):
            nonlocal injected
            if not injected and not isinstance(path, int) and Path(path) == states:
                injected = True
                raise OSError(errno.EIO, "unreadable state directory")
            return scandir(path)

        with patch("os.scandir", transient_error), self.assertRaises((OSError, ValueError)):
            native.run(self.pc, self.bundle, "fba", "8", self.rom, "fbneo")
        self.assertTrue(injected)
        self.assertTrue((states / "board.state.auto").is_file())
        self.assertTrue((folder / "board").is_file())
        self.assertTrue((root / "pending/.state-error").is_file())
        with self.assertRaisesRegex(ValueError, "state error"):
            native.recover(root)
        self.assertFalse((root / "current.sav").exists())

    def test_first_state_error_without_payload_allows_retry(self):
        import native
        self.set_game()
        args = (self.pc, self.bundle, "fba", "8", self.rom, "fbneo")
        root = self.pc / "native/fba/8"
        code = self.exe.read_text()
        self.exe.write_text(code.split("state.write_bytes")[0] + '''
print("[ERROR] [State] Failed to save state", file=sys.stderr)
''')
        with self.assertRaisesRegex(ValueError, "RetroArch reported a state error"):
            native.run(*args)
        self.assertFalse((root / "pending").exists())
        self.assertFalse((root / "current.sav").exists())
        self.exe.write_text(code)
        native.run(*args)
        self.assertTrue((root / "current.sav").is_file())

    def test_spawn_failure_on_resume_does_not_strand_pending(self):
        import native
        self.set_game()
        args = ("fba", "8", self.rom, "fbneo")
        root = self.pc / "native/fba/8"
        native.run(self.pc, self.bundle, *args)
        before = (root / "current.sav").read_bytes()
        self.exe.unlink()
        for bundle, error in ((self.bundle, FileNotFoundError), (self.root / "invalid\0path", ValueError)):
            with self.assertRaises(error):
                native.run(self.pc, bundle, *args)
            self.assertFalse((root / "pending").exists())
            self.assertEqual((root / "current.sav").read_bytes(), before)

    def test_recover_newer_periodic_state_only_after_explicit_recovery(self):
        import native
        self.set_game()
        key = self.pc / "native/fba/8"
        args = (self.pc, self.bundle, "fba", "8", self.rom, "fbneo")
        native.run(*args)
        code = self.exe.read_text()
        self.exe.write_text(code.replace("state.write_bytes", "state.with_suffix('').write_bytes") +
                            "\nraise SystemExit(9)\n")
        with self.assertRaisesRegex(ValueError, "Unfinished"):
            native.run(*args)
        with self.assertRaisesRegex(ValueError, "Interrupted"):
            native.run(*args)
        native.recover(key)
        self.exe.write_text(code)
        native.run(*args)
        self.assertEqual((key / "local/loaded").read_text(), "2")

    def test_remaps_shared_both_ways_not_bundled_or_applied_to_laptop(self):
        import native
        self.set_game()
        share = self.root / "controls"
        share.mkdir()
        self.exe.write_text(self.exe.read_text() + '''
folder = Path(settings["input_remapping_directory"].strip('"')) / "FinalBurn Neo"
folder.mkdir(parents=True, exist_ok=True)
rmp = folder / "board.rmp"
axes = 'input_player1_stk_l_x+ = "16"\\ninput_player1_stk_r_y- = "23"\\n'
axes += 'input_player1_key_l_x+ = "97"\\ninput_player1_key_r_y- = "98"\\n'
if rmp.exists():
    assert rmp.read_text().endswith(axes)
old = int(rmp.read_text().split('"')[1]) if rmp.exists() else 0
Path("buttons").write_text(str(old))
rmp.write_text(f'input_player1_btn_b = "{old + 1}"\\n' + axes)
''')
        def run(home, expected, game="8"):
            native.run(home, self.bundle, "fba", game, self.rom, "fbneo")
            root = home / "native/fba" / game
            self.assertEqual((root / "local/buttons").read_text(), str(expected))
            self.assertNotIn(b"input_player", (root / "current.sav").read_bytes())
        with patch.dict("os.environ", RETROBOX_CONTROLS=str(share)):
            run(self.pc, 0)
            run(self.tv, 1)
            run(self.pc, 2)
            run(self.tv, 0, "11")
        run(self.root / "laptop", 0)

    def test_resume_requires_success_for_the_right_load_not_exit_save(self):
        import native
        self.set_game()
        code = self.exe.read_text()
        success = 'Auto-loading save state from "{state}" succeeded.'
        for game, message in (("1", 'Auto-loading save state from "{state}" failed.'),
                              ("2", 'Auto-loading save state from "{state}.other" succeeded.'),
                              ("3", "Starting")):
            with self.subTest(message=message):
                args = (self.pc, self.bundle, "mame", game, self.rom, "mame2003")
                self.exe.write_text(code)
                native.run(*args)
                root = self.pc / "native/mame" / game
                before = (root / "current.sav").read_bytes()
                self.exe.write_text(code.replace(success, message).replace("old + 1", "0") + '''
print(f'[INFO] [State] Auto save state to "{state}" succeeded.', file=sys.stderr)
''')
                with self.assertRaisesRegex(ValueError, "state error"):
                    native.run(*args)
                with self.assertRaisesRegex(ValueError, "state error"):
                    native.recover(root)
                self.assertEqual((root / "current.sav").read_bytes(), before)

    def test_core_rejecting_resume_cannot_replace_good_save_with_fresh_boot(self):
        import native
        self.set_game()
        args = (self.pc, self.bundle, "mame", "7", self.rom, "mame2003")
        native.run(*args)
        path = self.pc / "native/mame/7/current.sav"
        before = path.read_bytes()
        self.exe.write_text(self.exe.read_text().replace("old + 1", "0") + '''
if "--verbose" in sys.argv or settings.get("log_verbosity") == '"true"':
    print("[ERROR] [State] Failed to load state", file=sys.stderr)
''')
        with self.assertRaisesRegex(ValueError, "RetroArch reported a state error"):
            native.run(*args)
        self.assertEqual(path.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "state error"):
            native.recover(path.parent)
        self.assertEqual(path.read_bytes(), before)
        cold = path.parent / "pending/mame2003/states/board.state.auto"
        self.assertEqual(cold.read_bytes()[16], 0)

    def test_rejected_state_with_no_free_inodes_still_blocks_recovery(self):
        import errno

        import native
        self.set_game()
        args = (self.pc, self.bundle, "mame", "7", self.rom, "mame2003")
        native.run(*args)
        root = self.pc / "native/mame/7"
        before = (root / "current.sav").read_bytes()
        self.assertNotIn(b".state-error", before)
        self.exe.write_text(self.exe.read_text().replace("old + 1", "0") + '''
assert (folder.parents[1] / ".state-error").is_file()
print("[ERROR] [State] Failed to load state", file=sys.stderr)
''')
        with (patch.object(Path, "replace", side_effect=OSError(errno.ENOSPC, "disk full")),
              patch.object(Path, "touch", side_effect=OSError(errno.ENOSPC, "disk full")),
              self.assertRaisesRegex(ValueError, "RetroArch reported a state error")):
            native.run(*args)
        with self.assertRaisesRegex(ValueError, "state error"):
            native.recover(root)
        self.assertEqual((root / "current.sav").read_bytes(), before)

    def test_broken_stderr_does_not_hide_a_later_state_error(self):
        import native
        self.set_game()
        args = (self.pc, self.bundle, "mame", "7", self.rom, "mame2003")
        native.run(*args)
        self.exe.write_text(self.exe.read_text() + '''
print("[INFO] Starting", file=sys.stderr)
print("[ERROR] [State] Failed to load state", file=sys.stderr)
''')
        with patch.object(sys, "stderr") as sink:
            sink.buffer.write.side_effect = BrokenPipeError
            with self.assertRaisesRegex(ValueError, "RetroArch reported a state error"):
                native.run(*args)
        with self.assertRaisesRegex(ValueError, "state error"):
            native.recover(self.pc / "native/mame/7")

    def test_remaps_reject_config_directives_links_and_hardware_assignments(self):
        import arcade
        file = self.root / "bad.rmp"
        for line in ('#include "unrelated.cfg"', 'input_player1_joypad_index = "1"', 'input_driver = "x"',
                     'input_player1_btn_b+ = "1"', 'input_player1_stk_l_z- = "1"', 'input_player1_stk_l_x++ = "1"',
                     'input_player1_key_l_z- = "1"', 'input_player1_key_r_y-- = "1"'):
            file.write_text("FinalBurn Neo\n" + line)
            with self.assertRaises(ValueError):
                arcade._mapping(file)
        link = self.root / "link.rmp"
        link.symlink_to(file)
        with self.assertRaises(OSError):
            arcade._mapping(link)
