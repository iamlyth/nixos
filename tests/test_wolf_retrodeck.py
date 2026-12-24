"""Run with the same tomlkit dependency as the Wolf service."""
import json
import os
import runpy
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WOLF = ROOT / 'modules/repo/wolf'
SCRIPT = ROOT / 'scripts/wolf-retrodeck.py'


class RetrodeckTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.library = base / 'Retro library'
        for folder in ['roms', 'bios', 'ES-DE/downloaded_media', 'saves', 'states', 'storage']:
            (self.library / folder).mkdir(parents=True)
        self.seccomp = base / 'default.json'
        self.seccomp.write_text(json.dumps({
            'defaultAction': 'SCMP_ACT_ERRNO', 'defaultErrnoRet': 1,
            'syscalls': [{'names': ['mount'], 'action': 'SCMP_ACT_ALLOW',
                          'includes': {'caps': ['CAP_SYS_ADMIN']}}],
        }))
        self.config = base / 'config.toml'
        seed = (WOLF / 'seed.toml').read_text()
        self.config.write_text(seed.replace('id = "tv"', "id = 'tv'").replace(
            'paired_clients = []', "paired_clients = [{ name = 'paired' }]") +
            "\n[[profiles]]\nid = 'extra'\nname = 'Den'\napps = []\n")
        self.config.chmod(0o600)

    def run_helper(self, action='add', ok=True):
        self.assertTrue(SCRIPT.is_file(), 'No helper to update the existing TV profile')
        args = [sys.executable, SCRIPT, action, self.config]
        if action == 'add':
            args.extend([WOLF / 'retrodeck.toml', self.library, self.seccomp])
        result = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return tomllib.loads(self.config.read_text())

    def test_read_only_preflight_reports_the_missing_install(self):
        result = subprocess.run([sys.executable, ROOT / 'scripts/wolf-check.py', '--retrodeck'],
                                env={'PATH': '', 'HOME': str(self.library.parent)},
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('system Flatpak', result.stderr)

    def test_conflicting_app_and_missing_profile_are_not_overwritten(self):
        seed = self.config.read_text()
        for text in [seed.replace('title = "Steam"', 'title = "RetroDECK"'),
                     seed.replace("id = 'tv'", "id = 'other'")]:
            self.config.write_text(text)
            for action in ('add', 'remove'):
                self.run_helper(action, ok=False)
                self.assertEqual(text, self.config.read_text())

    def test_no_symlink_sources_and_no_private_data_if_media_is_missing(self):
        media = self.library / 'ES-DE/downloaded_media'
        media.rmdir()
        media.symlink_to(self.library.parent, target_is_directory=True)
        before = self.config.read_bytes()
        self.run_helper(ok=False)
        self.assertEqual(before, self.config.read_bytes())
        media.unlink()
        app = self.run_helper()['profiles'][1]['apps'][-1]
        self.assertNotIn('/mnt/media', app['runner']['base_create_json'])

    def test_launcher_seeds_private_bios_once_and_never_replaces_local_files(self):
        home = self.library.parent / 'runner'
        home.mkdir()
        (self.library / 'bios/test').write_text('host')
        launcher = WOLF / 'retrodeck.sh'
        self.assertTrue(launcher.is_file(), 'Missing isolated launcher')
        cmd = ['bash', '-ec', 'source "$1"; prepare_content "$2" "$3" "$4"',
               'test', launcher, self.library / 'roms', self.library / 'bios',
               self.library / 'ES-DE/downloaded_media']
        def prepare():
            return subprocess.run(cmd, env={'HOME': str(home)}, capture_output=True, text=True)
        self.assertEqual(prepare().returncode, 0)
        data = home / 'retrodeck'
        self.assertEqual((data / 'roms').resolve(), self.library / 'roms')
        self.assertEqual((data / 'ES-DE/downloaded_media').resolve(), self.library / 'ES-DE/downloaded_media')
        self.assertEqual((data / 'bios/test').read_text(), 'host')
        (data / 'bios/test').write_text('private')
        self.assertEqual(prepare().returncode, 0)
        self.assertEqual((data / 'bios/test').read_text(), 'private')
        self.assertEqual((self.library / 'bios/test').read_text(), 'host')
        (data / 'roms').unlink()
        (data / 'roms').mkdir()
        self.assertNotEqual(prepare().returncode, 0)
        self.assertFalse((data / 'roms').is_symlink())

    def test_private_media_survives_a_later_desktop_media_folder(self):
        home = self.library.parent / 'runner'
        media = self.library / 'ES-DE/downloaded_media'
        media.rmdir()
        cmd = ['bash', '-ec', 'source "$1"; prepare_content "$2" "$3" "$4"',
               'test', WOLF / 'retrodeck.sh', self.library / 'roms', self.library / 'bios', media]
        subprocess.run(cmd, env={'HOME': str(home)}, check=True)
        own = home / 'retrodeck/ES-DE/downloaded_media'
        own.mkdir()
        (own / 'cover').write_text('private')
        media.mkdir()
        subprocess.run(cmd, env={'HOME': str(home)}, check=True)
        self.assertFalse(own.is_symlink())
        self.assertEqual((own / 'cover').read_text(), 'private')

    def test_launcher_requires_privilege_drop_before_opening_the_profile(self):
        if os.geteuid() and 'NoNewPrivs:\t1' in Path('/proc/self/status').read_text():
            self.skipTest('test process already has no-new-privileges')
        home = self.library.parent / 'runner'
        home.mkdir()
        result = subprocess.run(['bash', '-ec', 'source "$1"; launcher',
                                 'test', WOLF / 'retrodeck.sh'], env={'HOME': str(home)},
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('unsafe session privileges', result.stderr)
        self.assertFalse((home / '.wolf-retrodeck.lock').exists())

    def test_sysfs_masks_include_only_present_thermal_paths(self):
        masks = runpy.run_path(str(SCRIPT))['sysfs_masks']
        cpus = self.library.parent / 'cpu'
        (cpus / 'cpu0/thermal_throttle').mkdir(parents=True)
        (cpus / 'cpu11/thermal_throttle').mkdir(parents=True)
        (cpus / 'cpu8').mkdir()
        (cpus / 'cpufreq/thermal_throttle').mkdir(parents=True)
        self.assertEqual(set(masks(cpus)), {
            '/sys/devices/virtual/powercap', '/sys/firmware',
            str(cpus / 'cpu0/thermal_throttle'), str(cpus / 'cpu11/thermal_throttle'),
        })

    def retrodeck_host(self):
        config = self.run_helper()
        tv = next(profile for profile in config['profiles'] if profile['id'] == 'tv')
        runner = next(a['runner'] for a in tv['apps'] if a['title'] == 'RetroDECK')
        return json.loads(runner['base_create_json'])['HostConfig']

    def test_private_proc_without_locked_submounts_keeps_sysfs_masks(self):
        host = self.retrodeck_host()
        # Docker reinstates the defaults for missing/null lists, not for [].
        self.assertEqual(host.get('ReadonlyPaths'), [])
        self.assertIn('/sys/firmware', host['MaskedPaths'])
        self.assertIn('/sys/devices/virtual/powercap', host['MaskedPaths'])
        self.assertTrue(all(path.startswith('/sys/') for path in host['MaskedPaths']))
        self.assertEqual(host.get('PidMode', ''), '')
        self.assertFalse(any(m['Source'] == '/proc' or m['Target'].startswith('/proc')
                             for m in host['Mounts']))
        self.assertNotIn('SYS_ADMIN', host['CapAdd'])

    def test_existing_pivot_rule_is_not_widened_or_duplicated(self):
        policy = json.loads(self.seccomp.read_text())
        policy['syscalls'].append({'names': ['pivot_root'], 'action': 'SCMP_ACT_ERRNO'})
        self.seccomp.write_text(json.dumps(policy))
        options = self.retrodeck_host()['SecurityOpt']
        applied = json.loads(options[-1].removeprefix('seccomp='))
        pivot = [rule for rule in applied['syscalls'] if 'pivot_root' in rule['names']]
        self.assertEqual(pivot, [policy['syscalls'][-1]])

    def test_reject_permissive_profile_without_changing_steam(self):
        before = self.config.read_bytes()
        self.seccomp.write_text('{"defaultAction":"SCMP_ACT_ALLOW","syscalls":[]}')
        self.run_helper(ok=False)
        self.assertEqual(self.config.read_bytes(), before)

    def test_abrupt_stop_then_disabled_start_without_a_library(self):
        before = tomllib.loads(self.config.read_text())
        self.run_helper()
        self.library.rename(self.library.with_name('offline'))
        self.assertEqual(self.run_helper('remove'), before)

    def test_tv_last_without_final_newline_after_wolf_save(self):
        # toml++ sorts the profiles after gstreamer and omits the final LF.
        self.config.write_text("""[[paired_clients]]
name = 'paired'

[[profiles]]
id = 'tv'
name = 'TV'

    [[profiles.apps]]
    title = 'Steam'

        [profiles.apps.runner]
        mounts = ['/games:/games:ro']
        name = 'WolfSteam'
        type = 'docker'""")
        before = tomllib.loads(self.config.read_text())
        after = self.run_helper()
        self.assertEqual(after['profiles'][0]['apps'].pop()['title'], 'RetroDECK')
        self.assertEqual(after, before)
        self.config.write_text(self.config.read_text().rstrip('\n'))
        self.assertEqual(self.run_helper('remove'), before)

    def test_existing_tv_gets_one_isolated_app_and_clean_rollback(self):
        before = tomllib.loads(self.config.read_text())
        config = self.run_helper()
        app = config['profiles'][1]['apps'].pop()
        self.assertEqual(config, before)
        self.assertEqual(app['title'], 'RetroDECK')
        self.assertTrue(app['start_virtual_compositor'] and app['start_audio_server'])
        runner = app['runner']
        self.assertRegex(runner['image'], r'^ghcr.io/games-on-whales/xfce@sha256:[a-f0-9]{64}$')
        self.assertEqual(runner['devices'] + runner['ports'] + runner['mounts'], [])
        host = json.loads(runner['base_create_json'])['HostConfig']
        self.assertFalse(host['Privileged'])
        nnp, policy = host['SecurityOpt']
        self.assertEqual(nnp, 'no-new-privileges:true')
        self.assertTrue(policy.startswith('seccomp={'))
        applied = json.loads(policy.removeprefix('seccomp='))
        base = json.loads(self.seccomp.read_text())
        extra = applied['syscalls'][len(base['syscalls']):]
        del applied['syscalls'][len(base['syscalls']):]
        self.assertEqual(applied, base)
        self.assertTrue(all(rule['action'] == 'SCMP_ACT_ALLOW' for rule in extra))
        allowed = {name: rule.get('args') for rule in extra for name in rule['names']}
        ns = os.CLONE_NEWUSER | os.CLONE_NEWNS
        self.assertEqual(allowed, {
            'mount': None, 'mount_setattr': None, 'pivot_root': None, 'umount2': None,
            'clone': [{'index': 0, 'op': 'SCMP_CMP_MASKED_EQ', 'value': ns, 'valueTwo': ns}],
            'unshare': [{'index': 0, 'op': 'SCMP_CMP_EQ', 'value': os.CLONE_NEWUSER}],
        })
        self.assertEqual(host['NetworkMode'], 'none')
        self.assertIn('NET_ADMIN', host['CapAdd'])  # fake-udev hotplug in this netns
        self.assertEqual(host['IpcMode'], 'private')
        self.assertTrue(all(m['ReadOnly'] and m['Type'] == 'bind' for m in host['Mounts']))
        self.assertEqual({m['Source'] for m in host['Mounts']}, {
            '/var/lib/flatpak/app/net.retrodeck.retrodeck', '/var/lib/flatpak/runtime',
            '/var/lib/wolf/retrodeck.sh', *(str(self.library / x) for x in
                                          ('roms', 'bios', 'ES-DE/downloaded_media'))})
        saved = self.config.read_bytes()
        self.run_helper()
        self.assertEqual(self.config.read_bytes(), saved)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.run_helper('remove'), before)
        self.assertEqual(self.run_helper('remove'), before)
