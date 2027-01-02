"""Private, per-game save transactions and emulator launch for Retrobox."""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

CATALOG = json.loads(Path(__file__).with_name("systems.json").read_text())
LIMIT = 256 << 20
MAX_FILES = 4096
RECORD = struct.Struct(">HI")  # UTF-8 path length, file length. No links or compression.


def prefix(root):
    if not re.fullmatch("[a-z0-9]+", root.parent.name) or not re.fullmatch("[1-9][0-9]*", root.name):
        raise ValueError("A linked RomM game is required")
    return f"RBX1 {root.parent.name} {root.name}\n".encode()


def checked(name):
    parts = name.split("/")
    if (len(parts) > 16 or any(p in ("", ".", "..") for p in parts)
            or any(c in name for c in "\\\x00\n\r") or len(name.encode()) > 2048):
        raise ValueError("Invalid save path")
    return name


def save_stat(path, *, directory=False):
    # Path.exists() can suppress I/O errors. Only ENOENT means no save.
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise ValueError(f"Unsafe save path: {path}")
    return info


def restore(root, dest):
    current = root / "current.sav"
    if not save_stat(current):
        return None
    return read_bundle(root, current, dest)


def check_sizes(sizes, previous=None, system=None):
    # PSP and Wii can contain empty marker files alongside real content.
    if not any(sizes.values()):
        raise ValueError("Empty save payload; previous copy retained")
    for name, old in (previous or {}).items():
        size = sizes.get(name)
        fixed = (name.suffix.lower() in {".ps2", ".srm", ".mcd", ".vmu", ".raw"}
                 or (system == "dreamcast" and name.suffix.lower() == ".bin")
                 or (name.is_relative_to("flycast/saves/reicast")
                     and name.suffix.lower() in {".nvmem", ".nvmem2", ".eeprom"}))
        if old and name.name.endswith(".state.auto") and not size and "arcade" in CATALOG.get(system, {}):
            raise ValueError("Missing arcade resume state; previous save retained")
        if (old and size == 0) or (fixed and old and (size is None or size < old)):
            raise ValueError(f"Missing or truncated card: {name}; previous copy retained")


def read_bundle(root, current, dest=None, sizes=None):
    # Same decoder for ES-DE's preflight checks (no extraction) and actual play.
    info = current.lstat()
    size = info.st_size
    header = prefix(root)
    if not stat.S_ISREG(info.st_mode) or not len(header) + 32 < size <= LIMIT:
        raise ValueError("Invalid save size or type")
    with current.open("rb") as src:
        digest = hashlib.sha256()

        def consume(n):
            if src.tell() + n > size - 32:
                raise ValueError("Truncated save")
            data = src.read(n)
            if len(data) != n:
                raise ValueError("Short read")
            digest.update(data)
            return data

        if consume(len(header)) != header:
            raise ValueError("Wrong game or system")
        files, folders = {}, set()
        while src.tell() < size - 32:
            n, remaining = RECORD.unpack(consume(RECORD.size))
            name = Path(checked(consume(n).decode()))
            if (len(files) >= MAX_FILES or name in files or name in folders
                    or any(p in files for p in name.parents)):
                raise ValueError("Invalid save tree")
            files[name] = remaining
            if root.parent.name == "xbox":
                import xbox
                if name != Path("xbox.delta") or remaining > xbox.MAX_DELTA:
                    raise ValueError("Unexpected Xbox save payload")
                data = consume(remaining)
                xbox.validate_delta(data)
                if dest is not None:
                    with (dest / name).open("xb") as out:
                        out.write(data)
                continue
            if name.name.endswith(".state.auto") and "arcade" in CATALOG.get(root.parent.name, {}):
                import arcade
                data = consume(remaining)
                arcade.validate_state(data)
                if dest is not None:
                    (dest / name).parent.mkdir(parents=True, exist_ok=True)
                    with (dest / name).open("xb") as out:
                        out.write(data)
                folders.update(name.parents)
                continue
            folders.update(name.parents)
            if dest is not None:
                (dest / name).parent.mkdir(parents=True, exist_ok=True)
            with (contextlib.nullcontext() if dest is None else (dest / name).open("xb")) as out:
                while remaining:
                    piece = consume(min(remaining, 1 << 20))
                    if out:
                        out.write(piece)
                    remaining -= len(piece)
        if digest.digest() != src.read(32):
            raise ValueError("Damaged Retrobox save")
        check_sizes(files)
        if sizes is not None:
            sizes.update(files)
        return digest.digest()


def pack(root, view, out, previous=None):
    digest = hashlib.sha256()

    def emit(data):
        if out.tell() + len(data) + 32 > LIMIT:
            raise ValueError("Retrobox save too large")
        digest.update(data)
        out.write(data)

    emit(prefix(root))
    files = []

    def walk(folder):
        # iterdir propagates I/O errors; never upload a partial tree after a failed scan.
        for path in folder.iterdir():
            name = checked(path.relative_to(view).as_posix())
            st = path.lstat()
            if stat.S_ISDIR(st.st_mode):
                walk(path)
            elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= LIMIT:
                files.append((name.encode(), path, st.st_size))
                if len(files) > MAX_FILES:
                    raise ValueError("Too many save files")
            else:
                raise ValueError("Unsafe file in game saves")

    if not stat.S_ISDIR(view.lstat().st_mode):
        raise ValueError("Missing or redirected save directory")
    walk(view)
    if files:
        check_sizes({p.relative_to(view): n for _, p, n in files}, previous, root.parent.name)
    for name, path, length in sorted(files):
        emit(RECORD.pack(len(name), length))
        emit(name)
        with path.open("rb") as src:
            start = out.tell()
            while data := src.read(1 << 20):
                emit(data)
            if out.tell() - start != length:
                raise ValueError("Save changed during capture")
    out.write(digest.digest())
    return digest.digest() if files else None


def seal(root, before, failed=False):
    current = root / "current.sav"
    view = root / "pending"
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as out:
        temp = Path(out.name)
        try:
            previous = {}
            if before is not None and read_bundle(root, current, sizes=previous) != before:
                raise ValueError("Local save changed while playing")
            after = pack(root, view, out, previous)
            if after != before:
                if failed or not after:
                    raise ValueError(f"Unfinished or empty save, local files retained in {view}")
                out.flush()
                os.fsync(out.fileno())
                if root.parent.name == "xbox" or "arcade" in CATALOG.get(root.parent.name, {}):
                    read_bundle(root, temp)
                if bool(save_stat(current)) != (before is not None):
                    raise ValueError("Local save changed while playing")
                if before is not None:
                    save_stat(root / "previous.sav")
                    with tempfile.TemporaryDirectory(dir=root) as scratch:
                        backup = Path(scratch) / "previous"
                        os.link(current, backup)
                        os.replace(backup, root / "previous.sav")
                os.replace(temp, current)
        finally:
            temp.unlink(missing_ok=True)
    # Never mistake a partially removed tree for a crash during play.
    with tempfile.TemporaryDirectory(dir=root) as garbage:
        os.rename(view, Path(garbage) / "done")


def recover(root):
    """Explicit, offline recovery only. Never automatically promote crash debris."""
    prefix(root)
    if not save_stat(root / "pending", directory=True) or save_stat(root / "local/xbox.raw"):
        raise ValueError("No recoverable directory, or an unfinished Xbox disk needs inspection")
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = root / "current.sav"
        before = read_bundle(root, current) if save_stat(current) else None
        if "arcade" in CATALOG.get(root.parent.name, {}):
            import arcade
            if save_stat(root / "pending" / arcade.STATE_ERROR):
                raise ValueError(f"Refusing recovery after a RetroArch state error; inspect {root / 'pending'}")
            arcade.recover_states(root / "pending", CATALOG[root.parent.name]["arcade"])
        seal(root, before)


@contextlib.contextmanager
def session(root, *, preflight=None, sync=None):
    prefix(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Pin the inode without changing the content path, stem or extension seen by the emulator.
    with (root / "lock").open("a") as lock, (sync.guard.open() if sync is not None else contextlib.nullcontext()):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending = root / "pending"
        if save_stat(pending, directory=True) or save_stat(root / "local/xbox.raw"):
            raise ValueError(f"Interrupted save; inspect {pending} before playing")
        # Keep the lock, but never create recovery state while waiting on firmware.
        if preflight is not None:
            preflight()
        if sync is not None:
            sync.begin()
        with tempfile.TemporaryDirectory(dir=root) as temp:
            before = restore(root, Path(temp))
            os.rename(temp, pending)
        try:
            if sync is not None:
                sync.guard.check()
            yield pending
        except BaseException:
            if "arcade" in CATALOG.get(root.parent.name, {}):
                import arcade
                if save_stat(pending / arcade.STATE_ERROR):
                    raise
            seal(root, before, failed=True)
            raise
        # Never seal another game's progress: even a later retry must see pending.
        if sync is not None:
            sync.guard.check()
        seal(root, before)
        if sync is not None:
            sync.finish()


def launch_core(bundle, core, rom, work, view, *, guard=None):
    save_dir = view
    overrides = work / "retroarch.cfg"
    settings = {"sort_savefiles_enable": "false", "sort_savefiles_by_content_enable": "false",
                "savefiles_in_content_dir": "false"}
    if core == "ppsspp":
        # This core's GLEW initialization needs GLX (XWayland on Wayland).
        settings["video_context_driver"] = "x"
        # Only the game's data belongs in the bundle, not SYSTEM, cheats, etc.
        save_dir = work / "stick"
        target = save_dir / "PSP/SAVEDATA"
        target.parent.mkdir(parents=True, exist_ok=True)
        if not (target.is_symlink() and target.readlink() == view):
            target.symlink_to(view)
        assets = work / "system/PPSSPP"
        assets.parent.mkdir(exist_ok=True)
        if assets.is_symlink():
            assets.unlink()
        assets.symlink_to(bundle / "ppsspp-assets")
        settings["system_directory"] = assets.parent
    settings["savefile_directory"] = save_dir
    overrides.write_text("".join(f'{key} = "{val}"\n' for key, val in settings.items()))
    # -L first also selects the PSX firmware preflight in the Nix wrapper.
    if guard is not None:
        guard.check()
    return subprocess.run([bundle / "bin/retroarch", "-L", bundle / "cores" / f"{core}_libretro.so",
                           "--appendconfig", overrides, rom], cwd=work, check=False).returncode


def run(profile, bundle, system, game, rom, core=None, *, online=False):
    entry = CATALOG.get(system, {})
    if (not entry or not re.fullmatch("[1-9][0-9]*", game)
            or not rom.is_file() or rom.suffix[1:].lower() not in entry["extensions"]):
        raise ValueError("Expected a supported game linked to a RomM ID")
    if core not in entry.get("arcade", [None]):
        raise ValueError("Unsupported arcade core for this system")
    root = profile / "native" / system / game
    work = root / "local"
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    emulator = entry.get("native", "retroarch")
    exe = bundle / "bin" / emulator
    guard = sync = None
    if online and core is None:
        import portable
        import snapshots
        guard = snapshots.RomGuard(rom)
        if system == "xbox":
            import xboxcodec
            codec = xboxcodec.Codec(profile, rom)
            standard = None
        else:
            import savecodec
            standard = codec = savecodec.Codec(system, rom)
        guard.check()
        client = snapshots.Client(profile, system, int(game), rom, codec.core, guard=guard)
        if standard is not None:
            standard.bind_server_name(client.file_name)
            client.normalize = standard.normalize
        sync = portable.Sync(root, rom, codec, client)
    pads = []
    if emulator in ("pcsx2-qt", "dolphin-emu"):
        import gamepads
        pads = gamepads.detect(bundle)
        if not pads and os.environ.get("RETROBOX_CLIENT") == "Wolf":
            raise ValueError("Connect a Moonlight gamepad before launching this game")

    def prepare_firmware():
        if system in ("ps2", "xbox", "dreamcast") or core == "flycast":
            import firmware
            if system in ("naomi", "naomigd") and rom.stem in firmware.NAOMI_BIOS:
                return firmware.ensure(profile, system, board=rom.stem)
            fetch = firmware.optional if system == "dreamcast" else firmware.ensure
            fetch(profile, system)

    with session(root, preflight=prepare_firmware, sync=sync) as view:
        if system == "xbox":
            import xbox
            status = xbox.run(exe, rom, profile, work, view)
        elif core is not None:
            import arcade
            status = arcade.launch(bundle, core, rom, work, view)
        elif emulator == "retroarch":
            status = launch_core(bundle, entry["core"], rom, work, view, guard=guard)
        else:
            import discs
            status = discs.run(system, exe, rom, profile, work, view, pads=pads)
        if status:
            raise RuntimeError(f"{exe.name} exited with status {status}")


if __name__ == "__main__":
    os.umask(0o077)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if len(sys.argv) == 5 and sys.argv[1] == "--verify":
        try:
            incoming = Path(sys.argv[4])
            identity = Path(sys.argv[2]) / sys.argv[3]
            sizes = {}
            read_bundle(identity, incoming, sizes=sizes)
            current = incoming.with_name("current.sav")
            if incoming.name == "incoming.tmp" and save_stat(current):
                existing = {}
                read_bundle(identity, current, sizes=existing)
                check_sizes(sizes, existing, identity.parent.name)
        except (ValueError, OSError) as error:
            sys.exit(f"Retrobox: {error}")
        sys.exit(0)
    if len(sys.argv) not in (4, 5):
        sys.exit("Use ES-DE to launch a Retrobox game")
    try:
        (Path.home() / ".snapshot-status").unlink(missing_ok=True)
        run(Path.home(), Path(os.environ["RETROBOX_BUNDLE"]), sys.argv[1], sys.argv[2],
            Path(sys.argv[3]).absolute(), *sys.argv[4:], online=True)
    except (ValueError, OSError, RuntimeError) as error:
        sys.exit(f"Retrobox: {error}")