"""RetroArch arcade sessions. Only the game data under pending/ travels via RomM."""
import fcntl
import hashlib
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path


def validate_state(data):
    """RetroArch 1.22 writes RASTATE v1, sized blocks aligned to eight bytes."""
    offset = 8
    memory = False
    if data[:8] == b"RASTATE\x01":
        while offset + 8 <= len(data):
            tag = data[offset:offset + 4]
            size = int.from_bytes(data[offset + 4:offset + 8], "little")
            offset += 8 + ((size + 7) & ~7)
            if tag == b"MEM " and size and not memory:
                memory = True
            elif tag == b"END " and not size and memory and offset == len(data):
                return
            elif tag not in (b"ACHV", b"RPLY"):
                break
    raise ValueError("Damaged arcade state; previous save retained")


INTERVAL = 60
STATE_ERROR = ".state-error"


def recover_states(view, cores):
    if (view / STATE_ERROR).exists():
        raise ValueError(f"Refusing recovery after a RetroArch state error; inspect {view}")
    # Normal exits retire slot zero. Only the explicit recovery command can
    # promote it after an interruption; don't touch any other manual slot.
    for core in cores:
        folder = view / core
        states = folder / "states"
        if view.is_symlink() or folder.is_symlink() or states.is_symlink():
            raise ValueError("Redirected arcade checkpoint")
        for checkpoint in states.glob("*.state"):
            auto = checkpoint.with_suffix(".state.auto")
            if (checkpoint.is_symlink() or not checkpoint.is_file() or auto.is_symlink()
                    or checkpoint.stat().st_size > 256 << 20):
                raise ValueError("Invalid arcade checkpoint")
            if not auto.exists() or checkpoint.stat().st_mtime_ns >= auto.stat().st_mtime_ns:
                validate_state(checkpoint.read_bytes())
                checkpoint.replace(auto)


def _play(args, work, view, resume):
    # A rejected load can still cold-boot and write a valid .auto. Block
    # recovery up front: there may be no space to record a failure later.
    rejected = view / STATE_ERROR
    rejected.open("xb").close()
    # RetroArch's autosave_interval is SRAM, not a state. Reserve slot 0.
    # Never expose the command listener on a network interface or share a port.
    try:
        proc = subprocess.Popen(args, cwd=work, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    except Exception:
        rejected.unlink()
        raise
    with proc:
        assert proc.stdin is not None and proc.stderr is not None
        verified = threading.Event()

        def forward(stream):
            sink = getattr(sys.stderr, "buffer", None)
            # RetroArch 1.22.2 only confirms queuing here. A deserialize
            # error can still arrive later, even on an otherwise clean exit.
            load = os.fsencode(f'[INFO] [State] Auto-loading save state from "{resume}"') if resume else None
            queued = load is None
            failed = False
            while line := stream.readline(16384):
                if load and line.startswith(load):
                    if line.rstrip() == load + b" succeeded.":
                        queued = True
                    else:
                        failed = True
                if ((b"[ERROR]" in line and b"[State]" in line)
                        or b"Loading state failed:" in line or b"Saving state failed:" in line):
                    failed = True
                if sink is not None:
                    try:
                        sink.write(line)
                    except (OSError, ValueError):
                        sink = None  # Keep draining and checking the child's pipe.
            if queued and not failed:
                verified.set()

        reader = threading.Thread(target=forward, args=(proc.stderr,))
        reader.start()
        os.set_blocking(proc.stdin.fileno(), False)
        while True:
            try:
                status = proc.wait(timeout=INTERVAL)
                break
            except subprocess.TimeoutExpired:
                try:
                    os.write(proc.stdin.fileno(), b"SAVE_STATE\n")
                except BlockingIOError:
                    continue
                except BrokenPipeError:
                    status = proc.wait()
                    break
        reader.join()
        if not verified.is_set():
            raise ValueError(f"RetroArch reported a state error; inspect {view}")
        rejected.unlink()
        return status


def _mapping(path):
    # Never let RetroArch follow a link or interpret config/includes in a
    # cross-client directory. Exchange only ordinary RetroPad remap lines.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError("Unsafe arcade remap")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Oversized arcade remap")
    name, _, buttons = raw.decode().partition("\n")
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,99}", name)
            or not all(re.fullmatch(r'input_(?:player\d+_(?:btn_\w+|(?:stk|key)_(?:\w+|[lr]_[xy][+-])|analog_dpad_mode)'
                                    r'|libretro_device_p\d+|remap_port_p\d+|turbo_\w+) = "(?:-?\d+|true|false)"', line)
                       for line in buttons.splitlines() if line)):
        raise ValueError("Unexpected arcade remap format")
    return name, buttons


@contextmanager
def _remaps(work, core, stem):
    shared = os.environ.get("RETROBOX_CONTROLS")
    if not shared:
        local = work / "remaps" / core
        local.mkdir(parents=True, exist_ok=True)
        yield local
        return
    root = work.parent
    store = Path(shared)
    key = store / f"{root.parent.name}-{root.name}-{core}.rmp"
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        directory = Path(tmp)
        old = _mapping(key)
        file = stem + ".rmp"
        if old is not None:
            name, buttons = old
            (directory / name).mkdir()
            (directory / name / file).write_text(buttons)
        yield directory
        saved = [d / file for d in directory.iterdir() if d.is_dir() and (d / file).is_file()]
        if not saved and not old:
            return
        lock = os.open(store, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if _mapping(key) != old:
                raise ValueError("Arcade controls changed in the other session")
            if not saved:
                key.unlink()
                return
            item, = saved
            with tempfile.NamedTemporaryFile("w", dir=store, delete=False) as out:
                staged = Path(out.name)
                try:
                    out.write(item.parent.name + "\n" + item.read_text())
                    out.flush()
                    _mapping(staged)
                    staged.replace(key)
                finally:
                    staged.unlink(missing_ok=True)
        finally:
            os.close(lock)


def _has_payload(folder, marker):
    # Unlike rglob/is_file, propagate scan and stat errors. Never discard
    # recovery metadata unless we can prove the game wrote nothing.
    for path in folder.iterdir():
        if path == marker:
            continue
        if not stat.S_ISDIR(path.lstat().st_mode) or _has_payload(path, marker):
            return True
    return False


def launch(bundle, core, rom, work, view):
    folder = view / core
    # An arcade driver is selected by archive stem. Replacing the board in
    # RomM must not silently feed another set this game's machine state.
    with rom.open("rb") as src:
        board = rom.stem + "\n" + hashlib.file_digest(src, "sha256").hexdigest()
    if core == "flycast" and rom.parent.name == rom.name:
        # ES-DE's folder-as-game: bind the state to the disc as well as the PIC.
        identity = rom.parent / (".retrobox-" + work.parent.name)
        media = rom.parent / rom.stem
        if (not identity.is_file() or identity.is_symlink() or rom.is_symlink()
                or media.is_symlink() or not media.is_dir()):
            raise ValueError("Missing or mismatched GD-ROM installation")
        discs = list(media.iterdir())
        if (len(discs) != 1 or discs[0].suffix != ".chd" or discs[0].is_symlink()
                or not discs[0].is_file()):
            raise ValueError("Expected a single GD-ROM disc")
        with discs[0].open("rb") as src:
            board += "\n" + discs[0].name + "\n" + hashlib.file_digest(src, "sha256").hexdigest()
    marker = folder / "board"
    first_launch = not folder.exists()
    if not first_launch and (not marker.is_file() or marker.read_text() != board):
        raise ValueError("ROM set changed; keep the previous save and check the archive")
    saves = folder / "saves"
    states = folder / "states"
    for path in (saves, states):
        path.mkdir(parents=True, exist_ok=True)
    settings = {
        "load_dummy_on_core_shutdown": "false", "quit_on_close_content": 2,
        "user_language": 0,  # Match the English auto-load diagnostic, not an exit save.
        "savefile_directory": saves, "savestate_directory": states,
        "sort_savefiles_enable": "false", "sort_savefiles_by_content_enable": "false",
        "sort_savestates_enable": "false", "sort_savestates_by_content_enable": "false",
        "savefiles_in_content_dir": "false", "savestates_in_content_dir": "false",
        "state_slot": 0, "savestate_auto_index": "false", "savestate_auto_save": "true",
        "savestate_auto_load": "true", "savestate_file_compression": "false",
        "savestate_thumbnail_enable": "false", "auto_overrides_enable": "false",
        "stdin_cmd_enable": "true", "network_cmd_enable": "false",
        "input_menu_toggle_gamepad_combo": 2, "input_remap_sort_by_controller_enable": "false",
        "auto_remaps_enable": "true", "input_remap_binds_enable": "true",
    }
    overrides = work / "arcade.cfg"
    args = [bundle / "bin/retroarch", "--verbose", "--appendconfig", overrides,
            "-L", bundle / "cores" / f"{core}_libretro.so", rom]
    auto = states / (rom.stem + ".state.auto")
    checkpoint = states / (rom.stem + ".state")
    before = auto.stat().st_mtime_ns if auto.exists() else None
    with _remaps(work, core, rom.stem) as remaps:
        settings["input_remapping_directory"] = remaps
        overrides.write_text("".join(f'{key} = "{val}"\n' for key, val in settings.items()))
        try:
            marker.write_text(board)
            status = _play(args, work, view, auto if before is not None else None)
        finally:
            if first_launch and not _has_payload(folder, marker):
                marker.unlink(missing_ok=True)
                (view / STATE_ERROR).unlink(missing_ok=True)
    if not status:
        if auto.exists() and auto.stat().st_mtime_ns != before:
            validate_state(auto.read_bytes())
            checkpoint.unlink(missing_ok=True)
        elif checkpoint.exists() or before is not None:
            raise ValueError("No fresh exit state; inspect pending before recovery")
    return status
