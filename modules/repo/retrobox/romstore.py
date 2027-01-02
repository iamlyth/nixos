"""Stream RomM downloads into the desktop library without replacing any game."""
import ctypes
import hashlib
import io
import os
import re
import stat
import tempfile
import time
import zipfile
import zlib
from contextlib import ExitStack, nullcontext
from pathlib import Path

from runtime import CATALOG


def _zip_limit(system):
    # Arcade archives contain all the board's chips, not a single cartridge.
    return 512 << 20 if "arcade" in CATALOG[system] else 64 << 20


_PLAYABLE = {ext for row in CATALOG.values() for ext in row["extensions"]}
# Other formats these cores can pick first inside a ZIP, even though the
# installer doesn't accept them as standalone games.
_CORE_EXTRAS = {
    "snes9x": {"swc", "fig", "bs"},
    "genesis_plus_gx": {"m3u", "mdx", "smd", "cue", "bms", "sg", "68k", "sgd"},
}


class _ZipReader(io.FileIO):
    # ZipFile reads the whole central directory before we can check member count.
    def read(self, size=-1):
        if size > 1 << 20:
            raise zipfile.BadZipFile
        return super().read(size)


def _check_zip(fd, system, *, cartridge=None):
    """Validate the entire ZIP, optionally copying the one game to a private stream."""
    entry = CATALOG[system]
    arcade = "arcade" in entry
    candidates = _PLAYABLE | _CORE_EXTRAS.get(entry.get("core"), set())
    try:
        if os.fstat(fd).st_size > _zip_limit(system):
            raise zipfile.BadZipFile
        with _ZipReader(fd, closefd=False) as raw, zipfile.ZipFile(raw) as archive:
            files = archive.infolist()
            if len(files) > (1024 if arcade else 64) or sum(f.file_size for f in files) > _zip_limit(system):
                raise zipfile.BadZipFile
            game = None
            for f in files:
                path = Path(f.filename)
                if (f.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or f.filename != f.orig_filename
                        or path.is_absolute() or ".." in path.parts or "\\" in f.filename
                        or stat.S_ISLNK(f.external_attr >> 16)):
                    raise zipfile.BadZipFile
                if arcade and path.suffix.lower() in (".zip", ".7z", ".rar"):
                    raise zipfile.BadZipFile
                ext = path.suffix[1:].lower()
                if not arcade and not f.is_dir() and ext in candidates:
                    if game is not None or not f.file_size or ext == "zip" or ext not in entry["extensions"]:
                        raise zipfile.BadZipFile
                    game = f
                with archive.open(f) as member:
                    while chunk := member.read(1 << 20):  # Reading to EOF verifies CRC.
                        if cartridge is not None and f is game:
                            cartridge.write(chunk)
                    if member.tell() != f.file_size:
                        raise zipfile.BadZipFile
            if arcade:
                playable = any(f.file_size and not f.is_dir() for f in files)
            else:
                playable = "zip" in entry["extensions"] and game is not None
            if not playable or len(set(archive.namelist())) != len(files):
                raise zipfile.BadZipFile
            return game.filename if game is not None else None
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


def _platform(stack, library, system):
    root = _directory(stack, library)
    try:
        os.mkdir(system, 0o755, dir_fd=root)
        created = True
    except FileExistsError:
        created = False
    directory = _directory(stack, system, root)
    if created:
        os.fchmod(directory, 0o755)
    return root, directory


def _check_platform(library, system, root, directory):
    if (not os.path.samestat(os.fstat(root), library.lstat())
            or not os.path.samestat(os.fstat(directory), os.lstat(system, dir_fd=root))):
        raise ValueError("ROM library changed during install")


def _publish_folder(parent, destination, name):
    # Ordinary rename can silently replace an empty destination directory.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(parent, b"ready", destination, os.fsencode(name), 1):  # RENAME_NOREPLACE
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _identity(directory, name, folder=False):
    info = os.lstat(name, dir_fd=directory)
    if not (stat.S_ISDIR if folder else stat.S_ISREG)(info.st_mode):
        raise ValueError("Unsafe GD-ROM path")
    return info.st_dev, info.st_ino, info.st_ctime_ns


def valid_gdrom(system, board, disc):
    return (system in ("naomi", "naomi2", "naomigd")
            and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}\.(zip|ZIP)", board["file_name"]) is not None
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}\.(chd|CHD)", disc["file_name"]) is not None
            and board["file_size_bytes"] <= _zip_limit(system))


def install_gdrom(library, system, game, files, source, check, commit=None):
    # ES-DE treats board.zip/board.zip as one game. Flycast looks for the
    # GD-ROM under board/ relative to the actual ZIP. Never use server paths.
    board, disc = files
    name, chd = board["file_name"], disc["file_name"].lower()
    if type(game) is not int or game <= 0 or not valid_gdrom(system, board, disc):
        raise ValueError("Expected a short board ZIP and GD-ROM filename")
    stem = Path(name).stem
    marker = f".retrobox-{game}"
    with ExitStack() as stack:
        root, directory = _platform(stack, library, system)
        matches = [n for n in os.listdir(directory) if n.casefold() == name.casefold()]
        if matches and matches != [name]:
            raise ValueError("Ambiguous GD-ROM name")

        def transfer(entry, parent=None):
            if parent is None:
                # A killed worker must leave neither a partial disc nor a complete board ZIP.
                raw = os.open(".", os.O_RDWR | os.O_TMPFILE, 0o600, dir_fd=root)
            else:
                filename = name if entry is board else chd
                raw = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            out = stack.enter_context(os.fdopen(raw, "rb" if matches else "w+b"))
            _transfer(out, entry, lambda: source(entry), check, bool(matches), entry is board)
            out.flush()
            if os.fstat(raw).st_size != entry["file_size_bytes"]:
                raise ValueError("GD-ROM size mismatch")
            if entry is board:
                _check_zip(raw, system)
            if not matches:
                os.fchmod(raw, 0o644)
                os.fsync(raw)
            return raw

        if matches:
            folder = _directory(stack, name, directory)
            media = _directory(stack, stem, folder)

            def snapshot():
                if set(os.listdir(folder)) != {marker, name, stem} or os.listdir(media) != [chd]:
                    raise ValueError("Incomplete or conflicting GD-ROM set")
                return (_identity(directory, name, True), _identity(folder, stem, True),
                        _identity(folder, marker), _identity(folder, name), _identity(media, chd))

            before = snapshot()
            transfer(board, folder)
            transfer(disc, media)
        else:
            space = os.fstatvfs(root)
            if space.f_bavail * space.f_frsize < sum(f["file_size_bytes"] for f in files) + (16 << 20):
                raise ValueError("Not enough free space for this GD-ROM")
            board_fd = transfer(board)
            disc_fd = transfer(disc)
        check()
        with commit if commit is not None else nullcontext():
            _check_platform(library, system, root, directory)
            if matches != [n for n in os.listdir(directory) if n.casefold() == name.casefold()]:
                raise ValueError("GD-ROM changed during install")
            if matches:
                if before != snapshot():
                    raise ValueError("GD-ROM changed during install")
                return "already_installed"
            # Only local metadata operations between naming the downloads and publication.
            with tempfile.TemporaryDirectory(dir=f"/proc/self/fd/{root}") as stage:
                parent = _directory(stack, stage)
                os.mkdir("ready", dir_fd=parent)
                folder = _directory(stack, "ready", parent)
                os.mkdir(stem, dir_fd=folder)
                media = _directory(stack, stem, folder)
                os.close(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644, dir_fd=folder))
                os.fchmod(folder, 0o755)
                os.fchmod(media, 0o755)
                os.link(f"/proc/self/fd/{board_fd}", name, dst_dir_fd=folder, follow_symlinks=True)
                os.link(f"/proc/self/fd/{disc_fd}", chd, dst_dir_fd=media, follow_symlinks=True)
                _publish_folder(parent, directory, name)
        for fd in (media, folder, directory):
            os.fsync(fd)
        return "done"


def install(library: Path, system: str, name: str, entry: dict | tuple, source, check, commit=None):
    if isinstance(entry, tuple):
        return install_gdrom(library, system, entry[0]["rom_id"], entry, source, check, commit)
    with ExitStack() as stack:
        root, directory = _platform(stack, library, system)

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
                _check_platform(library, system, root, directory)
                if _existing(directory, system, name, size) != existing:
                    raise ValueError("ROM library changed during install")
                if existing:
                    return "already_installed"
                try:
                    os.link(f"/proc/self/fd/{fd}", name, dst_dir_fd=directory, follow_symlinks=True)
                except FileExistsError:
                    raise ValueError("ROM filename is already in use") from None
            os.fsync(directory)
            return "done"
