#!/usr/bin/env python3
"""Read-only desktop preflight; run as the desktop user, not via sudo."""
import hashlib
import json
import os
import re
import runpy
import shutil
import stat
import subprocess
import sys
from pathlib import Path

WOLF = re.compile(r'^Wolf .*virtual')


def query(*args):
    if not shutil.which(args[0]):
        return ''
    return subprocess.run(args, text=True, capture_output=True).stdout.strip()


def xemu_status(bios, name):
    path = bios / name
    if name != 'xbox_hdd.qcow2' and not path.exists():
        found = [p for p in bios.rglob(name, case_sensitive=False) if not p.is_symlink() and p.is_file()]
        if len(found) > 1:
            return 'ambiguous: multiple copies in bios'
        if found:
            path = found[0]
    if path.is_symlink():
        return 'symlink: not shared'
    if not path.is_file():
        return 'missing'
    if not os.access(path, os.R_OK) or (name == 'xbox_hdd.qcow2' and not os.access(path, os.W_OK)):
        return 'check permissions'
    if name == 'mcpx_1.0.bin':
        # xemu publishes this dump ID, not a security check. Never print ROM data.
        with path.open('rb') as f:
            digest = hashlib.md5(f.read(4096), usedforsecurity=False).hexdigest()
        if digest != 'd49c52a4102f6df7bcf8d0617ac475ed':
            return f'unrecognized dump: {path.relative_to(bios)}'
    return f'found: {path.relative_to(bios)}'


def profile_paths(app, data):
    # Run the same path checks as GoW, without creating a profile or lock.
    helper = Path(__file__).resolve().parents[1] / 'modules/repo/wolf/retrodeck-profile.py'
    runpy.run_path(str(helper))['check_source'](app, data)
    for name in ('saves', 'states', 'storage', 'ES-DE/gamelists', 'ES-DE/collections'):
        path = data / name
        if path.resolve() != path or not path.is_dir() or not os.access(path, os.R_OK | os.W_OK | os.X_OK):
            sys.exit(f'Check {name}: need a writable real directory at {path}')


def retrodeck():
    app = 'net.retrodeck.retrodeck'
    root = Path('/var/lib/flatpak')
    deployment = root / 'app' / app / 'current/active'
    runtime = query('flatpak', 'info', '--system', '--show-runtime', app)
    if not runtime or not (deployment / 'files').is_dir():
        sys.exit('RetroDECK system Flatpak not found under /var/lib/flatpak')
    if not (root / 'runtime' / runtime / 'active/files').is_dir():
        sys.exit(f'Missing system runtime: {runtime}')
    home = Path.home()
    conf = home / '.var/app' / app / 'config/retrodeck/retrodeck.json'
    if not conf.is_file():
        sys.exit(f'Missing {conf}')
    cfg = json.loads(conf.read_text())
    print('RetroDECK:', cfg.get('version'), deployment.resolve(), runtime)
    data = home / 'retrodeck'
    profile = home / '.var/app' / app
    profile_paths(profile, data)
    print('Shared writes: saves, states, storage, ES-DE gamelists/collections, existing Xbox disk')
    print('TV refresh source (read-only):', query('du', '-sh', str(profile / 'config'), str(profile / 'data')))
    for key, relative in [('roms', 'roms'), ('bios', 'bios'), ('downloaded_media', 'ES-DE/downloaded_media')]:
        source = data / relative
        if key == 'downloaded_media' and not source.exists():
            print('No shared artwork directory; scrape on the desktop first')
            continue
        if cfg['paths'].get(key + '_path') != str(source) or not source.is_dir() or source.resolve() != source:
            sys.exit(f'Check {key}: expected a real directory at {source}')
        print('Read-only:', source)
    themes = data / 'ES-DE/themes'
    if themes.exists() and (themes.resolve() != themes or cfg['paths'].get('themes_path') != str(themes)):
        sys.exit(f'Check themes: expected {themes}')
    print('Read-only themes:', themes if themes.is_dir() else 'not present')
    for name in ('mcpx_1.0.bin', 'Complex.bin', 'xbox_hdd.qcow2'):
        status = xemu_status(data / 'bios', name)
        print('xemu', name, status)
        if not status.startswith('found:'):
            print('  Not ready for Xbox: resolve this before sharing Xbox progress.')
    print(query('df', '-h', '/var/lib'))


def libraries():
    home = Path.home()
    roots = {p.resolve() for p in (home/'.steam/root', home/'.local/share/Steam',
             home/'.var/app/com.valvesoftware.Steam/.local/share/Steam') if p.is_dir()}
    for root in list(roots):
        vdf = root/'steamapps/libraryfolders.vdf'
        if vdf.is_file():
            roots.update(Path(x).resolve() for x in re.findall(r'"path"\s*"([^"]+)"', vdf.read_text()))
    for root in sorted(roots):
        apps = root/'steamapps'
        if not apps.is_dir():
            print('Library offline:', root)
            continue
        sizes = []
        for f in apps.glob('appmanifest_*.acf'):
            text = f.read_text(errors='replace')
            name = re.search(r'"installdir"\s*"([^"]+)"', text)
            size = re.search(r'"SizeOnDisk"\s*"(\d+)"', text)
            if name and size and (apps/'common'/name[1]).is_dir():
                sizes.append(int(size[1]))
        print(root, query('findmnt', '-no', 'FSTYPE', '-T', str(root)),
              f'{len(sizes)} manifest+directory matches, {sum(sizes)/2**30:.1f} GiB reported')
    if not roots:
        print('No Steam root found for this user')
    app = 'net.retrodeck.retrodeck'
    print('RetroDECK:', query('flatpak', 'info', '--show-location', app) or 'not detected')
    print('Run --retrodeck separately to check the TV app prerequisites.')
    # Report without touching the share: looking at an automount point mounts it.
    print('RetroDECK home candidate:', home/'retrodeck' if (home/'retrodeck').is_dir() else 'not found')
    share = '/run/media/gamestore'
    mounted = share in query('findmnt', '-rn', '-o', 'TARGET').splitlines()
    print('Network share candidate:', share,
          'already mounted' if mounted else 'not mounted (not probed, since probing would mount it)')


def node_name(sysfs: Path) -> str:
    """Kernel name of a /sys/class/input or hidraw device, via its ancestor."""
    device = sysfs/'device'
    for _ in range(8):
        try:
            match = re.search(r'^HID_NAME="?([^"\n]+)"?', (device/'uevent').read_text(errors='replace'), re.M)
            if match:
                return match.group(1)
        except OSError:
            pass
        try:
            return (device/'name').read_text().strip()
        except OSError:
            device = device.parent
    return ''


def inputs():
    if os.geteuid() == 0:
        sys.exit('Run as the local GNOME user, not root')
    found = 0
    for node in sorted(Path('/dev').glob('input/event*')) + sorted(Path('/dev').glob('input/js*')) + \
            sorted(Path('/dev').glob('hidraw*')):
        if not WOLF.match(node_name(Path('/sys/class')/node)):
            continue
        found += 1
        info = node.stat()
        props = query('udevadm', 'info', '-q', 'property', '-n', str(node))
        readable = os.access(node, os.R_OK | os.W_OK)
        open_to_group = info.st_uid != 0 or info.st_gid != 0 or stat.S_IMODE(info.st_mode) & 0o077
        if readable or open_to_group or 'ID_SEAT=seat9' not in props:
            sys.exit(f'FAIL: {node} is readable={readable} mode={oct(stat.S_IMODE(info.st_mode))} '
                     f'uid={info.st_uid} gid={info.st_gid} seat_ok={"ID_SEAT=seat9" in props}; stop the stream')
        print(node, 'seat9, root-only; this user cannot open it')
    if not found:
        sys.exit('Inconclusive: no Wolf devices found; connect a controller in a live session')


def render_node():
    nodes = [p for p in Path('/dev/dri').glob('renderD*') if p.is_char_device()
             and (Path('/sys/class/drm')/p.name/'device/driver').resolve().name == 'amdgpu']
    if len(nodes) != 1:
        sys.exit(f'Expected one amdgpu render node; found {nodes}. Not guessing.')
    return nodes[0]


def ports(tcp, udp):
    for proto, wanted in [('tcp', tcp), ('udp', udp)]:
        wanted = wanted.split(',') if wanted else []
        for row in subprocess.check_output(['ss', '-Hln' + proto[0]], text=True).splitlines():
            local = row.split()[3]
            if local.rsplit(':', 1)[-1] in wanted:
                sys.exit(f'Conflict: {proto} {local} is already bound; nothing was stopped')


if __name__ == '__main__':
    if sys.argv[1:] == ['--inputs']:
        inputs()
    elif sys.argv[1:] == ['--retrodeck']:
        retrodeck()
    elif sys.argv[1:2] == ['--service']:
        ports(sys.argv[2], sys.argv[3])
        print(render_node())
    elif sys.argv[1:] == ['--den']:
        ports('48080,8088', '')
        print('Den ports 48080 and 8088 are free')
    elif len(sys.argv) == 1:
        print('NixOS:', query('nixos-version'), 'kernel:', os.uname().release)
        print('System:', Path('/run/current-system').resolve())
        print('Mesa:', (Path('/run/opengl-driver/lib/dri/radeonsi_drv_video.so')).resolve())
        print(query('ip', '-br', '-4', 'addr'))
        print(query('df', '-hT', '/var/lib', str(Path.home())))
        print('Commands:', {a:shutil.which(a) for a in ['steam','sunshine','docker','podman','moonlight']})
        for svc in ['sunshine','docker','podman','firewall','inputplumber','wolf','wolf-den']:
            print(svc, query('systemctl', 'is-active', svc), 'user:', query('systemctl','--user','is-active',svc))
        print('Relevant processes:', sorted(set(re.findall(r'(?im)^.*(?:steam|wine|proton|sunshine|gamescope|retrodeck|moonlight).*$', query('ps','-e','-o','comm=')))))
        libraries()
        print('AMD:', render_node())
        ports('47984,47989,48010,48080,8088', '47999,48100,48200')
        print('No conflicting listeners found')
    else:
        sys.exit('Usage: python3 scripts/wolf-check.py [--inputs | --retrodeck | --den | --service TCP UDP]')
