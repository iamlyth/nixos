"""Refresh a private RetroDECK app tree as the unprivileged GoW user, before Flatpak."""
import hashlib
import json
import re
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile

APP = Path('.var/app/net.retrodeck.retrodeck')
MARKER = '.wolf-input-base.json'


def refuse(reason):
    sys.exit(f'wolf-retrodeck: {reason}')


def real_dir(path):
    if path.is_symlink() or path.resolve() != path or not path.is_dir():
        refuse(f'expected real directory: {path}')


def copy_tree(source, target, old, new):
    # Never walk an app symlink. Flatpak also understands /var/config and
    # /var/data links; only the desktop's absolute app prefix needs changing.
    target.mkdir()
    for item in source.iterdir():
        dest = target / item.name
        mode = item.lstat().st_mode
        if stat.S_ISLNK(mode):
            dest.symlink_to(os.readlink(item).replace(old, new))
        elif stat.S_ISDIR(mode):
            if item.name.lower() not in ('cache', 'logs', 'shadercache', 'shader_cache'):
                copy_tree(item, dest, old, new)
        elif stat.S_ISREG(mode):
            if item.name.endswith(('.log', '.sock', '.pid')):
                continue
            if item.stat().st_size < 8 * 1024 * 1024:
                content = item.read_bytes()
                if b'\0' not in content and old.encode() in content:
                    dest.write_bytes(content.replace(old.encode(), new.encode()))
                    dest.chmod(mode & 0o700 | 0o600)
                    continue
            shutil.copyfile(item, dest)
            dest.chmod(mode & 0o700 | 0o600)


def check_source(source, library):
    for directory in ('config', 'data', 'config/retrodeck', 'config/ES-DE/settings'):
        real_dir(source / directory)
    for name in ('retrodeck/.lock', 'retrodeck/retrodeck.json', 'ES-DE/settings/es_settings.xml'):
        file = source / 'config' / name
        if file.is_symlink() or not file.is_file():
            refuse(f'finish desktop setup first: {name}')
    paths = json.loads((source / 'config/retrodeck/retrodeck.json').read_text())['paths']
    for key in ('rd_home', 'roms', 'bios', 'states', 'saves', 'storage'):
        expected = library if key == 'rd_home' else library / key
        if paths.get(key + '_path') != str(expected):
            refuse(f'nonstandard desktop {key} path')


# Separate input files are a single override. In mixed files track individual
# input sections (or flat keys), never the entire emulator configuration.
PAD_FILES = {'gcpadnew.ini', 'wiimotenew.ini', 'gckeynew.ini', 'freelookcontroller.ini',
             'hotkeys.ini', 'controls.ini', 'es_input.xml', 'es_input.cfg', 'dsuclient.ini'}
PAD_DIRS = {'input_configs', 'inputprofiles', 'input_profiles', 'controllerprofiles', 'autoconfig', 'remaps'}
INPUT = re.compile(rb'(?:pad\d*|controller(?:ports|\d*)|input(?:sources|\..*)?|controls|'
                   rb'hotkeys|shortcuts|(?:instance\d+\.)?(?:keyboard|joystick)|gamepad\d*)')


def input_parts(path, data):
    """Yield (input identifier or None, bytes) without normalizing emulator syntax."""
    names = [s.lower() for s in path.parts]
    if (names[-1] in PAD_FILES or path.suffix.lower() == '.rmp' or PAD_DIRS.intersection(names)
            or ('profiles' in names and {'gcpad', 'wiimote', 'hotkeys', 'gbapad'}.intersection(names))):
        yield 'file', data
        return
    # Keep the exact section spelling and repeated bindings. A generic INI
    # serializer would drop comments, duplicate keys and TOML quoting.
    section = None
    for line in data.splitlines(keepends=True):
        text = line.strip().lower()
        if text.startswith(b'[') and b']' in text:
            # Comments after a section header aren't part of the name.
            header = text[1:text.index(b']')].strip()
            section = header.decode('ascii', errors='surrogateescape') if INPUT.fullmatch(header) else None
        key = text.partition(b'=')[0].rstrip()
        if section:
            yield section, line
        elif (('retroarch' in names and key.startswith((b'input_', b'joypad_', b'menu_toggle_gamepad_combo')))
              or (names[-1] == 'dolphin.ini' and re.fullmatch(rb'sidevice\d+', key))):
            yield 'key:' + key.decode('ascii', errors='surrogateescape'), line
        else:
            yield None, line


def input_files(root):
    for tree in ('config', 'data'):
        real_dir(root / tree)
        for directory, _, files in os.walk(root / tree):
            for name in files:
                path = Path(directory) / name
                if (path.suffix.lower() in ('.ini', '.toml', '.cfg', '.rmp', '.yml', '.xml')
                        and stat.S_ISREG(path.lstat().st_mode)):
                    rel = path.relative_to(root)
                    controls = {}
                    for key, line in input_parts(rel, path.read_bytes()):
                        if key is not None:
                            controls.setdefault(key, bytearray()).extend(line)
                    if controls:
                        yield str(rel), controls


def merge_input(stage, name, changed):
    dest = stage / name
    if dest.resolve() != dest or dest.is_symlink():
        refuse('redirected input override')
    if 'file' in changed:
        if changed['file'] is None:
            dest.unlink(missing_ok=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(changed['file'])
        return
    if not dest.exists() and not any(changed.values()):
        return
    # RetroArch can create a per-game .cfg on the TV. Keep its
    # bindings, not unrelated TV-only graphics settings.
    dest.parent.mkdir(parents=True, exist_ok=True)
    base = dest.read_bytes() if dest.is_file() else b''
    output = bytearray()
    for key, line in input_parts(Path(name), base):
        if key in changed:
            block = changed[key]
            if block:
                output.extend(block)
                if not block.endswith(b'\n'):
                    output.extend(b'\n')
            changed[key] = b''
        else:
            output.extend(line)
    for key, block in changed.items():
        if block:
            if key.startswith('key:sidevice'):
                # Dolphin expects these in [Core], not the final section.
                header = re.search(rb'(?im)^\[core\][ \t]*\r?$', output)
                if header:
                    output[header.end():header.end()] = b'\n' + block.rstrip(b'\r\n')
                    continue
                output.extend(b'\n[Core]')
            output.extend(b'\n' + block)
    dest.write_bytes(output)


def carry_controls(app, stage):
    # A hash records an inherited seed. Null means an explicit TV override,
    # including an unbound key or a removed file. Never turn an override back
    # into a default just because both sides temporarily picked the same value.
    def digest(value):
        return hashlib.sha256(value).hexdigest()

    seeds = {name: {key: digest(value) for key, value in values.items()}
             for name, values in input_files(stage)}
    if app.exists():
        previous = json.loads((app / MARKER).read_text())
        current = dict(input_files(app))
        for name in previous.keys() | current.keys():
            before = previous.get(name, {})
            now = current.get(name, {})
            changed = {key: now.get(key) for key in before.keys() | now.keys()
                       if key not in now or digest(now[key]) != before.get(key)}
            if not changed:
                continue
            # Only touch paths discovered by walking the two real trees;
            # never construct a destination from the saved manifest alone.
            if name in seeds or name in current:
                merge_input(stage, name, changed)
            seeds.setdefault(name, {}).update(dict.fromkeys(changed))
    (stage / MARKER).write_text(json.dumps(seeds, sort_keys=True))


def xemu_firmware(stage, library):
    # Unlike the old private BIOS copy the desktop BIOS mount is read-only.
    # Redirect only missing stock paths, never an explicit custom selection.
    config = stage / 'config/xemu/xemu.toml'
    if config.resolve() != config or not config.is_file():
        return
    bios = library / 'bios'
    text = config.read_text()
    for name in ('mcpx_1.0.bin', 'Complex.bin'):
        path = bios / name
        if path.exists() or str(path) not in text:
            continue
        matches = [p for p in bios.rglob(name, case_sensitive=False)
                   if p.resolve() == p and p.is_file()]
        if len(matches) == 1 and not any(c in str(matches[0]) for c in "'\"\\\n\r"):
            for quote in ("'", '"'):
                text = text.replace(f'{quote}{path}{quote}', f'{quote}{matches[0]}{quote}')
        else:
            print(f'wolf-retrodeck: check {name}: no unique safe firmware path', file=sys.stderr)
    config.write_text(text)


def refresh(home, source, library):
    check_source(source, library)
    link = home / 'retrodeck'
    if not link.is_symlink() and not link.exists():
        link.symlink_to(library)
    if not link.is_symlink() or link.readlink() != library:
        refuse('unexpected TV library; old profile left alone')
    app = home / APP
    real_dir(home)
    for parent in (home / '.var', app.parent):
        if not parent.exists():
            parent.mkdir()
        real_dir(parent)
    previous = app.with_name(app.name + '.previous')
    # Recover the only gap between renames after a killed session. Never
    # replace a legacy profile or mistake a symlink for a managed generation.
    for path in (app, previous):
        if path.exists() or path.is_symlink():
            real_dir(path)
            if not (path / MARKER).is_file() or (path / MARKER).is_symlink():
                refuse('unmanaged TV app; refusing to replace it')
    if previous.exists() and not app.exists():
        previous.rename(app)
    with tempfile.TemporaryDirectory(dir=app.parent) as tmp:
        stage = Path(tmp) / 'profile'
        stage.mkdir()
        for name in ('config', 'data'):
            copy_tree(source / name, stage / name, str(library.parent / APP), str(app))
        for name in ('gamelists', 'collections', 'custom_systems', 'scripts', 'screensavers'):
            path = stage / 'config/ES-DE' / name
            target = library / 'ES-DE' / name
            if path.is_symlink():
                path.unlink()
            elif path.exists():
                if not target.is_dir() or any(path.iterdir()):
                    refuse(f'unexpected desktop ES-DE directory: {name}')
                path.rmdir()
            if target.is_dir():
                path.symlink_to(target)
            elif name in ('gamelists', 'collections'):
                refuse(f'missing shared {name}')
        xemu_firmware(stage, library)
        carry_controls(app, stage)
        # Take fully managed generations out of the recovery path *before*
        # deleting any files, so interrupted cleanup can't strand a partial tree.
        if previous.exists():
            previous.rename(Path(tmp) / 'stale')
        if app.exists():
            app.rename(previous)
        stage.rename(app)
        if previous.exists():
            previous.rename(Path(tmp) / 'old')


if __name__ == '__main__':
    os.umask(0o077)
    refresh(Path.home(), Path(sys.argv[1]), Path(sys.argv[2]))
