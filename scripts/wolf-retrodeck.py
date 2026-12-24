#!/usr/bin/env python3
"""Manage one TV app while the Wolf broker is stopped. Never reseed config.toml."""
import json
import os
import sys
import tempfile
import tomllib
from pathlib import Path

import tomlkit


def bind(source, target=None):
    # Unlike -v, Docker API Mounts won't create missing paths in the user's home.
    return {'Type': 'bind', 'Source': str(source), 'Target': target or str(source),
            'ReadOnly': True, 'BindOptions': {'NonRecursive': True}}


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


def application(template, library, seccomp):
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
    for folder, target in [('roms', 'roms'), ('bios', 'bios'), ('ES-DE/downloaded_media', 'media')]:
        source = library / folder
        if target == 'media' and not source.exists():
            continue
        if not source.is_dir() or source.resolve() != source:
            sys.exit(f'wolf-retrodeck: missing directory or symlink: {source}')
        mounts.append(bind(source, '/mnt/' + target))
    host['Mounts'] = mounts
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
               or app['runner'].get('name') == 'WolfRetroDECK']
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
    print('wolf-retrodeck:', 'registered' if desired else 'withdrew', 'tv/WolfRetroDECK')


if __name__ == '__main__':
    match sys.argv[1:]:
        case ['add', path, template, library, seccomp]:
            update(Path(path), application(Path(template), Path(library), Path(seccomp)))
        case ['remove', path]:
            update(Path(path), None)
        case _:
            sys.exit('usage: wolf-retrodeck.py add CONFIG TEMPLATE LIBRARY SECCOMP | remove CONFIG')
