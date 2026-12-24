#!/usr/bin/env python3
"""Lend the desktop Steam library to Wolf's streamed Steam, read-only.

Usage: wolf-share-library.py [--status | --watch] <desktop steamapps> <wolf state> <seed.toml> <config.toml> <wolf socket>

The desktop library is never written: its `common` folder (every installed
game) is mounted read-only where the streamed Steam keeps its own, and each
game's install record (appmanifest_<appid>.acf) is copied into the streamed
Steam's library while the desktop copy is fully installed. Saves,
compatibility files and updates stay with whichever Steam owns them. Only
mounts that point at the desktop library are managed; any doubt leaves the
config alone.

--status reports without writing. --watch only refreshes install records and
waits while Wolf reports a running session. Wolf and Den own config.toml
while running, so mounts are changed only in the Wolf service's ExecStartPre.
"""
import copy
import json
import os
import re
import socket
import sys
import tempfile
import tomllib
from pathlib import Path

HOME = '/home/retro'  # Wolf mounts a session's folder here (sessions/common.cpp).
LIBRARY = f'{HOME}/.local/share/Steam/steamapps'
PAIR = re.compile(r'"([^"]*)"\s+(?:"([^"]*)"|([0-9]+))')
RECORD = re.compile(r'appmanifest_([0-9]+)\.acf$')
FULLY_INSTALLED = 4


def fields_of(text: str) -> dict:
    """Key/value pairs of a Valve manifest; numbers may be quoted or bare."""
    return {key.lower(): quoted or bare for key, quoted, bare in PAIR.findall(text)}


def die(message: str, *args) -> None:
    sys.exit(f'wolf-share-library: {message.format(*args)}')


def steam_app(seed: Path) -> tuple:
    """(profile id, title, runner name) of the streamed Steam app in the seed."""
    found = [
        (profile['id'], app['title'], app['runner']['name'])
        for profile in tomllib.loads(seed.read_text())['profiles']
        for app in profile['apps']
        if app.get('runner', {}).get('image', '').startswith('ghcr.io/games-on-whales/steam')
    ]
    if len(found) != 1:
        die('expected one Steam app in {}, found {}', seed, len(found))
    return found[0]


def installed(library: Path) -> dict:
    """{appid: install record bytes} of the desktop games that are complete and present."""
    records = {}
    for manifest in sorted(library.glob('appmanifest_*.acf')):
        appid = RECORD.match(manifest.name)
        if not appid or not manifest.is_file():
            continue
        fields = fields_of(manifest.read_text(errors='replace'))
        try:
            complete = fields.get('appid') == appid.group(1) and int(fields.get('stateflags', '0')) == FULLY_INSTALLED
            present = fields.get('installdir', '') and (library / 'common' / fields['installdir']).is_dir()
        except ValueError:
            complete = False
        if complete and present:
            records[appid.group(1)] = manifest.read_bytes()
    return records


def records_home(state: Path, steam: tuple, create: bool):
    """The streamed Steam's library inside its own state folder, or None when the game folder doesn't exist."""
    profile, _, runner = steam
    folder = state / 'profile-data' / profile / runner
    if not folder.is_dir():
        return None
    library = folder / '.local' / 'share' / 'Steam' / 'steamapps'
    if create:
        owner = folder.stat()
        for part in (library.parent.parent.parent, library.parent.parent, library.parent, library):
            if not part.is_dir():
                part.mkdir()
                os.chown(part, owner.st_uid, owner.st_gid)
    return library


def sync_records(library: Path, home: Path, wanted: dict, verbose: bool) -> str:
    """Make the streamed Steam's records match the desktop's: {added, refreshed, removed}."""
    home_owner = home.stat()
    counts = {'added': 0, 'refreshed': 0, 'removed': 0}
    for appid, data in wanted.items():
        target = home / f'appmanifest_{appid}.acf'
        kind = 'refreshed' if target.is_file() else 'added'
        if target.is_file() and target.read_bytes() == data:
            continue
        fd, tmp = tempfile.mkstemp(dir=home, prefix='.share-')
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(data)
            os.chown(tmp, home_owner.st_uid, home_owner.st_gid)
            os.chmod(tmp, 0o644)
            os.replace(tmp, target)
        except BaseException:
            os.unlink(tmp)
            raise
        counts[kind] += 1
        if verbose:
            print(f'wolf-share-library: {kind} the install record of game {appid}', flush=True)
    for stale in home.glob('appmanifest_*.acf'):
        if RECORD.match(stale.name) and stale.stem.split('_')[1] not in wanted:
            stale.unlink()
            counts['removed'] += 1
            if verbose:
                print(f'wolf-share-library: removed the install record of {stale.name} (gone or incomplete on the desktop)', flush=True)
    return ', '.join(f'{count} {name}' for name, count in counts.items()) or 'already current'


def sessions_active(sock: str) -> bool:
    """True when Wolf answers with a running session, or with something unreadable."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3)
            client.connect(str(sock))
            client.sendall(b'GET /api/v1/sessions HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
            data = b''
            while chunk := client.recv(65536):
                data += chunk
    except OSError:
        return False  # Wolf isn't running: nobody is streaming.
    head, _, body = data.partition(b'\r\n\r\n')
    if b' 200' not in head or not body.strip():
        return True
    try:
        return bool(json.loads(body))
    except ValueError:
        return True


def array_end(lines: list, start: int) -> int:
    """Last line of the array that opens on `lines[start]`."""
    depth = 0
    for idx in range(start, len(lines)):
        for char in lines[idx]:
            depth += char == '['
            depth -= char == ']'
        if depth == 0:
            return idx
    die('unterminated mounts array')


def steam_in(parsed: dict, steam: tuple) -> dict:
    profile, title, _ = steam
    return next(a for p in parsed['profiles'] if p['id'] == profile for a in p['apps'] if a['title'] == title)


def sync_mounts(config: Path, steam: tuple, library: Path, mount: str | None) -> None:
    """Point the streamed Steam at the desktop games, read-only; other mounts stay."""
    before = tomllib.loads(config.read_text())
    mounts = steam_in(before, steam)['runner'].get('mounts')
    if mounts is None:
        die('the Steam app has no mounts list; leaving {} alone', config)
    if any(re.search(r'[\[\]]', m) for m in mounts + [mount or '']):
        die('a mount contains [ or ], which this script cannot rewrite safely')
    managed = str(library / 'common')
    kept = [m for m in mounts if not m.startswith(f'{managed}:')]
    new = kept + [mount] if mount else kept
    if new == mounts:
        return

    lines = config.read_text().splitlines(keepends=True)
    section = current_profile = current_title = None
    span = None
    for idx, line in enumerate(lines):
        text = line.strip()
        if text == '[[profiles]]':
            section, current_profile, current_title = 'profile', None, None
        elif text == '[[profiles.apps]]':
            section, current_title = 'app', None
        elif text.startswith('['):
            section = 'runner' if text == '[profiles.apps.runner]' else 'other'
        elif section == 'profile' and text.startswith('id = '):
            current_profile = text.split('"')[1] if '"' in text else None
        elif section == 'app' and text.startswith('title = ') and '"' in text:
            current_title = text.split('"')[1]
        if (span is None and section == 'runner' and current_profile == steam[0] and current_title == steam[1]
                and re.match(r'mounts\s*=', text)):
            span = (idx, array_end(lines, idx))
    if span is None:
        die('the Steam app has no mounts line; leaving {} alone', config)

    start, end = span
    indent = lines[start][:len(lines[start]) - len(lines[start].lstrip())]
    updated = ''.join(lines[:start]) + f'{indent}mounts = [{", ".join(json.dumps(m) for m in new)}]\n' + ''.join(lines[end + 1:])

    expected = copy.deepcopy(before)
    steam_in(expected, steam)['runner']['mounts'] = new
    if tomllib.loads(updated) != expected:
        die('refusing to write {}: it would change more than the game mounts', config)
    fd, tmp = tempfile.mkstemp(dir=config.parent, prefix='.share-')
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, config.stat().st_mode & 0o777)
        os.chown(tmp, config.stat().st_uid, config.stat().st_gid)
        os.replace(tmp, config)
    except BaseException:
        os.unlink(tmp)
        raise
    print(f'wolf-share-library: game mount now: {new}', flush=True)


def main(argv: list) -> int:
    mode = argv.pop(1) if argv[1:2] and argv[1] in ('--status', '--watch') else None
    if len(argv) != 6:
        die('usage: wolf-share-library.py [--status | --watch] <desktop steamapps> <wolf state> <seed.toml> <config.toml> <wolf socket>')
    library, state, seed, config, sock = (Path(arg) for arg in argv[1:6])
    steam = steam_app(seed)
    verbose = mode == '--status'
    mount = f'{library}/common:{LIBRARY}/common:ro' if (library / 'common').is_dir() else None
    wanted = installed(library) if mount else {}

    if mode == '--watch' and sessions_active(sock):
        print('wolf-share-library: refresh postponed: a Wolf session is running', flush=True)
        return 0

    skipped = len(list(library.glob('appmanifest_*.acf'))) - len(wanted) if mount else 0
    if not mount:
        print(f'wolf-share-library: desktop Steam library not found or empty at {library}', flush=True)
    elif verbose:
        for appid in wanted:
            record = library / f'appmanifest_{appid}.acf'
            fields = fields_of(record.read_text(errors='replace'))
            size = int(fields.get('sizeondisk', '0')) / 2**30
            lent = (library / 'common' / fields['installdir']).is_dir()
            print(f'wolf-share-library: {fields.get("name", appid)} ({appid}): {size:.1f} GiB, '
                  f'{"lent" if lent else "skipped: folder missing"}', flush=True)
        if skipped:
            print(f'wolf-share-library: {skipped} game(s) not lent: being installed, updated or repaired on the desktop', flush=True)

    home = records_home(state, steam, create=mode is None)
    changed = 'records not touched: the streamed Steam has no folder yet'
    if home and home.is_dir() and mode != '--status':
        changed = sync_records(library, home, wanted, verbose)

    if mode is None and config.is_file():
        sync_mounts(config, steam, library, mount)
        print(f'wolf-share-library: {len(wanted)} desktop game(s) lent read-only; {changed}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
