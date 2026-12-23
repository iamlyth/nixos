#!/usr/bin/env python3
"""Manage read-only mounts for Wolf's streamed Steam.

Usage: wolf-share-library.py [--status | --watch] <desktop steamapps> <wolf state> <seed.toml> <config.toml> <wolf socket>
       wolf-share-library.py (--sway | --remove-sway) <seed.toml> <config.toml> <template>

--sway supplies the managed Steam runner's Sway template independently of
library sharing. --remove-sway withdraws only that bind when Wolf stops.

The desktop library is never written: each complete game's folder is
mounted read-only where the streamed Steam keeps its own, so that Steam keeps
a normal writable library for its own games and tools. Each game's install record (appmanifest_<appid>.acf) is copied into the streamed
Steam's library while the desktop copy is fully installed. Saves,
compatibility files and updates stay with whichever Steam owns them.

--status reports without writing. --watch only refreshes install records and
waits while Wolf reports a running session. Wolf and Den own config.toml
while running, so mounts are changed only in ExecStartPre and ExecStopPost.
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
from typing import NoReturn

HOME = '/home/retro'  # Wolf mounts a session's folder here (sessions/common.cpp).
LIBRARY = f'{HOME}/.local/share/Steam/steamapps'
SWAY_CONFIG = Path('/cfg/sway/config')
PAIR = re.compile(r'"([^"]*)"\s+(?:"([^"]*)"|([0-9]+))')
RECORD = re.compile(r'appmanifest_([0-9]+)\.acf$')
FULLY_INSTALLED = 4
# Steam writes locks (e.g. soldier_platform_*/files/.ref) inside its runtimes.
# Keep these in the runner's writable home, including their own appmanifests.
PRIVATE_TOOL = re.compile(
    r'SteamLinuxRuntime(?:_.*)?|Proton(?:[ -].*)?|Steamworks Shared|Steam Controller Configs|SteamVR', re.I
)


def fields_of(text: str) -> dict:
    """Key/value pairs of a Valve manifest; numbers may be quoted or bare."""
    return {key.lower(): quoted or bare for key, quoted, bare in PAIR.findall(text)}


def die(message: str, *args) -> NoReturn:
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
    """Map complete desktop games to (manifest bytes, install folder), excluding tools."""
    records = {}
    for manifest in sorted(library.glob('appmanifest_*.acf')):
        appid = RECORD.match(manifest.name)
        if not appid or manifest.is_symlink() or not manifest.is_file():
            continue
        data = manifest.read_bytes()
        fields = fields_of(data.decode(errors='replace'))
        folder = fields.get('installdir', '')
        if PRIVATE_TOOL.fullmatch(folder) or not folder or folder.startswith('.') or re.search(r'[:/\[\]\x00-\x1f]', folder):
            continue
        source = library / 'common' / folder
        if source.is_symlink() or not source.is_dir():
            continue
        if fields.get('appid') == appid[1] and fields.get('stateflags') == str(FULLY_INSTALLED):
            records[appid[1]] = (data, folder)
    return records


def game_mount(library: Path, folder: str) -> str:
    return f'{library}/common/{folder}:{LIBRARY}/common/{folder}:ro'


def records_home(state: Path, steam: tuple, create: bool):
    """The streamed Steam's library inside its own state folder, or None when the game folder doesn't exist."""
    profile, _, runner = steam
    folder = state / 'profile-data' / profile / runner
    if not folder.is_dir():
        return None
    library = folder / '.local' / 'share' / 'Steam' / 'steamapps'
    if library.resolve() != library.absolute():
        die('refusing to edit manifests through a symlink: {}', library)
    if create:
        owner = folder.stat()
        for part in (library.parent.parent.parent, library.parent.parent, library.parent, library):
            if not part.is_dir():
                part.mkdir()
                os.chown(part, owner.st_uid, owner.st_gid)
    return library


def retire_records(home: Path, library: Path, wanted: dict, withdrawn: set[str], legacy: bool) -> int:
    """Back up obsolete, complete install records, never a private or pending tool."""
    if not (withdrawn or legacy) or (home / 'common').is_symlink():
        return 0
    backup = None
    count = 0
    for stale in home.glob('appmanifest_*.acf'):
        match = RECORD.fullmatch(stale.name)
        if not match or match[1] in wanted or stale.is_symlink() or not stale.is_file():
            continue
        data = stale.read_bytes()
        fields = fields_of(data.decode(errors='replace'))
        if fields.get('appid') != match[1] or fields.get('stateflags') != str(FULLY_INSTALLED):
            continue
        folder = fields.get('installdir', '')
        if PRIVATE_TOOL.fullmatch(folder):
            # Whole-library binds did not list individual folders. Require a
            # byte-identical desktop record for either generation of tool binds.
            original = library / stale.name
            if not (legacy or folder in withdrawn) or '/' in folder:
                continue
            if original.is_symlink() or not original.is_file() or original.read_bytes() != data:
                continue
        elif folder not in withdrawn:
            continue
        local = home / 'common' / folder
        if local.is_symlink() or (local.exists() and (not local.is_dir() or any(local.iterdir()))):
            continue
        # Docker may have created an empty mountpoint, not an installation.
        if backup is None:
            backup = Path(tempfile.mkdtemp(dir=home, prefix='.wolf-withdrawn-'))
        stale.rename(backup / stale.name)
        count += 1
    return count


def sync_records(home: Path, wanted: dict, removed: int) -> str:
    """Refresh only the manifests for configured game mounts."""
    home_owner = home.stat()
    counts = {'added': 0, 'refreshed': 0, 'removed': removed}
    for appid, (data, _) in wanted.items():
        target = home / f'appmanifest_{appid}.acf'
        if target.is_symlink():
            die('refusing to edit a symlink: {}', target)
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
    return ', '.join(f'{count} {name}' for name, count in counts.items()) or 'already current'


def sessions_active(sock: Path) -> bool:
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


def app_span(lines: list, parsed: dict, steam: tuple) -> tuple:
    """First and last line of the Steam app's block, found by counting [[profiles.apps]] headers.

    Wolf re-saves config.toml with its own indentation and quoting, so the
    text is never matched on those; only the order of profiles and apps is.
    """
    flat = [(p['id'], a['title']) for p in parsed['profiles'] for a in p['apps']]
    if flat.count(steam[:2]) != 1:
        die('expected one {} app in the {} profile, found {}', steam[1], steam[0], flat.count(steam[:2]))
    headers = [n for n, line in enumerate(lines) if line.strip() == '[[profiles.apps]]']
    if len(headers) != len(flat):
        die('cannot match app headers to the parsed profiles')
    first = headers[flat.index(steam[:2])]
    after = [n for n in headers if n > first] + [n for n, line in enumerate(lines) if n > first and line.strip() == '[[profiles]]']
    return first, (min(after) - 1 if after else len(lines) - 1)


def render_mounts(config: Path, steam: tuple, before: dict, new: list[str]) -> str | None:
    """Only rewrite the managed Steam runner's mount array."""
    mounts = steam_in(before, steam)['runner']['mounts']
    if any(re.search(r'[\[\]]', m) for m in mounts + new):
        die('a mount contains [ or ], which this script cannot rewrite safely')
    if new == mounts:
        return
    lines = config.read_text().splitlines(keepends=True)
    first, last = app_span(lines, before, steam)
    found = [n for n in range(first, last + 1) if re.match(r'mounts\s*=', lines[n].strip())]
    if len(found) != 1:
        die('expected one mounts line in the Steam app, found {}; leaving {} alone', len(found), config)
    start = found[0]
    end = array_end(lines, start)
    indent = lines[start][:len(lines[start]) - len(lines[start].lstrip())]
    updated = ''.join(lines[:start]) + f'{indent}mounts = [{", ".join(json.dumps(m) for m in new)}]\n' + ''.join(lines[end + 1:])

    expected = copy.deepcopy(before)
    steam_in(expected, steam)['runner']['mounts'] = new
    if tomllib.loads(updated) != expected:
        die('refusing to write {}: it would change more than the Steam mounts', config)
    return updated


def save_config(config: Path, updated: str) -> None:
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


def share_games(config: Path, steam: tuple, library: Path, home: Path | None,
                wanted: dict, watch: bool) -> tuple[dict, int]:
    """Never lend a manifest until its corresponding read-only bind is configured."""
    before = tomllib.loads(config.read_text())
    runner = steam_in(before, steam)['runner']
    if runner.get('name') != steam[2] or not isinstance(runner.get('mounts'), list):
        die('the Steam app has no mounts list or the runner changed; leaving {} alone', config)
    previous = runner['mounts']
    if watch:
        mounted = {key: entry for key, entry in wanted.items() if game_mount(library, entry[1]) in previous}
        return mounted, 0

    # Only exact binds produced by this helper count as ours, not custom Den
    # mounts with another destination. Also drop the old whole-library bind.
    legacy = f'{library}/common:{LIBRARY}/common:ro'
    kept, old = [], set()
    for mount in previous:
        folder = Path(mount.split(':', 1)[0]).name
        if folder not in ('', '.', '..') and mount == game_mount(library, folder):
            old.add(folder)
        elif mount != legacy:
            kept.append(mount)
    folders = dict.fromkeys(folder for _, folder in wanted.values())
    updated = render_mounts(config, steam, before, kept + [game_mount(library, folder) for folder in folders])
    removed = 0
    if updated is not None:
        # Validate first, then retire before replacing the only record of the
        # previous binds. A failed backup can be retried on the next startup.
        if home is not None:
            removed = retire_records(home, library, wanted, old.difference(folders), legacy in previous)
        save_config(config, updated)
    return wanted, removed


def has_custom_sway_mount(runner: dict, other_mounts: list[str]) -> bool:
    # Wolf appends its runner mounts to the Docker options set in Den.
    host = json.loads(runner.get('base_create_json') or '{}').get('HostConfig', {})
    binds = other_mounts + (host.get('Binds') or [])
    targets = [Path(m.split(':')[1] if ':' in m else m) for m in binds]
    targets.extend(Path(m['Target']) for m in host.get('Mounts') or [])
    return any(dest == SWAY_CONFIG or dest in SWAY_CONFIG.parents for dest in targets)


def configure_sway(seed: Path, config: Path, template: Path, *, remove: bool) -> None:
    """Manage only our exact bind, even when Den overrides the runner later."""
    steam = steam_app(seed)
    before = tomllib.loads(config.read_text())
    try:
        runner = steam_in(before, steam).get('runner', {})
    except StopIteration:  # The managed app was removed in Den.
        return
    mounts = runner.get('mounts')
    if not isinstance(mounts, list):
        return
    bind = f'{template}:{SWAY_CONFIG}:ro'
    kept = [m for m in mounts if m != bind]
    pinned = steam_in(tomllib.loads(seed.read_text()), steam)['runner']['image']
    if (not remove and runner.get('name') == steam[2] and runner.get('image') == pinned
            and 'RUN_SWAY=true' in runner.get('env', []) and not has_custom_sway_mount(runner, kept)):
        if mounts.count(bind) == 1:
            return
        kept.append(bind)
    elif bind not in mounts:
        return
    updated = render_mounts(config, steam, before, kept)
    if updated is not None:
        save_config(config, updated)
        action = 'added' if bind in kept else 'removed'
        print(f'wolf: {action} read-only Steam Sway template')


def main(argv: list) -> int:
    if len(argv) > 1 and argv[1] in ('--sway', '--remove-sway'):
        if len(argv) != 5:
            die('usage: wolf-share-library.py {} <seed.toml> <config.toml> <template>', argv[1])
        configure_sway(*map(Path, argv[2:]), remove=argv[1] == '--remove-sway')
        return 0
    mode = argv.pop(1) if argv[1:2] and argv[1] in ('--status', '--watch') else None
    if len(argv) != 6:
        die('usage: wolf-share-library.py [--status | --watch] <desktop steamapps> <wolf state> <seed.toml> <config.toml> <wolf socket>')
    library, state, seed, config, sock = (Path(arg) for arg in argv[1:6])
    steam = steam_app(seed)
    verbose = mode == '--status'
    available = not (library / 'common').is_symlink() and (library / 'common').is_dir()
    wanted = installed(library) if available else {}

    if mode == '--watch' and sessions_active(sock):
        print('wolf-share-library: refresh postponed: a Wolf session is running', flush=True)
        return 0

    skipped = len(list(library.glob('appmanifest_*.acf'))) - len(wanted) if available else 0
    if not available:
        print(f'wolf-share-library: desktop Steam library not found or empty at {library}', flush=True)
    elif verbose:
        for appid in wanted:
            record = library / f'appmanifest_{appid}.acf'
            fields = fields_of(record.read_text(errors='replace'))
            size = int(fields.get('sizeondisk', '0')) / 2**30
            print(f'wolf-share-library: {fields.get("name", appid)} ({appid}): {size:.1f} GiB, lent', flush=True)
        if skipped:
            print(f'wolf-share-library: {skipped} game(s) not lent: private Steam tools, incomplete installs'
                  ' or unsupported folders', flush=True)

    if verbose:
        return 0
    home = records_home(state, steam, create=mode is None)
    wanted, removed = share_games(config, steam, library, home, wanted, mode == '--watch')
    changed = 'records not touched: the streamed Steam has no folder yet'
    if home and home.is_dir():
        changed = sync_records(home, wanted, removed)
    if mode is None:
        print(f'wolf-share-library: {len(wanted)} desktop game(s) lent read-only, one read-only mount each; {changed}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
