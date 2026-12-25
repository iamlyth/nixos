#!/usr/bin/env python3
"""Manage one TV app while the Wolf broker is stopped. Never reseed config.toml."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import tomlkit


def bind(source, target=None, *, writable=False):
    # Unlike -v, Docker API Mounts won't create missing paths in the user's home.
    return {'Type': 'bind', 'Source': str(source), 'Target': target or str(source),
            'ReadOnly': not writable, 'BindOptions': {'NonRecursive': True}}


def retrodeck_seccomp(source):
    # The Engine API needs inline JSON, not the CLI's path to a profile.
    # Bubblewrap uses pivot_root when Flatpak builds its private ld.so.cache.
    profile = json.loads(source.read_text())
    if profile.get('defaultAction') != 'SCMP_ACT_ERRNO' or not profile.get('syscalls'):
        sys.exit('wolf-retrodeck: expected a default-deny Docker seccomp profile')
    # Let unprivileged Bubblewrap build its own namespaces without giving
    # the outer runner SYS_ADMIN (and the rest of Moby's admin syscall set).
    mounts = ['mount', 'mount_setattr', 'umount2']
    if not any('pivot_root' in rule.get('names', []) for rule in profile['syscalls']):
        mounts.append('pivot_root')
    namespaces = os.CLONE_NEWUSER | os.CLONE_NEWNS
    profile['syscalls'].extend([
        {'names': mounts, 'action': 'SCMP_ACT_ALLOW'},
        {'names': ['clone'], 'action': 'SCMP_ACT_ALLOW', 'args': [
            {'index': 0, 'op': 'SCMP_CMP_MASKED_EQ', 'value': namespaces, 'valueTwo': namespaces},
        ]},
        {'names': ['unshare'], 'action': 'SCMP_ACT_ALLOW', 'args': [
            {'index': 0, 'op': 'SCMP_CMP_EQ', 'value': os.CLONE_NEWUSER},
        ]},
    ])
    return 'seccomp=' + json.dumps(profile, separators=(',', ':'))


def sysfs_masks(cpus):
    # Keep Moby 29.10.1's non-proc masks, including per-CPU thermal counters.
    masks = ['/sys/devices/virtual/powercap', '/sys/firmware']
    masks.extend(sorted(str(p) for p in cpus.glob('cpu[0-9]*/thermal_throttle')))
    return masks


WRITABLE = ['saves', 'bios/xbox_hdd.qcow2']
# Reproduce the desktop's library paths, not its home. Absolute references in
# shared collections, emulator storage and symlinks work in both directions.
LIVE = [*WRITABLE, 'states', 'storage', 'ES-DE/gamelists', 'ES-DE/collections']
LENT = ['roms', 'bios', 'ps3 games', 'ES-DE/downloaded_media', 'ES-DE/themes', 'ES-DE/custom_systems',
        'ES-DE/scripts', 'ES-DE/screensavers', 'shaders', 'mods', 'texture_packs', 'cheats',
        'borders', 'videos']
REQUIRED = {'roms', 'bios', 'saves', 'states', 'storage', 'ES-DE/gamelists', 'ES-DE/collections'}
PIN_NAMES = [Path(s).name for s in LIVE + LENT] + ['config', 'data']


def pin_root(path):
    root = Path(path)
    info = root.lstat()
    if (not stat.S_ISDIR(info.st_mode) or root.resolve() != root
            or info.st_uid != os.geteuid() or info.st_mode & 0o077
            or any((root / name).is_symlink() for name in PIN_NAMES)):
        sys.exit(f'wolf-retrodeck: unsafe pin directory: {root}')
    return root


def mounted(path):
    # Path.is_mount() misses same-filesystem binds, including file mounts.
    status = subprocess.run(['mountpoint', '-q', '--nofollow', path]).returncode
    if status not in (0, 32):
        sys.exit(f'wolf-retrodeck: cannot check mountpoint: {path}')
    return status == 0


def pin(source, dest, directory):
    # Docker opens Source at session launch. Bind the checked inode now, never
    # re-resolving a path that the desktop user can replace in the meantime.
    if not source.is_absolute() or '..' in source.parts:
        sys.exit(f'wolf-retrodeck: unsafe source: {source}')
    flags = os.O_PATH | os.O_NOFOLLOW
    fd = os.open('/', flags | os.O_DIRECTORY)
    try:
        for i, part in enumerate(source.parts[1:], 1):
            parent = fd
            want_dir = directory or i < len(source.parts) - 1
            fd = os.open(part, flags | (os.O_DIRECTORY if want_dir else 0), dir_fd=parent)
            os.close(parent)
        if not directory and not stat.S_ISREG(os.fstat(fd).st_mode):
            sys.exit(f'wolf-retrodeck: invalid disk: {source}')
        if not dest.exists():
            if directory:
                dest.mkdir(mode=0o700)
            else:
                dest.touch(mode=0o600, exist_ok=False)
        if not mounted(dest):
            if dest.lstat().st_uid != os.geteuid():
                sys.exit(f'wolf-retrodeck: unsafe mountpoint: {dest}')
            subprocess.run(['mount', '--no-canonicalize', '--bind', f'/proc/self/fd/{fd}', dest],
                           pass_fds=(fd,), check=True)
        if not os.path.samefile(fd, dest):
            sys.exit(f'wolf-retrodeck: incorrect bind: {dest}')
    finally:
        os.close(fd)
    return dest


def unpin(root):
    # Leave the empty, private placeholders alone; never delete mounted data.
    for name in PIN_NAMES:
        dest = root / name
        if dest.exists() and mounted(dest):
            subprocess.run(['umount', '--no-canonicalize', '--internal-only', dest], check=True)


def profile_mounts(library, tv, pins):
    # Mount over the initialized TV profile. Don't let Docker create root-owned
    # parent directories or let first-time setup populate the desktop saves.
    ready = tv.parent / '.var/app/net.retrodeck.retrodeck/config/retrodeck/.lock'
    if not ready.is_file() or not (tv / 'bios').is_dir() or not (tv / 'saves').is_dir():
        print('wolf-retrodeck: finish TV setup, then restart Wolf to enable profile sharing')
        return []
    # xemu stores progress on the writable virtual disk, not just in saves/.
    shared = ['ES-DE/themes', 'bios/mcpx_1.0.bin', 'bios/Complex.bin']
    writable = WRITABLE if pins else []
    mounts = []
    for name in shared + writable:
        source, target = library / name, tv / name
        directory = name in ('saves', 'ES-DE/themes')
        if name in ('bios/mcpx_1.0.bin', 'bios/Complex.bin') and not source.exists():
            # Some libraries group firmware by system. Never choose between dumps.
            candidates = [p for p in source.parent.rglob(source.name, case_sensitive=False)
                          if not p.is_symlink() and p.is_file()]
            if len(candidates) != 1:
                print(f'wolf-retrodeck: {len(candidates)} candidates for {name}; keeping TV version')
                continue
            source = candidates[0]
        if not source.exists() and not source.is_symlink() and name != 'saves':
            if name in writable and (target.exists() or target.is_symlink()):
                sys.exit('wolf-retrodeck: refusing to pair shared saves with a private Xbox disk')
            print(f'wolf-retrodeck: desktop {name} missing; keeping TV version')
            continue
        if source.resolve() != source or target.resolve() != target:
            sys.exit(f'wolf-retrodeck: refusing redirected profile mount: {name}')
        if name in writable:
            source = pin(source, pins / source.name, directory)
        elif not (source.is_dir() if directory else source.is_file()):
            sys.exit(f'wolf-retrodeck: missing or invalid desktop {name}')
        mounts.append(bind(source, '/home/retro/retrodeck/' + name, writable=name in writable))
    return mounts


def shared_mounts(library, pins, runner, host):
    if (not library.is_absolute() or library.name != 'retrodeck'
            or library.parent in (Path('/'), Path('/home/retro')) or '..' in library.parts):
        sys.exit('wolf-retrodeck: expected a separate desktop ~/retrodeck')
    # A distinct Wolf state folder leaves the old TV config, BIOS and saves intact.
    runner['name'] = 'WolfRetroDECKShared'
    runner['env'].append(f'WOLF_RD_LIBRARY={library}')
    # A private parent for transient folders (logs, backups). Only the mounts
    # below survive. GoW runs the session as uid 1000.
    host['Tmpfs'] = {str(library): 'uid=1000,gid=1000,mode=0700,nosuid,nodev,size=256m'}
    mounts = [bind('/var/lib/wolf/retrodeck-profile.py', '/opt/gow/retrodeck-profile.py')]
    app = library.parent / '.var/app/net.retrodeck.retrodeck'
    for name in ('config', 'data'):
        mounts.append(bind(pin(app / name, pins / name, True), '/mnt/desktop/' + name))
    for name in LENT + LIVE:
        path = library / name
        if name not in REQUIRED and not path.exists() and not path.is_symlink():
            continue
        origin = pin(path, pins / path.name, name != 'bios/xbox_hdd.qcow2')
        mounts.append(bind(origin, str(path), writable=name in LIVE))
    return mounts


def application(template, library, seccomp, tv, pins, shared=False):
    app = tomllib.loads(template.read_text())
    runner = app['runner']
    create = json.loads(runner['base_create_json'])
    host = create['HostConfig']
    host['SecurityOpt'].append(retrodeck_seccomp(seccomp))
    # Locked mounts below Docker's private /proc block a nested procfs mount.
    # Omission or null restores the Engine defaults.
    host['ReadonlyPaths'] = []
    host['MaskedPaths'] = sysfs_masks(Path('/sys/devices/system/cpu'))
    mounts = [bind('/var/lib/flatpak/app/net.retrodeck.retrodeck'),
              bind('/var/lib/flatpak/runtime'),
              bind('/var/lib/wolf/retrodeck.sh', '/opt/gow/launch-comp.sh')]
    if shared:
        host['Mounts'] = mounts + shared_mounts(library, pins, runner, host)
    else:
        for folder, target in [('roms', 'roms'), ('bios', 'bios'), ('ES-DE/downloaded_media', 'media')]:
            source = library / folder
            if target == 'media' and not source.exists():
                continue
            if not source.is_dir() or source.resolve() != source:
                sys.exit(f'wolf-retrodeck: missing directory or symlink: {source}')
            mounts.append(bind(source, '/mnt/' + target))
        host['Mounts'] = mounts + profile_mounts(library, tv, pins)
    runner['base_create_json'] = json.dumps(create, separators=(',', ':'))
    return app


def tv_apps(data):
    profiles = [p for p in data['profiles'] if p['id'] == 'tv']
    if len(profiles) != 1:
        sys.exit('wolf-retrodeck: expected exactly one tv profile')
    return profiles[0]['apps']


def update(config, desired):
    if config.is_symlink() or not config.is_file():
        sys.exit('wolf-retrodeck: expected a regular config file')
    text = config.read_text()
    # Wolf's toml++ omits the final newline. Without it tomlkit can append
    # [[profiles.apps]] directly to the previous runner's last value.
    if not text.endswith('\n'):
        text += '\n'
    document = tomlkit.parse(text)
    expected = tomllib.loads(text)
    apps = tv_apps(expected)
    matches = [i for i, app in enumerate(apps) if app['title'] == 'RetroDECK'
               or app['runner'].get('name') in ('WolfRetroDECK', 'WolfRetroDECKShared')]
    if len(matches) > 1:
        sys.exit('wolf-retrodeck: multiple matching apps; check the TV profile')
    if matches:
        index, = matches
        old = apps[index]
        if 'WOLF_MANAGED_RETRODECK=1' not in old['runner'].get('env', []):
            sys.exit('wolf-retrodeck: refusing to replace an unmanaged app')
        if old == desired:
            return
        del tv_apps(document)[index]
        del apps[index]
    elif desired is None:
        return
    if desired is not None:
        tv_apps(document).append(desired)
        apps.append(desired)
    updated = tomlkit.dumps(document)
    if tomllib.loads(updated) != expected:
        sys.exit('wolf-retrodeck: refusing changes outside the managed app')
    info = config.stat()
    with tempfile.NamedTemporaryFile('w', dir=config.parent, delete=False) as tmp:
        try:
            tmp.write(updated)
            tmp.flush()
            os.fchown(tmp.fileno(), info.st_uid, info.st_gid)
            os.fchmod(tmp.fileno(), info.st_mode & 0o777)
            os.fsync(tmp.fileno())
            os.replace(tmp.name, config)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    name = (desired or old)['runner']['name']
    print('wolf-retrodeck:', 'registered' if desired else 'withdrew', f'tv/{name}')


if __name__ == '__main__':
    match sys.argv[1:]:
        case ['add', path, template, library, seccomp, *flags] if not flags or (
                len(flags) == 2 and flags[0] in ('--share-saves', '--share-profile')):
            config = Path(path)
            tv = config.parent.parent / 'profile-data/tv/WolfRetroDECK/retrodeck'
            pins = pin_root(flags[1]) if flags else None
            update(config, application(Path(template), Path(library), Path(seccomp), tv, pins,
                                       shared=flags[:1] == ['--share-profile']))
        case ['remove', path]:
            update(Path(path), None)
        case ['unpin', path]:
            unpin(pin_root(path))
        case _:
            sys.exit('usage: wolf-retrodeck.py add CONFIG TEMPLATE LIBRARY SECCOMP '
                     '[--share-saves PIN_DIR | --share-profile PIN_DIR] | remove CONFIG | unpin PIN_DIR')
