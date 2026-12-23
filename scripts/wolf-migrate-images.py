#!/usr/bin/env python3
"""Declaratively pin runner images in Wolf's writable config.

Usage: wolf-migrate-images.py <seed.toml> <config.toml>

Wolf and Den own config.toml while running, so this runs only in the service's
ExecStartPre. Only `runner.image` of apps that the seed manages (same profile
id and title, same image repository) is replaced. Identity, paired clients,
Den edits and formatting elsewhere stay byte-for-byte. Any doubt aborts.
"""
import os
import re
import shutil
import stat
import sys
import tempfile
import tomllib
from pathlib import Path

IMAGE = re.compile(r'^(?P<repo>[^@:]+)(?::[^@]*)?(?:@sha256:[0-9a-f]{64})?$')


def repo(image: str) -> str:
    """Repository of an image reference; a floating tag of it is still ours to pin."""
    match = IMAGE.match(image)
    if not match:
        raise ValueError(f'unrecognised image reference: {image!r}')
    return match.group('repo')


def managed(seed_path: Path) -> dict:
    seed = tomllib.loads(seed_path.read_text())
    return {
        (profile['id'], app['title']): app['runner']['image']
        for profile in seed['profiles']
        for app in profile['apps']
    }


def main(seed_path: Path, config_path: Path) -> int:
    wanted = managed(seed_path)
    original = config_path.read_bytes()
    lines = original.decode().splitlines(keepends=True)
    profile_id = title = None
    changed = []

    def flush_change(idx: int, old: str) -> None:
        line = lines[idx]
        lines[idx] = line.replace(f'"{old}"', f'"{new}"', 1)
        changed.append((profile_id, title, old, new))

    for idx, line in enumerate(lines):
        text = line.strip()
        if text == '[[profiles]]':
            profile_id = title = None
        elif text.startswith('id = ') and title is None:
            profile_id = text.split('"')[1] if '"' in text else None
        elif text == '[[profiles.apps]]':
            title = None
        elif text.startswith('title = ') and '"' in text:
            title = text.split('"')[1]
        elif text.startswith('image = ') and '"' in text:
            old = text.split('"')[1]
            new = wanted.get((profile_id, title))
            if new and repo(old) == repo(new) and old != new:
                flush_change(idx, old)

    if not changed:
        return 0
    updated = ''.join(lines).encode()
    before = tomllib.loads(original.decode())
    after = tomllib.loads(updated.decode())
    expected = tomllib.loads(original.decode())
    for profile in expected['profiles']:
        for app in profile['apps']:
            target = wanted.get((profile['id'], app['title']))
            if target:
                app['runner']['image'] = target
    if after != expected:
        sys.exit('Refusing to write: parsed config changed beyond managed images')
    mode = stat.S_IMODE(config_path.stat().st_mode)
    fd, tmp = tempfile.mkstemp(dir=config_path.parent, prefix='.migrate-')
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        shutil.copy2(config_path, config_path.with_suffix('.toml.prev'))
        os.replace(tmp, config_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    for profile_id, title, old, new in changed:
        print(f'wolf-migrate-images: {profile_id}/{title}: {old} -> {new}')
    print(f'wolf-migrate-images: updated {len(changed)} image reference(s); previous copy at {config_path}.prev')
    return 0


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('usage: wolf-migrate-images.py <seed.toml> <config.toml>')
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
