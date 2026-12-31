"""Stream one RomM file into the desktop library without replacing any game."""
import hashlib
import io
import os
import stat
import time
import zipfile
import zlib
from contextlib import ExitStack, nullcontext
from pathlib import Path

from runtime import CATALOG


def _zip_limit(system):
    # Arcade archives contain all the board's chips, not a single cartridge.
    return 512 << 20 if "arcade" in CATALOG[system] else 64 << 20


_PLAYABLE = {"." + ext for row in CATALOG.values() for ext in row["extensions"]}


class _ZipReader(io.FileIO):
    # ZipFile reads the whole central directory before we can check member count.
    def read(self, size=-1):
        if size > 1 << 20:
            raise zipfile.BadZipFile
        return super().read(size)


def _check_zip(fd, system):
    arcade = "arcade" in CATALOG[system]
    try:
        with _ZipReader(fd, closefd=False) as raw, zipfile.ZipFile(raw) as archive:
            files = archive.infolist()
            if len(files) > (1024 if arcade else 64) or sum(f.file_size for f in files) > _zip_limit(system):
                raise zipfile.BadZipFile
            games = []
            for f in files:
                path = Path(f.filename)
                if (f.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or path.is_absolute() or ".." in path.parts or "\\" in f.filename
                        or stat.S_ISLNK(f.external_attr >> 16)):
                    raise zipfile.BadZipFile
                if arcade and path.suffix.lower() in (".zip", ".7z", ".rar"):
                    raise zipfile.BadZipFile
                if not f.is_dir() and path.suffix.lower() in _PLAYABLE:
                    games.append(path.suffix.lower() if f.file_size else None)
                with archive.open(f) as member:
                    while member.read(1 << 20):  # Reading to EOF verifies CRC.
                        pass
                    if member.tell() != f.file_size:
                        raise zipfile.BadZipFile
            playable = any(f.file_size and not f.is_dir() for f in files) if arcade else games == ["." + system]
            if not playable or len(set(archive.namelist())) != len(files):
                raise zipfile.BadZipFile
    except (zipfile.BadZipFile, ValueError, RuntimeError, EOFError, zlib.error, OverflowError):
        if arcade:
            raise ValueError("Invalid arcade ZIP; expected an intact chip set") from None
        raise ValueError("Invalid ZIP; expected one playable ROM with valid CRC") from None


def _directory(stack, path, parent=None):
    try:
        fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except NotADirectoryError:
        raise ValueError("Unsafe ROM library path") from None
    stack.callback(os.close, fd)
    return fd


def _existing(directory, system, name, size):
    stem = Path(name).stem.casefold()
    names = {f"{stem}.{ext}" for ext in CATALOG[system]["extensions"]}
    if any(other != name and other.casefold() in names for other in os.listdir(directory)):
        raise ValueError("Another ROM has the same game name")
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size != size:
        raise ValueError("ROM filename is already in use")
    return info.st_dev, info.st_ino, info.st_ctime_ns


def _transfer(game, entry, source, check, existing, zipped):
    # RomM can hash an unpacked member, not the original ZIP bytes.
    hashes = {} if zipped else {h: hashlib.new(h) for h in ("sha1", "md5") if entry.get(h + "_hash")}
    left = entry["file_size_bytes"]
    deadline = time.monotonic() + 15
    with nullcontext(game) if existing and hashes else source() as stream:
        # Don't wait for a full MiB from a slow HTTP response between polls.
        read = getattr(stream, "read1", stream.read)
        while chunk := read(min(1 << 20, left + 1)):
            left -= len(chunk)
            if left < 0:
                break
            if not existing:
                game.write(chunk)
            elif not hashes and game.read(len(chunk)) != chunk:
                raise ValueError("Existing ROM differs from the download")
            for digest in hashes.values():
                digest.update(chunk)
            if time.monotonic() >= deadline:
                check()
                deadline = time.monotonic() + 15
    if left or any(d.hexdigest() != str(entry[h + "_hash"]).lower() for h, d in hashes.items()):
        raise ValueError("ROM size or checksum mismatch")


def install(library: Path, system: str, name: str, entry: dict, source, check, commit=None):
    with ExitStack() as stack:
        root = _directory(stack, library)
        try:
            os.mkdir(system, 0o755, dir_fd=root)
            created = True
        except FileExistsError:
            created = False
        directory = _directory(stack, system, root)
        if created:
            os.fchmod(directory, 0o755)

        size = entry["file_size_bytes"]
        zipped = name.lower().endswith(".zip")
        if zipped and size > _zip_limit(system):
            raise ValueError("ROM ZIP too large")
        existing = _existing(directory, system, name, size)
        if existing:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        else:
            space = os.fstatvfs(directory)
            if space.f_bavail * space.f_frsize < size + (16 << 20):
                raise ValueError("Not enough free space for this ROM")
            fd = os.open(".", os.O_RDWR | os.O_TMPFILE, 0o600, dir_fd=directory)
        with os.fdopen(fd, "rb" if existing else "w+b") as game:
            _transfer(game, entry, source, check, existing, zipped)
            game.flush()
            if zipped:
                _check_zip(fd, system)
            if not existing:
                os.fchmod(fd, 0o644)
                os.fsync(fd)
            check()
            # Exclude the desktop only for the final path checks and atomic link.
            with commit if commit is not None else nullcontext():
                if (not os.path.samestat(os.fstat(root), library.lstat())
                        or not os.path.samestat(os.fstat(directory), os.lstat(system, dir_fd=root))
                        or _existing(directory, system, name, size) != existing):
                    raise ValueError("ROM library changed during install")
                if existing:
                    return "already_installed"
                try:
                    os.link(f"/proc/self/fd/{fd}", name, dst_dir_fd=directory, follow_symlinks=True)
                except FileExistsError:
                    raise ValueError("ROM filename is already in use") from None
            os.fsync(directory)
            return "done"
