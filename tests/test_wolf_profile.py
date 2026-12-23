"""Exercise the unprivileged GoW refresh on disposable profile trees."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'modules/repo/wolf/retrodeck-profile.py'
APP = Path('.var/app/net.retrodeck.retrodeck')


class ProfileTest(unittest.TestCase):
    def put(self, name, body):
        path = self.desktop / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        return path

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.home = base / 'tv'
        self.home.mkdir()
        self.tv = self.home / APP
        self.library = base / 'desktop/retrodeck'
        self.desktop = self.library.parent / APP
        (self.desktop / 'data').mkdir(parents=True)
        for name in ('gamelists', 'collections', 'custom_systems', 'scripts', 'screensavers'):
            (self.library / 'ES-DE' / name).mkdir(parents=True)
        self.put('config/retrodeck/.lock', 'initialized')
        self.paths = {k + '_path': str(self.library / v) for k, v in (
            ('rd_home', ''), ('roms', 'roms'), ('saves', 'saves'), ('states', 'states'),
            ('bios', 'bios'), ('storage', 'storage'))}
        self.put('config/retrodeck/retrodeck.json', json.dumps({'paths': self.paths}))
        self.settings = self.put('config/ES-DE/settings/es_settings.xml', '<string name="Theme" value="one"/>')

    def refresh(self, ok=True):
        self.assertTrue(SCRIPT.is_file(), 'missing per-launch profile refresh')
        result = subprocess.run([sys.executable, '-I', '-B', SCRIPT, self.desktop, self.library],
                                env=dict(os.environ, HOME=str(self.home)), capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stderr

    def test_refresh_uses_the_real_gamelist_and_rebases_only_private_links(self):
        gl = self.library / 'ES-DE/gamelists/psx/gamelist.xml'
        gl.parent.mkdir()
        gl.write_text('<alternativeEmulator><label>preferred</label></alternativeEmulator>')
        (self.desktop / 'config/ES-DE/gamelists').symlink_to(gl.parents[1])
        (self.desktop / 'data/xemu').symlink_to(self.desktop / 'config/xemu')
        self.put('config/xemu/xemu.toml', f"[sys.files]\npath = '{self.desktop}/config/xemu'\n")
        self.put('config/retrodeck/logs/transient', 'skip')
        self.put('cache/obsolete', 'skip')
        self.refresh()
        self.assertTrue((self.tv / 'config/ES-DE/gamelists/psx/gamelist.xml').samefile(gl))
        self.assertTrue((self.tv / 'config/ES-DE/collections').samefile(self.library / 'ES-DE/collections'))
        self.assertTrue((self.home / 'retrodeck').samefile(self.library))
        self.assertTrue((self.tv / 'data/xemu').samefile(self.tv / 'config/xemu'))
        self.assertIn(str(self.tv), (self.tv / 'config/xemu/xemu.toml').read_text())
        self.assertFalse((self.tv / 'config/retrodeck/logs/transient').exists())
        self.assertFalse((self.tv / 'cache/obsolete').exists())
        self.assertEqual(json.loads((self.tv / 'config/retrodeck/retrodeck.json').read_text())['paths'], self.paths)
        self.settings.write_text('<string name="Theme" value="two"/>')
        (self.tv / 'config/ES-DE/gamelists/psx/gamelist.xml').write_text('updated')
        self.refresh()
        self.assertEqual(gl.read_text(), 'updated')
        self.assertEqual((self.tv / self.settings.relative_to(self.desktop)).read_text(), self.settings.read_text())
        self.assertNotIn(str(self.tv), (self.desktop / 'config/xemu/xemu.toml').read_text())

    def test_controller_overrides_survive_new_desktop_graphics_and_hotkeys(self):
        templates = {
            'config/PCSX2/inis/PCSX2.ini': '[EmuCore/GS]\nupscale_multiplier = 2\n[Pad1]\nCross = base\n[Hotkeys]\nShutdownVM = base\n',
            'config/duckstation/settings.ini': '[GPU]\nScale = 2\n[Pad1]\nCross = base\n',
            'config/xemu/xemu.toml': "[input.bindings]\nport1 = 'base'\n[display.quality]\nsurface_scale = 2\n",
            'config/retroarch/retroarch.cfg': 'input_player1_a = "base"\nvideo_scale = "2"\n',
            'config/dolphin-emu/Dolphin.ini': '[Core]\nSIDevice0 = base\nCPUCore = 2\n',
        }
        pads = ('config/dolphin-emu/GCPadNew.ini', 'config/dolphin-emu/Hotkeys.ini',
                'config/ES-DE/settings/es_input.xml', 'config/rpcs3/input_configs/global/Default.yml',
                'config/ppsspp/PSP/SYSTEM/controls.ini', 'config/retroarch/config/remaps/Core/game.rmp')
        for name in pads:
            self.put(name, 'base')
        for name, text in templates.items():
            self.put(name, text)
        self.refresh()
        for name in list(templates) + list(pads):
            tv = self.tv / name
            self.assertEqual(tv.read_bytes(), (self.desktop / name).read_bytes())
            tv.write_text(tv.read_text().replace('base', 'wolf').replace('2', '4'))
            original = self.desktop / name
            original.write_text(original.read_text().replace('2', '3'))
        custom = self.tv / 'config/dolphin-emu/Profiles/GCPad/TV.ini'
        custom.parent.mkdir(parents=True)
        custom.write_text('my TV pad')
        self.refresh()
        self.refresh()
        self.assertEqual(custom.read_text(), 'my TV pad')
        for name, text in templates.items():
            self.assertEqual((self.tv / name).read_text(), text.replace('base', 'wolf').replace('2', '3'))
            self.assertNotIn('wolf', (self.desktop / name).read_text())
        for name in pads:
            self.assertEqual((self.tv / name).read_text(), 'wolf')
            self.assertEqual((self.desktop / name).read_text(), 'base')

    def test_missing_marker_redirect_or_broken_desktop_never_replaces_tv(self):
        self.refresh()
        tv = self.tv / 'config/ES-DE/settings/es_settings.xml'
        before = tv.read_bytes()
        self.settings.write_text('new')
        (self.desktop / 'config/retrodeck/.lock').unlink()
        self.assertIn('finish desktop setup', self.refresh(ok=False))
        self.assertEqual(tv.read_bytes(), before)
        self.put('config/retrodeck/.lock', 'initialized')
        outside = self.home / 'outside'
        outside.mkdir()
        (self.desktop / 'config/Profiles').symlink_to(outside)
        custom = self.tv / 'config/Profiles/GCPad/profile.ini'
        custom.parent.mkdir(parents=True)
        custom.write_text('pad')
        self.assertIn('redirected input', self.refresh(ok=False))
        self.assertFalse(list(outside.iterdir()))
        self.assertEqual(custom.read_text(), 'pad')
        self.assertEqual(tv.read_bytes(), before)

    def test_unchanged_pad_tracks_desktop_and_local_change_survives_interrupted_refresh(self):
        name = 'config/dolphin-emu/GCPadNew.ini'
        pad = self.put(name, 'original')
        self.refresh()
        pad.write_text('new desktop pad')
        self.refresh()
        self.assertEqual((self.tv / name).read_text(), 'new desktop pad')
        (self.tv / name).write_text('TV pad')
        self.tv.rename(self.tv.with_name(self.tv.name + '.previous'))
        self.refresh()
        self.assertEqual((self.tv / name).read_text(), 'TV pad')

    def test_desktop_and_tv_cannot_both_take_the_save_lock(self):
        launcher = ROOT / 'modules/repo/wolf/retrodeck-desktop.sh'
        self.assertTrue(launcher.exists(), 'desktop launcher missing')
        (self.library / 'saves').mkdir()
        env = dict(os.environ, HOME=str(self.library.parent), WOLF_RD_LIBRARY=str(self.library))
        with subprocess.Popen(['bash', '-ec', 'source "$1"; lock_profile; echo locked; read -r _',
                               'test', ROOT / 'modules/repo/wolf/retrodeck.sh'], env=env, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                self.assertEqual(proc.stdout.readline().strip(), 'locked')
                result = subprocess.run(['bash', launcher], env=env, capture_output=True, text=True)
                self.assertIn('already running', result.stderr)
                self.assertNotEqual(result.returncode, 0)
            finally:
                proc.communicate('\n')

    def test_new_hotkey_and_final_section_do_not_swallow_later_settings(self):
        ini = 'config/PCSX2/inis/PCSX2.ini'
        cfg = 'config/retroarch/retroarch.cfg'
        self.put(ini, '[Hotkeys]\nShutdownVM = original\n[UI]\nScale = 3\n')
        self.put(cfg, 'video_scale = "3"\n')
        self.refresh()
        (self.tv / ini).write_text('[Hotkeys]\nShutdownVM = new')
        (self.tv / cfg).write_text('input_exit_emulator_btn = "6"\n')
        self.refresh()
        self.assertEqual((self.tv / ini).read_text(), '[Hotkeys]\nShutdownVM = new\n[UI]\nScale = 3\n')
        self.assertIn('input_exit_emulator_btn = "6"', (self.tv / cfg).read_text())

    def test_unique_nested_xemu_firmware_does_not_rewrite_the_desktop(self):
        name = 'config/xemu/xemu.toml'
        rom = self.library / 'bios/group/MCPX_1.0.BIN'
        rom.parent.mkdir(parents=True)
        rom.write_text('placeholder')
        original = self.put(name, f"[sys.files]\nbootrom_path = '{self.library}/bios/mcpx_1.0.bin'\n")
        self.refresh()
        self.assertIn(str(rom), (self.tv / name).read_text())
        self.assertNotIn(str(rom), original.read_text())
        (rom.parent.parent / 'MCPX_1.0.bin').touch()
        self.refresh()
        self.assertEqual((self.tv / name).read_text(), original.read_text())

    def test_private_ancestor_cannot_create_folders_in_shared_saves(self):
        saves = self.library / 'saves'
        saves.mkdir()
        (self.home / '.var').symlink_to(saves)
        self.refresh(ok=False)
        self.assertFalse(list(saves.iterdir()))

    def test_commented_toml_header_stops_input_section(self):
        name = 'config/xemu/xemu.toml'
        original = "[input.bindings]\nport1 = 'base'\n[display.quality] # graphics\nsurface_scale = 2\n"
        desktop = self.put(name, original)
        self.refresh()
        (self.tv / name).write_text(original.replace('base', 'wolf'))
        desktop.write_text(original.replace('2', '4'))
        self.refresh()
        self.assertEqual((self.tv / name).read_text(), desktop.read_text().replace('base', 'wolf'))

    def test_local_deletions_and_remaps_survive_desktop_changes(self):
        cfg = 'config/retroarch/retroarch.cfg'
        remap = 'config/retroarch/config/remaps/Core/Pad.rmp'
        self.put(remap, 'default')
        desktop = self.put(cfg, 'input_exit_emulator_btn = "1"\ninput_player1_a = "0"\nvideo_scale = "2"\n')
        self.refresh()
        (self.tv / remap).unlink()
        (self.tv / cfg).write_text('input_player1_a = "6"\nvideo_scale = "2"\n')
        self.refresh()
        self.assertFalse((self.tv / remap).exists())
        self.assertNotIn('exit_emulator', (self.tv / cfg).read_text())
        desktop.write_text('input_player1_a = "6"\n')
        self.refresh()
        desktop.write_text('input_exit_emulator_btn = "1"\ninput_player1_a = "9"\nvideo_scale = "4"\n')
        self.refresh()
        self.assertEqual((self.tv / cfg).read_text(), 'input_player1_a = "6"\nvideo_scale = "4"\n')
        self.assertFalse((self.tv / remap).exists())
        self.assertTrue((self.desktop / remap).is_file())

    def test_first_desktop_setup_can_launch_without_a_library(self):
        # Trace the exact launch arguments without touching any host Flatpak.
        script = ROOT / 'modules/repo/wolf/retrodeck-desktop.sh'
        trace = 'flatpak() { printf "%s\\n" "$@"; }; source "$1" "${@:2}"'
        result = subprocess.run(['bash', '-c', trace, 'check', script, '--configurator'],
                                env=dict(os.environ, HOME=str(self.home)), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['run', '--system', '--command=configurator', APP.name])
        self.assertFalse((self.home / 'retrodeck').exists())
