"""Run with python3 tests/test_wolf_share.py. Only temporary libraries are used."""
import runpy
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / 'modules/repo/wolf/seed.toml'
SCRIPT = ROOT / 'scripts/wolf-share-library.py'
COMMON = '/home/retro/.local/share/Steam/steamapps/common'


class LibraryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.source = self.state / 'desktop'
        self.tv = self.state / 'profile-data/tv/WolfSteam/.local/share/Steam/steamapps'
        self.tv.mkdir(parents=True)
        self.config = self.state / 'config.toml'
        self.config.write_bytes(SEED.read_bytes())
        self.socket = self.state / 'wolf.sock'
        self.install(self.source, 1, 'Example Game')

    def install(self, library, appid, folder, build=1):
        (library / 'common' / folder).mkdir(parents=True, exist_ok=True)
        record = library / f'appmanifest_{appid}.acf'
        record.write_text(f'"AppState"\n{{\n"appid" "{appid}"\n"installdir" "{folder}"\n'
                          f'"StateFlags" "4"\n"buildid" "{build}"\n}}\n')
        return record

    def mount(self, folder):
        return f'{self.source}/common/{folder}:{COMMON}/{folder}:ro'

    def sync(self, *args):
        result = subprocess.run([sys.executable, '-Werror', SCRIPT, *args, self.source, self.state,
                                 SEED, self.config, self.socket], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        parsed = tomllib.loads(self.config.read_text())
        return next(a['runner']['mounts'] for p in parsed['profiles'] for a in p['apps']
                    if a['runner']['name'] == 'WolfSteam')

    def test_migrate_existing_mounts_without_clobbering_private_tools(self):
        folder = 'SteamLinuxRuntime_soldier'
        self.install(self.source, 2, folder)
        self.config.write_text(self.config.read_text().replace(
            'mounts = []', f"mounts = [ '{self.mount(folder)}' ]"))
        tool = self.install(self.tv, 2, folder, build=99)
        (self.tv / 'common' / folder / '_v2-entry-point').touch()
        other = self.install(self.tv, 3, 'Local Only')
        before = {p: p.read_bytes() for p in (tool, other)}
        for args in [(), ('--watch',), ()]:
            self.assertEqual(self.sync(*args), [self.mount('Example Game')])
            for path, contents in before.items():
                self.assertTrue(path.is_file(), path.name)
                self.assertEqual(path.read_bytes(), contents)

    def test_empty_old_runtime_keeps_a_recoverable_record_outside_steam(self):
        folder = 'SteamLinuxRuntime_4'
        original = self.install(self.source, 2, folder)
        stale = self.install(self.tv, 2, folder)
        self.config.write_text(self.config.read_text().replace(
            'mounts = []', f"mounts = [ '{self.mount(folder)}' ]"))
        self.assertEqual(self.sync(), [self.mount('Example Game')])
        self.assertFalse(stale.exists())
        self.assertEqual([p.read_bytes() for p in self.tv.glob('.wolf-withdrawn-*/*.acf')],
                         [original.read_bytes()])
        self.install(self.tv, 2, folder, build=3)
        self.sync()
        self.assertIn('"buildid" "3"', stale.read_text())

    def test_keep_custom_mount_under_desktop_common(self):
        mount = f'{self.source}/common/Extra:/opt/extra:ro'
        self.config.write_text(self.config.read_text().replace(
            'mounts = []', f"mounts = [ '{mount}' ]"))
        self.assertEqual(self.sync(), [mount, self.mount('Example Game')])

    def test_never_bind_a_link_to_other_desktop_files(self):
        private = self.state / 'private'
        private.mkdir()
        self.install(self.source, 4, 'Link')
        link = self.source / 'common' / 'Link'
        link.rmdir()
        link.symlink_to(private, target_is_directory=True)
        self.assertEqual(self.sync(), [self.mount('Example Game')])

    def test_upgrade_whole_library_bind_only_retires_copied_tools(self):
        legacy = f'{self.source}/common:{COMMON}:ro'
        self.config.write_text(self.config.read_text().replace(
            'mounts = []', f"mounts = [ '{legacy}' ]"))
        self.install(self.source, 2, 'SteamLinuxRuntime')
        copied = self.install(self.tv, 2, 'SteamLinuxRuntime')
        private = self.install(self.tv, 3, 'Proton Hotfix')
        self.assertEqual(self.sync(), [self.mount('Example Game')])
        self.assertFalse(copied.exists())
        self.assertTrue(private.exists())

    def test_different_or_pending_private_tool_manifests_survive(self):
        for build, flags in [(2, 4), (1, 6)]:
            folder = 'Proton Hotfix'
            self.config.write_text(SEED.read_text().replace(
                'mounts = []', f"mounts = [ '{self.mount(folder)}' ]"))
            self.install(self.source, 2, folder)
            record = self.install(self.tv, 2, folder, build)
            record.write_text(record.read_text().replace('"StateFlags" "4"', f'"StateFlags" "{flags}"'))
            contents = record.read_bytes()
            self.sync()
            self.assertTrue(record.exists())
            self.assertEqual(record.read_bytes(), contents)

    def test_failed_backup_leaves_mount_history_for_retry(self):
        folder = 'SteamLinuxRuntime_soldier'
        self.install(self.source, 2, folder)
        stale = self.install(self.tv, 2, folder)
        self.config.write_text(self.config.read_text().replace(
            'mounts = []', f"mounts = [ '{self.mount(folder)}' ]"))
        before = self.config.read_bytes()
        main = runpy.run_path(str(SCRIPT))['main']
        with patch.object(Path, 'rename', side_effect=OSError('interrupted backup')):
            with self.assertRaisesRegex(OSError, 'interrupted backup'):
                main(list(map(str, [SCRIPT, self.source, self.state, SEED, self.config, self.socket])))
        self.assertEqual(self.config.read_bytes(), before)
        self.assertTrue(stale.exists())
        self.assertEqual(self.sync(), [self.mount('Example Game')])
        self.assertFalse(stale.exists())

    def test_private_tools_and_read_only_games(self):
        tools = ['SteamLinuxRuntime_soldier', 'SteamLinuxRuntime', 'SteamLinuxRuntime_sniper',
                 'SteamLinuxRuntime_4', 'Proton 11.0', 'Proton Hotfix', 'Proton - Experimental',
                 'Proton EasyAntiCheat Runtime', 'Proton BattlEye Runtime', 'Steamworks Shared',
                 'Steam Controller Configs', 'SteamVR']
        for appid, folder in enumerate(tools, 2):
            self.install(self.source, appid, folder)
        self.assertEqual(self.sync(), [self.mount('Example Game')])
        self.assertEqual(list(self.tv.glob('*.acf')), [self.tv / 'appmanifest_1.acf'])


if __name__ == '__main__':
    unittest.main()
