"""Run xemu against a fresh, private copy of a pristine stock-layout raw HDD.

Only changed blocks on E: travel, not config, cache, C:, firmware or EEPROM.
This is not a FATX file extractor: E: also includes metadata, deleted data and
any non-save writes. Use an empty UDATA/TDATA template and one game per disk.
Console-bound saves need matching locally provisioned EEPROMs on each client.
"""
import errno
import hashlib
import json
import os
import struct
import subprocess
import tempfile
from pathlib import Path

# Retail map: github.com/mborgerson/fatx/blob/master/libfatx/fatx_disk.c
E_START = 0xABE80000
E_SIZE = 0x1312D6000
BLOCK = 4096
CHUNK = 1 << 20
MAX_DELTA = 32 << 20
RECORD = struct.Struct(f"<I{BLOCK}s")  # E-relative block number, XOR against template
MAGIC = b"RBXBOX\x01"


def _check_inputs(system, rom, work, save):
    if work.is_relative_to(save.parent) or save.parent.is_relative_to(work):
        raise ValueError("Expected separate Xbox work and save directories")
    for entry in save.parent.iterdir():
        if entry != save or entry.is_symlink() or not entry.is_file():
            raise ValueError("Expected only xbox.delta in Xbox save")
    for path, sizes in ((system / "Complex.bin", (262144, 524288, 1048576)),
                        (system / "mcpx_1.0.bin", (512,))):
        if not path.is_file() or path.stat().st_size not in sizes:
            raise ValueError(f"Missing or wrong size Xbox firmware: {path}")
    for path in (rom, system / "xbox_hdd.raw"):
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing Xbox image: {path}")
        with path.open("rb") as src:
            if src.read(4) == b"QFI\xfb":
                raise ValueError(f"Expected raw, not QCOW: {path}")


def _eeprom(system, work):
    # With no seed xemu generates a random console identity on first boot.
    local, seed = work / "eeprom.bin", system / "eeprom.bin"
    if local.is_symlink() or (local.exists() and local.stat().st_nlink != 1):
        raise ValueError("Expected a private xemu EEPROM, not a link")
    source = local if local.exists() else seed
    if source.exists():
        if not source.is_file() or source.stat().st_size != 256:
            raise ValueError(f"Invalid Xbox EEPROM: {source}")
        if source == seed:
            with local.open("xb") as out:
                out.write(seed.read_bytes())


def _offsets(file, start, end):
    """Skip whole 1 MiB holes; fall back to sequential I/O without SEEK_DATA."""
    while start < end:
        try:
            offset = os.lseek(file.fileno(), start, os.SEEK_DATA)
        except OSError as exc:
            if exc.errno == errno.ENXIO:
                return
            if exc.errno != errno.EINVAL:
                raise
            yield from range(start, end, CHUNK)
            return
        start += (offset - start) // CHUNK * CHUNK
        if start < end:
            yield start
        start += CHUNK


def _read(file, pos, size):
    data = os.pread(file.fileno(), size, pos)
    if len(data) != size:
        raise ValueError("Short read from Xbox HDD")
    return data


def _clone(base, disk, size):
    if (not E_START + E_SIZE <= size <= 10 << 30 or size % 512
            or _read(base, E_START, 4) != b"FATX"):
        raise ValueError("Expected a stock-layout raw Xbox HDD template with FATX E:")
    # Bind the entire template, including its length, independent of sparseness.
    # Hash offset + bytes for each nonzero chunk so holes need no I/O or hashing.
    digest = hashlib.sha256(struct.pack("<Q", size))
    zero = bytes(CHUNK)
    disk.truncate(size)
    for pos in _offsets(base, 0, size):
        chunk = _read(base, pos, min(CHUNK, size - pos))
        if chunk != zero[:len(chunk)]:
            digest.update(struct.pack("<Q", pos))
            digest.update(chunk)
            disk.seek(pos)
            disk.write(chunk)
    disk.flush()
    return MAGIC + digest.digest()


def _xor(a, b):
    return (int.from_bytes(a) ^ int.from_bytes(b)).to_bytes(BLOCK)


def validate_delta(data, header=None):
    """Check the nested disk delta before acknowledging a download or changing a disk."""
    header_size = len(MAGIC) + hashlib.sha256().digest_size
    body = memoryview(data)[:-32]
    if len(data) > MAX_DELTA:
        raise ValueError("Xbox delta exceeds size limit")
    if (not data.startswith(header or MAGIC)
            or len(body) <= header_size or (len(body) - header_size) % RECORD.size
            or hashlib.sha256(body).digest() != data[-32:]):
        raise ValueError("Invalid Xbox delta or mismatched HDD template")
    records = body[header_size:]
    previous = 0  # Block zero contains the FATX superblock, not game data.
    for index, mask in RECORD.iter_unpack(records):
        if not previous < index < E_SIZE // BLOCK or not any(mask):
            raise ValueError("Invalid Xbox delta block")
        previous = index
    return records


def _restore(disk, save, header):
    if not save.exists():
        return
    with save.open("rb") as src:
        records = validate_delta(src.read(MAX_DELTA + 1), header)
    for index, mask in RECORD.iter_unpack(records):
        pos = E_START + index * BLOCK
        block = _read(disk, pos, BLOCK)
        disk.seek(pos)
        disk.write(_xor(block, mask))
    disk.flush()


def _check_disk(disk):
    if not os.path.samestat(os.fstat(disk.fileno()), os.lstat(disk.name)):
        raise ValueError("Private Xbox disk was replaced; refusing to proceed")


def _capture(base, disk, save, header, original):
    if (os.fstat(disk.fileno()).st_size != original.st_size
            or _read(base, E_START, BLOCK) != _read(disk, E_START, BLOCK)):
        raise ValueError("Xbox disk size or E: superblock changed; retaining private disk")
    end = E_START + E_SIZE
    positions = set(_offsets(base, E_START, end)) | set(_offsets(disk, E_START, end))
    data = bytearray(header)
    for pos in sorted(positions):
        length = min(CHUNK, end - pos)
        a, b = _read(base, pos, length), _read(disk, pos, length)
        if a == b:
            continue
        for i in range(0, length, BLOCK):
            left, right = a[i:i + BLOCK], b[i:i + BLOCK]
            if left != right:
                if len(data) + RECORD.size + 32 > MAX_DELTA:
                    raise ValueError("Xbox delta exceeds size limit; retaining private disk")
                data.extend(RECORD.pack((pos + i - E_START) // BLOCK, _xor(left, right)))
    _check_disk(disk)
    if os.fstat(base.fileno()).st_ctime_ns != original.st_ctime_ns:
        raise ValueError("Xbox template changed during play; retaining private disk")
    if len(data) == len(header):
        if save.exists():
            raise ValueError("Xbox E: reverted to the pristine template; retaining the last save and private disk")
        return
    data.extend(hashlib.sha256(data).digest())
    with tempfile.TemporaryDirectory(dir=Path(disk.name).parent) as tmp:
        staged = Path(tmp) / save.name
        with staged.open("xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        staged.replace(save)


def _play(exe, rom, system, work, disk):
    # xemu v0.8.141: ui/xemu.c and system/vl.c:2980-3108. Leaving hdd_path
    # empty lets us pass its normal drive options with explicit format=raw.
    # -dvd_path is forwarded (commas escaped by xemu) to QEMU's file=.
    # Construct the entire raw descriptor here; never probe a downloaded ISO.
    dvd = {"driver": "raw", "file": {"driver": "file", "filename": str(rom.absolute())}}
    drive = "index=0,media=disk,format=raw,locked=on,file=" + str(disk).replace(",", ",,")
    env = dict(os.environ, HOME=str(work), XDG_CONFIG_HOME=str(work / ".config"),
               XDG_CACHE_HOME=str(work / ".cache"), XDG_DATA_HOME=str(work / ".local/share"),
               XDG_STATE_HOME=str(work / ".local/state"))
    with tempfile.NamedTemporaryFile(mode="w", dir=work, suffix=".toml") as cfg:
        cfg.write("[general]\nshow_welcome = false\nupdates.check = false\n[sys.files]\n")
        for key, path in (("bootrom", system / "mcpx_1.0.bin"), ("flashrom", system / "Complex.bin"),
                          ("eeprom", work / "eeprom.bin")):
            cfg.write(f"{key}_path = {json.dumps(str(path), ensure_ascii=False)}\n")
        cfg.flush()
        return subprocess.run([exe.absolute(), "-config_path", cfg.name, "-full-screen", "-dvd_path",
                               "json:" + json.dumps(dvd), "-drive", drive], check=False, cwd=work, env=env).returncode


def run(exe: Path, rom: Path, profile: Path, work: Path, save_dir: Path) -> int:
    system = profile.absolute() / "system/xbox"
    work = work.resolve()
    save = save_dir.resolve(strict=True) / "xbox.delta"
    _check_inputs(system, rom, work, save)
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    if work.stat().st_dev != save.parent.stat().st_dev:
        raise ValueError("Atomic Xbox saves require work and save directories on the same filesystem")
    path = work / "xbox.raw"
    # Exclusive creation is also a crash guard. Never remove an old or possibly
    # dirty disk; it must be inspected and moved aside before another launch.
    with (system / "xbox_hdd.raw").open("rb") as base, path.open("x+b") as disk:
        try:
            original = os.fstat(base.fileno())
            header = _clone(base, disk, original.st_size)
            _restore(disk, save, header)
            _eeprom(system, work)
        except BaseException:
            _check_disk(disk)
            path.unlink()
            raise
        _check_disk(disk)
        status = _play(exe, rom, system, work, path)
        if status:
            return status
        _capture(base, disk, save, header, original)
        _check_disk(disk)
        path.unlink()
    return 0