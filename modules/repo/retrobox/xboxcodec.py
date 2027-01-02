"""Opt-in per-title Sigil interchange for Retrobox's private xemu E: delta.

Only a disposable raw clone is visible to Sigil. No EEPROM is staged: use
matching local consoles for bound saves; a unit requiring conversion fails.
"""
import io
import os
import re
import stat
import tempfile
import zipfile
from pathlib import Path

import sigil
import xbox
from native import MAX_FILES, checked
from snapshots import Unit


def _private_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Expected a private regular Xbox file")
    return info


def _has_delta(view):
    if view.resolve(strict=True) != view.absolute():
        raise ValueError("Redirected Xbox save directory")
    present = False
    for entry in view.iterdir():
        if entry.name != "xbox.delta" or not 0 < _private_file(entry).st_size <= xbox.MAX_DELTA:
            raise ValueError("Expected only a bounded Xbox delta")
        present = True
    return present


class Codec:
    core = "xemu"

    def __init__(self, profile: Path, rom: Path):
        self.template = profile / "system/xbox/xbox_hdd.raw"
        self.content = rom.name
        try:
            if rom.suffix.lower() != ".iso" or not stat.S_ISREG(rom.lstat().st_mode):
                raise ValueError
            with rom.open("rb") as image:
                if image.read(4) == b"QFI\xfb":
                    raise ValueError
            game = sigil.extract(rom, platform="xbox", filename_fallback=False)
            if (game.platform != "xbox" or game.source != "binary"
                    or not re.fullmatch("[0-9A-F]{8}", game.save_id)):
                raise ValueError
        except (OSError, ValueError, sigil.SigilError):
            raise ValueError("Cannot identify the Xbox disc for save sync") from None
        self.game = game

    def _validate(self, unit):
        # Sigil can also import legacy, mixed-title archives. A synced unit
        # must instead describe exactly this title, on both sides of the wire.
        if (unit.shape != "multi" or unit.format != "neutral" or unit.name != self.game.save_id + ".zip"
                or not isinstance(unit.identity, str) or not re.fullmatch("[0-9a-f]{32}", unit.identity)
                or not isinstance(unit.data, bytes) or not unit.data.startswith(b"PK\x03\x04")
                or len(unit.data) > xbox.MAX_DELTA):
            raise ValueError("Invalid Xbox save unit")
        try:
            with zipfile.ZipFile(io.BytesIO(unit.data)) as archive:
                files = archive.infolist()
                if (not 0 < len(files) <= MAX_FILES or not 0 < sum(f.file_size for f in files) <= xbox.MAX_DELTA
                        or len({f.filename.casefold() for f in files}) != len(files)):
                    raise ValueError("Invalid Xbox save archive")
                key = self.game.save_id.lower()
                for entry in files:
                    name = checked(entry.orig_filename)
                    if (not name.lower().startswith((f"udata/{key}/", f"tdata/{key}/"))
                            or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)
                            or entry.flag_bits & 1
                            or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                        raise ValueError("Unsafe Xbox save member")
        except (zipfile.BadZipFile, NotImplementedError, UnicodeError):
            raise ValueError("Damaged Xbox save archive") from None

    def _collect(self, args, options, state):
        result = sigil.collect(*args, options=options, state=state or None)
        if result.restore_again or result.other_ids or result.unowned or result.alternates:
            raise ValueError("Incomplete or ambiguous Xbox save")
        if result.data is None:
            return None, result.state
        # Sigil calls this a folder; the snapshot envelope carries a ZIP.
        if result.shape != "folder":
            raise ValueError("Unexpected Xbox save shape")
        unit = Unit(result.artifact, result.data, result.identity_hash, "multi")
        self._validate(unit)
        return unit, result.state

    def _sync(self, view, state, incoming=None):
        try:
            return self._convert(view, state, incoming)
        except sigil.SigilError as exc:
            raise ValueError(f"Sigil refused Xbox save ({type(exc).__name__})") from None
        except OSError:
            raise ValueError("Cannot access private Xbox save or template") from None

    def _convert(self, view, state, incoming):
        delta = view / "xbox.delta"
        if not _has_delta(view) and incoming is None:
            return None, state
        if self.template.resolve(strict=True) != self.template.absolute():
            raise ValueError("Redirected Xbox HDD template")
        original = _private_file(self.template)
        with tempfile.TemporaryDirectory(dir=view.parent) as tmp, self.template.open("rb") as base:
            if not os.path.samestat(original, os.fstat(base.fileno())) or base.read(4) == b"QFI\xfb":
                raise ValueError("Expected a pristine, raw Xbox HDD template")
            path = Path(tmp) / "xbox.raw"
            args = self.game, self.core, self.content, tmp
            options = {"hdd_path": path.name}
            with path.open("x+b") as disk:
                header = xbox._clone(base, disk, original.st_size)
                if sigil.collect(*args, options=options).data is not None:
                    raise ValueError("Xbox HDD template already holds saves for this game")
                xbox._restore(disk, delta, header)
                if incoming is not None:
                    # Raw HDDs exceed Sigil's whole-image limit. Even a partial
                    # write here touches only the disposable clone.
                    result = sigil.restore(incoming.data, *args, state=state or None, options=options,
                                           unit_name=incoming.name, writes_parts=True)
                    if result.identity_hash != incoming.identity or result.hardcore_marker:
                        raise ValueError("Restored Xbox save identity mismatch")
                    state = result.state
                unit, collected_state = self._collect(args, options, state)
                xbox._check_disk(disk)
                now = self.template.lstat()
                if not os.path.samestat(original, now) or original.st_ctime_ns != now.st_ctime_ns:
                    raise ValueError("Xbox HDD template changed during sync")
                if incoming is None:
                    return unit, collected_state
                if not unit or unit.identity != incoming.identity:
                    raise ValueError("Restored Xbox save did not read back")
                staged = Path(tmp) / delta.name
                xbox._capture(base, disk, staged, header, original)
                staged.chmod(0o600)
                staged.replace(delta)
                return None, state

    def collect(self, view: Path, state: bytes) -> tuple[Unit | None, bytes]:
        return self._sync(view, state)

    def restore(self, view: Path, unit: Unit, state: bytes) -> bytes:
        self._validate(unit)
        return self._sync(view, state, unit)[1]
