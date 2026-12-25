"""Run with the same tomlkit dependency as the Wolf service."""
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WOLF = ROOT / 'modules/repo/wolf'
SCRIPT = ROOT / 'scripts/wolf-retrodeck.py'


def private_mounts(test):
    def isolated(self):
        if 'WOLF_TEST_PARENT_NS' in os.environ:
            self.assertNotEqual(os.environ['WOLF_TEST_PARENT_NS'], os.readlink('/proc/self/ns/mnt'))
            self.isolated = True
            self.addCleanup(self.run_helper, 'unpin')
            return test(self)
        ns = ['unshare', '-Urm', '--propagation', 'private']
        if not shutil.which('unshare') or subprocess.run([*ns, 'true'], capture_output=True).returncode:
            self.skipTest('private user/mount namespaces unavailable')
        name = f'{Path(__file__).stem}.{type(self).__name__}.{test.__name__}'
        result = subprocess.run([*ns, sys.executable, '-B', '-Werror', '-m', 'unittest', name],
                                env=dict(os.environ, WOLF_TEST_PARENT_NS=os.readlink('/proc/self/ns/mnt')),
                                cwd=Path(__file__).parent, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
    return isolated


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
        self.config = base / 'cfg/config.toml'
        self.config.parent.mkdir()
        self.pins = base / 'pins'
        self.pins.mkdir(mode=0o700)
        self.tv = base / 'profile-data/tv/WolfRetroDECK/retrodeck'
        seed = (WOLF / 'seed.toml').read_text()
        self.config.write_text(seed.replace('id = "tv"', "id = 'tv'").replace(
            'paired_clients = []', "paired_clients = [{ name = 'paired' }]") +
            "\n[[profiles]]\nid = 'extra'\nname = 'Den'\napps = []\n")
        self.config.chmod(0o600)

    def run_helper(self, action='add', ok=True, share=False):
        self.assertTrue(SCRIPT.is_file(), 'No helper to update the existing TV profile')
        args = [sys.executable, SCRIPT, action, self.pins if action == 'unpin' else self.config]
        if action == 'add':
            args.extend([WOLF / 'retrodeck.toml', self.library, self.seccomp])
            if share:
                flag = '--share-profile' if share == 'profile' else '--share-saves'
                args.extend([flag, self.pins])
        # Never let a regression invoke mount on the host, even as root.
        env = None if getattr(self, 'isolated', False) else dict(os.environ, PATH='')
        result = subprocess.run(args, capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return tomllib.loads(self.config.read_text())

    def test_preflight_identifies_missing_or_unrecognized_boot_rom_without_writes(self):
        check = runpy.run_path(str(ROOT / 'scripts/wolf-check.py'))['xemu_status']
        bios = self.library / 'bios'
        self.assertIn('missing', check(bios, 'mcpx_1.0.bin'))
        f = bios / 'MCPX_1.0.BIN'
        f.write_bytes(b'not firmware')
        self.assertIn('unrecognized', check(bios, 'mcpx_1.0.bin'))
        self.assertEqual(f.read_bytes(), b'not firmware')
        self.assertEqual(list(bios.iterdir()), [f])

    def test_read_only_preflight_reports_the_missing_install(self):
        result = subprocess.run([sys.executable, ROOT / 'scripts/wolf-check.py', '--retrodeck'],
                                env={'PATH': '', 'HOME': str(self.library.parent)},
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('system Flatpak', result.stderr)

    def test_conflicting_app_and_missing_profile_are_not_overwritten(self):
        seed = self.config.read_text()
        for text in [seed.replace('title = "Steam"', 'title = "RetroDECK"'),
                     seed.replace('name = "WolfSteam"', 'name = "WolfRetroDECKShared"'),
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

    def retrodeck_host(self, share=False):
        config = self.run_helper(share=share)
        tv = next(profile for profile in config['profiles'] if profile['id'] == 'tv')
        runner = next(a['runner'] for a in tv['apps'] if a['title'] == 'RetroDECK')
        return json.loads(runner['base_create_json'])['HostConfig']

    def desktop_profile(self):
        self.library = self.library.rename(self.library.parent / 'retrodeck')
        for name in ('gamelists', 'collections', 'themes', 'custom_systems'):
            (self.library / 'ES-DE' / name).mkdir()
        app = self.library.parent / '.var/app/net.retrodeck.retrodeck'
        (app / 'config/retrodeck').mkdir(parents=True)
        (app / 'data').mkdir()
        (self.library / 'bios/xbox_hdd.qcow2').write_text('desktop')
        return app

    @private_mounts
    def test_shared_profile_lends_optional_ps3_disc_folder_read_only(self):
        self.desktop_profile()
        discs = self.library / 'ps3 games'
        host = self.retrodeck_host(share='profile')
        self.assertNotIn(str(discs), {m['Target'] for m in host['Mounts']})
        self.run_helper('unpin')

        discs.mkdir()
        host = self.retrodeck_host(share='profile')
        mounts = [m for m in host['Mounts'] if m['Target'] == str(discs)]
        self.assertEqual(len(mounts), 1)
        mount = mounts[0]
        self.assertTrue(mount['ReadOnly'])
        self.assertTrue(mount['BindOptions']['NonRecursive'])
        source = Path(mount['Source'])
        self.assertEqual(source.parent, self.pins)
        self.assertTrue(source.samefile(discs))
        self.run_helper('unpin')
        self.assertFalse(source.samefile(discs))

    @private_mounts
    def test_profile_sharing_pins_only_selected_trees_without_tv_setup(self):
        app = self.desktop_profile()
        (self.library / 'screenshots').mkdir()
        conf = self.run_helper(share='profile')
        tv = next(p for p in conf['profiles'] if p['id'] == 'tv')
        runner = next(a['runner'] for a in tv['apps'] if a['title'] == 'RetroDECK')
        self.assertEqual(runner['name'], 'WolfRetroDECKShared')
        self.assertIn(f'WOLF_RD_LIBRARY={self.library}', runner['env'])
        host = json.loads(runner['base_create_json'])['HostConfig']
        mounts = {m['Target']: m for m in host['Mounts']}
        writable = {str(self.library / name) for name in (
            'saves', 'states', 'storage', 'bios/xbox_hdd.qcow2', 'ES-DE/gamelists', 'ES-DE/collections')}
        self.assertEqual({k for k, v in mounts.items() if not v['ReadOnly']}, writable)
        for target in writable | {str(self.library / d) for d in (
                'roms', 'bios', 'ES-DE/downloaded_media', 'ES-DE/themes', 'ES-DE/custom_systems')}:
            src = Path(mounts[target]['Source'])
            self.assertEqual(src.parent, self.pins)
            self.assertTrue(src.samefile(target))
        for name in ('config', 'data'):
            source = mounts['/mnt/desktop/' + name]
            self.assertTrue(source['ReadOnly'])
            self.assertTrue((app / name).samefile(source['Source']))
        self.assertNotIn(str(self.library), mounts)
        self.assertFalse(self.tv.exists())
        self.run_helper('unpin')
        self.assertFalse(any(p.is_mount() for p in self.pins.iterdir()))
        self.assertFalse((self.pins / 'states').samefile(self.library / 'states'))

    def test_preflight_rejects_redirected_live_data_without_writing(self):
        preflight = runpy.run_path(str(ROOT / 'scripts/wolf-check.py'))
        self.assertIn('profile_paths', preflight)
        check = preflight['profile_paths']
        app = self.desktop_profile()
        (app / 'config/retrodeck/.lock').touch()
        (app / 'config/ES-DE/settings').mkdir(parents=True)
        (app / 'config/ES-DE/settings/es_settings.xml').touch()
        paths = {k + '_path': str(self.library / k) for k in ('saves', 'states', 'storage', 'bios', 'roms')}
        paths['rd_home_path'] = str(self.library)
        (app / 'config/retrodeck/retrodeck.json').write_text(json.dumps({'paths': paths}))
        before = set(app.rglob('*'))
        check(app, self.library)
        self.assertEqual(before, set(app.rglob('*')))
        (self.library / 'states').rmdir()
        (self.library / 'states').symlink_to(self.library / 'storage')
        with self.assertRaisesRegex(SystemExit, 'states'):
            check(app, self.library)

    def initialized_tv(self):
        for data in (self.tv, self.library):
            for name in ('saves', 'ES-DE/themes', 'bios'):
                (data / name).mkdir(parents=True, exist_ok=True)
            for filename in ('xbox_hdd.qcow2', 'mcpx_1.0.bin', 'Complex.bin'):
                (data / 'bios' / filename).write_text(data.name)
        (self.tv / 'saves/private').write_text('original')
        self.ready = self.tv.parent / '.var/app/net.retrodeck.retrodeck/config/retrodeck/.lock'
        self.ready.parent.mkdir(parents=True)
        self.ready.touch()

    def test_interrupted_setup_keeps_desktop_saves_out(self):
        self.initialized_tv()
        self.ready.unlink()
        self.assertTrue(all(m['ReadOnly'] for m in self.retrodeck_host(share=True)['Mounts']))

    def test_sharing_requires_a_private_real_pin_directory(self):
        result = subprocess.run([sys.executable, SCRIPT, 'add', self.config, WOLF / 'retrodeck.toml',
                                 self.library, self.seccomp, '--share-saves'], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.pins.chmod(0o755)
        self.run_helper(share=True, ok=False)
        self.run_helper('unpin', ok=False)
        self.pins.chmod(0o700)
        real = self.pins.rename(self.pins.with_name('real'))
        self.pins.symlink_to(real)
        self.run_helper('unpin', ok=False)
        self.pins = real
        for leaf in ('saves', 'xbox_hdd.qcow2'):
            (real / leaf).symlink_to(self.tv / leaf)
            self.run_helper('unpin', ok=False)
            (real / leaf).unlink()

    def test_single_nested_firmware_is_read_only_and_ambiguity_is_not_guessed(self):
        self.initialized_tv()
        bios = self.library / 'bios'
        (bios / 'xbox').mkdir()
        nested = bios / 'xbox/MCPX_1.0.BIN'
        (bios / 'mcpx_1.0.bin').rename(nested)
        dest = '/home/retro/retrodeck/bios/mcpx_1.0.bin'
        def boot_roms():
            return [m for m in self.retrodeck_host()['Mounts'] if m['Target'] == dest]
        boot, = boot_roms()
        self.assertTrue(boot['ReadOnly'])
        self.assertEqual(boot['Source'], str(nested))
        (bios / 'MCPX_1.0.bin').write_text('another')
        self.assertEqual(boot_roms(), [])

    @private_mounts
    def test_overlay_shares_only_saves_and_xbox_disk_for_writing(self):
        self.initialized_tv()
        original = self.config.read_text()
        self.assertTrue(all(m['ReadOnly'] for m in self.retrodeck_host()['Mounts']))
        host = self.retrodeck_host(share=True)
        overlays = {m['Target']: m for m in host['Mounts'] if m['Target'].startswith('/home/retro/')}
        expected = {'saves', 'bios/xbox_hdd.qcow2', 'bios/mcpx_1.0.bin', 'bios/Complex.bin', 'ES-DE/themes'}
        self.assertEqual(set(overlays), {'/home/retro/retrodeck/' + p for p in expected})
        for relative in expected:
            mount = overlays['/home/retro/retrodeck/' + relative]
            source = self.library / relative if mount['ReadOnly'] else self.pins / Path(relative).name
            self.assertEqual(mount['Source'], str(source))
            self.assertTrue(mount['BindOptions']['NonRecursive'])
        self.assertEqual({m['Source'] for m in host['Mounts'] if not m['ReadOnly']},
                         {str(self.pins / 'saves'), str(self.pins / 'xbox_hdd.qcow2')})
        # Docker resolves the generated paths only when the TV starts a session.
        (self.library / 'saves/progress').write_text('level 3')
        for relative in ('saves', 'bios/xbox_hdd.qcow2'):
            source = self.library / relative
            original_path = source.rename(source.with_suffix('.old'))
            source.symlink_to(self.tv / relative)
            self.assertTrue((self.pins / source.name).samefile(original_path))
        self.assertEqual((self.pins / 'saves/progress').read_text(), 'level 3')
        self.assertEqual((self.pins / 'xbox_hdd.qcow2').read_text(), self.library.name)
        self.run_helper('unpin')
        self.run_helper('unpin')
        self.assertFalse((self.pins / 'saves/progress').exists())
        self.assertFalse((self.pins / 'xbox_hdd.qcow2').samefile(self.library / 'bios/xbox_hdd.old'))
        self.assertEqual((self.library / 'saves.old/progress').read_text(), 'level 3')
        self.assertEqual((self.library / 'bios/xbox_hdd.old').read_text(), self.library.name)
        self.assertTrue(all(m['ReadOnly'] for m in self.retrodeck_host()['Mounts']))
        self.assertEqual(self.run_helper('remove'), tomllib.loads(original))
        self.assertEqual((self.tv / 'saves/private').read_text(), 'original')
        self.assertEqual((self.tv / 'bios/xbox_hdd.qcow2').read_text(), self.tv.name)

    def test_clean_setup_never_mounts_writable_desktop_data(self):
        (self.library / 'bios/xbox_hdd.qcow2').write_text('desktop')
        self.assertTrue(all(m['ReadOnly'] for m in self.retrodeck_host(share=True)['Mounts']))
        self.assertFalse(self.tv.exists())

    @private_mounts
    def test_shared_saves_never_use_a_private_xbox_disk(self):
        self.initialized_tv()
        (self.library / 'bios/xbox_hdd.qcow2').unlink()
        before = self.config.read_bytes()
        self.run_helper(share=True, ok=False)
        self.assertEqual(self.config.read_bytes(), before)
        self.run_helper('unpin')
        (self.tv / 'bios/xbox_hdd.qcow2').unlink()
        mounts = self.retrodeck_host(share=True)['Mounts']
        self.assertEqual([m['Source'] for m in mounts if not m['ReadOnly']], [str(self.pins / 'saves')])

    @private_mounts
    def test_overlay_refuses_redirected_saves_and_disk(self):
        self.initialized_tv()
        for path in [self.library / 'saves', self.library / 'bios/xbox_hdd.qcow2', self.tv / 'saves']:
            saved = path.with_name('saved')
            path.rename(saved)
            path.symlink_to(saved)
            before = self.config.read_bytes()
            self.run_helper(share=True, ok=False)
            self.assertEqual(self.config.read_bytes(), before)
            self.run_helper('unpin')
            path.unlink()
            saved.rename(path)

    @private_mounts
    def test_missing_optional_content_does_not_remove_the_tv_app(self):
        self.initialized_tv()
        (self.library / 'ES-DE/themes').rmdir()
        (self.library / 'bios/mcpx_1.0.bin').unlink()
        paths = {m['Target'] for m in self.retrodeck_host(share=True)['Mounts']}
        self.assertNotIn('/home/retro/retrodeck/ES-DE/themes', paths)
        self.assertNotIn('/home/retro/retrodeck/bios/mcpx_1.0.bin', paths)
        self.assertIn('/home/retro/retrodeck/saves', paths)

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
