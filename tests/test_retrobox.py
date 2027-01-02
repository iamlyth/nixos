import importlib.util
import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
BOX = ROOT / "modules/repo/retrobox"


def load(name):
    spec = importlib.util.spec_from_file_location(name, BOX / (name + ".py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fragment(path):
    return ET.fromstring("<settings>" + path.read_text() + "</settings>")


class Profiles(unittest.TestCase):
    def test_pairings_and_saves_private_despite_one_library(self):
        with tempfile.TemporaryDirectory() as d:
            rb = load("runtime")
            library = Path(d) / "ROMs & games"
            desktop, wolf = Path(d) / "desktop", Path(d) / "tv"
            for home in (desktop, wolf):
                rb.prepare(home, library, "https://romm.example", "/app", ["gb", "gba"], home == wolf)
                cfg = fragment(home / "ES-DE/settings/es_settings.xml")
                self.assertEqual(cfg.find("string[@name='ROMDirectory']").get("value"), str(library))
                self.assertEqual(cfg.find("string[@name='RomMServerURL']").get("value"), "https://romm.example")
                self.assertFalse(cfg.findall("*[@name='RomMToken']"))
                rc = (home / ".config/retroarch/retroarch.cfg").read_text()
                self.assertIn(str(home / "saves"), rc)
                self.assertIn('gamemode_enable = "false"', rc.splitlines())
                self.assertIn('input_quit_gamepad_combo = "4"', rc)  # Start + Select in 1.22.2
            (desktop / "saves/game.srm").write_bytes(b"desktop")
            self.assertFalse((wolf / "saves/game.srm").exists())
            self.assertEqual(sorted(p.name for p in library.iterdir()), ["gb", "gba"])

    def test_exclusive_cores_and_safe_relaunch(self):
        with tempfile.TemporaryDirectory() as d:
            rb = load("runtime")
            home, library = Path(d) / "pc", Path(d) / "library"
            args = (home, library, "https://romm.example", "/app", ["gb", "gbc", "gba"], False)
            rb.prepare(*args)
            cfg = home / "ES-DE/settings/es_settings.xml"
            cfg.write_text(cfg.read_text() + '<string name="RomMToken" value="test-device"/>')
            before = cfg.read_bytes()
            rb.prepare(*args)
            self.assertEqual(cfg.read_bytes(), before)
            custom = fragment(home / "ES-DE/custom_systems/es_systems.xml")
            self.assertIsNotNone(custom.find("loadExclusive"))
            games = custom.findall("systemList/system")
            self.assertEqual([g.findtext("name") for g in games], ["gb", "gbc", "gba"])
            for game in games:
                self.assertEqual(len(game.findall("command")), 1)
                key = game.findtext("name")
                self.assertEqual(game.findtext("command"), f"/app/bin/retrobox-native {key} %RETROBOXID% %ROM%")
            with self.assertRaises(ValueError):
                rb.prepare(*args[:4], ["not-a-system"], False)

    def test_single_sync_owner(self):
        rb = load("runtime")
        systems = list(rb.CATALOG)
        self.assertEqual(set(rb.snapshot_systems(systems)), {
            "ps2", "gc", "wii", "psp", "dreamcast", "megadrive", "gamegear", "mastersystem",
            "gb", "gbc", "gba", "nes", "snes", "psx", "n64", "xbox",
        })
        self.assertEqual(rb.snapshot_systems(["naomi", "psp", "fbneo"]), ["psp"])

    def test_only_psp_requests_glx(self):
        from unittest.mock import patch
        rb, native = load("runtime"), load("native")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for tv in (False, True):
                home = root / ("tv" if tv else "desktop")
                rb.prepare(home, root / "roms", "", "/app", ["psp", "megadrive"], tv)
                base = (home / ".config/retroarch/retroarch.cfg").read_text()
                self.assertIn('video_driver = "glcore"', base.splitlines())
                self.assertNotIn("video_context_driver", base)
                for system, ext in (("psp", "iso"), ("megadrive", "md")):
                    rom = root / "roms" / system / f"game.{ext}"
                    rom.touch()
                    with self.subTest(tv=tv, system=system), patch.object(native.subprocess, "run") as launch:
                        launch.return_value.returncode = 0
                        native.run(home, Path("/app"), system, "1", rom)
                        args = launch.call_args.args[0]
                        overrides = Path(args[args.index("--appendconfig") + 1]).read_text()
                        if system == "psp":
                            self.assertIn('video_context_driver = "x"', overrides.splitlines())
                        else:
                            self.assertNotIn("video_context_driver", overrides)

    def test_single_cartridge_zip_listing(self):
        rb = load("runtime")
        zipped = {
            "gb": {"gb"}, "gbc": {"gbc"}, "gba": {"gba"}, "nes": {"nes"},
            "snes": {"sfc", "smc"}, "megadrive": {"md", "gen", "bin"},
            "mastersystem": {"sms"}, "gamegear": {"gg"},
        }
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            for tv in (False, True):
                rb.prepare(home, home / "ROMs", "", "/app", list(rb.CATALOG), tv)
                systems = fragment(home / "ES-DE/custom_systems/es_systems.xml")
                for system in systems.findall("systemList/system"):
                    name = system.findtext("name")
                    with self.subTest(name=name, tv=tv):
                        extensions = set(system.findtext("extension").split())
                        archive = name in zipped or "arcade" in rb.CATALOG[name]
                        self.assertEqual(".zip" in extensions, archive)
                        self.assertEqual(".ZIP" in extensions, archive)
                        if name in zipped:
                            for ext in zipped[name]:
                                self.assertIn("." + ext, extensions)
                                self.assertIn("." + ext.upper(), extensions)
                            self.assertTrue(system.findtext("command").endswith(" %ROM%"))

    def test_runner_profile_environment_and_session_lock(self):
        import fcntl
        rb = load("runtime")
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "session"
            home.mkdir()
            env = rb.environment(home, {"HOME": "/elsewhere", "XDG_RUNTIME_DIR": "/run/session"}, True)
            self.assertEqual(env["HOME"], str(home))
            self.assertEqual(env["XDG_CONFIG_HOME"], str(home / ".config"))
            self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/session")
            self.assertEqual(env["RETROBOX_CLIENT"], "Wolf")
            with rb.lock(home) as lock:
                self.assertTrue(os.get_inheritable(lock.fileno()))
                with self.assertRaises(BlockingIOError):
                    rb.lock(home)
            with rb.lock(home) as lock:
                fcntl.flock(lock, fcntl.LOCK_UN)


class Wolf(unittest.TestCase):
    def test_idempotent_tv_only_withdrawal_and_readonly_library(self):
        m = load("wolf")
        with tempfile.TemporaryDirectory() as td:
            config = Path(td) / "config.toml"
            config.write_text((ROOT / "modules/repo/wolf/seed.toml").read_text().rstrip())
            original = tomllib.loads(config.read_text())
            desired = m.application("xfce", "/nix/store/example-script", ["/nix/store/example-app"],
                                    "/var/lib/test-library")
            m.update(config, desired)
            once = config.read_bytes()
            m.update(config, desired)
            self.assertEqual(once, config.read_bytes())
            data = tomllib.loads(config.read_text())
            app = m.tv_apps(data).pop()
            self.assertEqual(data, original)
            runner = app["runner"]
            self.assertEqual(runner["name"], "WolfRetrobox")
            host = json.loads(runner["base_create_json"])["HostConfig"]
            self.assertEqual(host["NetworkMode"], "bridge")
            self.assertIn("no-new-privileges:true", host["SecurityOpt"])
            self.assertFalse(host["Privileged"])
            self.assertTrue(all(m["ReadOnly"] for m in host["Mounts"]))
            self.assertEqual({m["Source"] for m in host["Mounts"]}, {
                "/var/lib/test-library", "/nix/store/example-app", "/nix/store/example-script"})
            m.update(config, None)
            self.assertEqual(tomllib.loads(config.read_text()), original)

    def test_arcade_remap_mount_only(self):
        app = load("wolf").application("image", "/script", ["/app"], "/roms", "/controls")
        host = json.loads(app["runner"]["base_create_json"])["HostConfig"]
        self.assertEqual([m["Target"] for m in host["Mounts"] if not m["ReadOnly"]], ["/controls"])
        self.assertTrue(all(m["BindOptions"]["NonRecursive"] for m in host["Mounts"]))

    def test_unmanaged_retrobox_is_never_touched(self):
        m = load("wolf")
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.toml"
            text = (ROOT / "modules/repo/wolf/seed.toml").read_text().replace('title = "Steam"', 'title = "Retrobox"')
            cfg.write_text(text)
            with self.assertRaises(ValueError):
                m.update(cfg, None)
            self.assertEqual(cfg.read_text(), text)


class SystemScope(unittest.TestCase):
    def test_cross_play_disc_and_n64(self):
        rb = load("runtime")
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d) / "library"
            for tv in (False, True):
                home = Path(d) / ("tv" if tv else "pc")
                rb.prepare(home, lib, "", "/app", ["psx", "n64"], tv)
                xml = fragment(home / "ES-DE/custom_systems/es_systems.xml")
                systems = {s.findtext("name"): s for s in xml.findall("systemList/system")}
                self.assertEqual(systems["psx"].findtext("extension").split(), [".chd", ".CHD"])
                self.assertEqual(set(systems["n64"].findtext("extension").split()),
                                 {".n64", ".N64", ".v64", ".V64", ".z64", ".Z64"})
                for key in ("n64", "psx"):
                    self.assertEqual(systems[key].findtext("command"),
                                     f"/app/bin/retrobox-native {key} %RETROBOXID% %ROM%")
                    self.assertEqual(systems[key].findtext("path"), "%ROMPATH%/" + key)
                cfg = home / ".config/retroarch"
                options = cfg / "retrobox-core-options.cfg"
                rc = (cfg / "retroarch.cfg").read_text()
                self.assertIn(f'core_options_path = "{options}"', rc)
                self.assertIn('global_core_options = "true"', rc)
                self.assertIn('game_specific_options = "false"', rc)
                # The auxiliary Qt desktop UI crashed before the first N64 frame.
                self.assertIn('desktop_menu_enable = "false"', rc)
                for setting in ('pcsx_rearmed_memcard1 = "libretro"', 'pcsx_rearmed_memcard2 = "none"',
                                'mupen64plus-pak1 = "memory"'):
                    self.assertIn(setting, options.read_text().splitlines())
                self.assertFalse((lib / "saves").exists())

    def test_only_tested_pairs(self):
        catalog = load("runtime").CATALOG
        self.assertEqual({k: v["core"] for k, v in catalog.items() if "native" not in v}, {
            "gb": "gambatte", "gbc": "gambatte", "gba": "mgba", "nes": "fceumm", "snes": "snes9x",
            "psx": "pcsx_rearmed", "n64": "mupen64plus_next",
        })
