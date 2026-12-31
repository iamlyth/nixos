"""Fetch missing BIOS files from the current ES-DE pairing, never from the ROM share."""
import hashlib
import http.client as http
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import xml.etree.ElementTree as ET
from contextlib import ExitStack, closing, contextmanager, suppress
from pathlib import Path
from urllib.parse import quote, urlsplit


class UnsafeFirmwarePath(ValueError):
    """The emulator could follow a link even if we skipped retrieval."""


class InvalidContent(RuntimeError):
    """A bad candidate, distinct from HTTP or connection failures."""


class RomM:
    def __init__(self, profile):
        # ES-DE writes XML siblings, not a document with a single root.
        path = profile / "ES-DE/settings/es_settings.xml"
        try:
            xml = path.read_text(encoding="utf-8-sig")
            root = ET.fromstring("<settings>" + re.sub(r"^\s*<\?xml[^>]*\?>", "", xml) + "</settings>")
            settings = {e.get("name"): e.get("value", "") for e in root.iter("string")}
            self.url = urlsplit(settings["RomMServerURL"])
            self.token = settings["RomMToken"]
            self.device_id = settings.get("RomMServerDeviceIdentifier", "")
            if (not self.token or not self.token.isprintable() or not self.url.hostname
                    or self.url.scheme not in ("https", "http") or self.url.username is not None
                    or self.url.query or self.url.fragment):
                raise ValueError
        except (KeyError, OSError, ValueError, ET.ParseError):
            raise ValueError("Pair this Retrobox profile with RomM to download firmware") from None

    @contextmanager
    def request(self, method, path, payload=None, *, timeout=12):
        # A single request to the paired origin. Never forward credentials to a redirect.
        connect = http.HTTPSConnection if self.url.scheme == "https" else http.HTTPConnection
        headers = {"Authorization": "Bearer " + self.token}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        with closing(connect(self.url.netloc, timeout=timeout)) as conn:
            conn.request(method, self.url.path.rstrip("/") + path,
                         body=json.dumps(payload).encode() if payload is not None else None,
                         headers=headers)
            with conn.getresponse() as response:
                yield response

    def get(self, path, limit):
        try:
            with self.request("GET", path) as response:
                if response.status != 200:
                    hint = "; check pairing and firmware.read" if response.status in (401, 403) else ""
                    raise RuntimeError(f"RomM firmware HTTP {response.status}{hint}")
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise InvalidContent("Oversized RomM firmware response")
                return data
        except (OSError, http.HTTPException, ValueError):
            raise ValueError("Cannot read firmware from the paired RomM server") from None

    def catalog(self, system):
        # RomM 5.5 includes FirmwareSchema entries directly on /api/platforms.
        platforms = json.loads(self.get("/api/platforms", 8 << 20))
        if system in _FLYCAST_BIOS:
            return _flycast_catalog(system, platforms)
        slugs = {"psx": ("psx", "ps"), "dreamcast": ("dc", "dreamcast")}.get(system, (system,))
        matches = [p for p in platforms if p.get("slug") in slugs or p.get("fs_slug") in slugs]
        if len(matches) != 1:
            raise ValueError(f"Expected one {system} platform in RomM")
        return _entries(matches[0])

    def download(self, entry):
        name = quote(entry["file_name"], safe="")
        size = entry["file_size_bytes"]
        data = self.get(f'/api/firmware/{entry["id"]}/content/{name}', size)
        hashes = _hashes(entry)
        if len(data) != size or not hashes or any(
                hashlib.new(h, data).hexdigest() != digest for h, digest in hashes.items()):
            raise InvalidContent("RomM firmware size or checksum mismatch; rescan the server copy")
        return data


def _flycast_catalog(system, platforms):
    # Some libraries group the board ZIPs under NAOMI or Dreamcast. Use the
    # most specific platform first, regardless of /api/platforms ordering.
    groups = (({system}, []), ({"naomi"}, []), ({"dc", "dreamcast"}, []))
    for platform in platforms:
        if not isinstance(platform, dict) or platform.get("missing_from_fs", False) is not False:
            continue
        names = {s.lower() for s in (platform.get("slug"), platform.get("fs_slug")) if isinstance(s, str)}
        for slugs, files in groups:
            if names & slugs:
                files.extend(_entries(platform))
                break

    def priority(entry):
        return (entry.get("is_verified") is not True, entry["id"])

    return [f for _, files in groups for f in sorted(files, key=priority)]


def _hashes(entry):
    hashes = {}
    for algorithm, length in (("sha1", 40), ("md5", 32)):
        digest = entry.get(algorithm + "_hash")
        if digest in (None, ""):
            continue
        if not isinstance(digest, str) or len(digest) != length or not re.fullmatch("[0-9a-fA-F]+", digest):
            return {}
        hashes[algorithm] = digest.lower()
    return hashes


def _entries(platform):
    rows = platform.get("firmware")
    if type(platform.get("id")) is not int or platform["id"] <= 0 or not isinstance(rows, list):
        return []
    return [f for f in rows if isinstance(f, dict) and type(f.get("platform_id")) is int
            and f["platform_id"] == platform["id"] and f.get("missing_from_fs") is False
            and type(f.get("id")) is int and f["id"] > 0 and type(f.get("file_size_bytes")) is int
            and isinstance(f.get("file_name"), str) and f["file_name"].isprintable()
            and not re.search(r"[/\\]", f["file_name"])]


@contextmanager
def _directory(profile, folder, *, create=False):
    # Pin each directory before using it as the parent of the next component.
    with ExitStack() as stack:
        fd = None
        for part in (profile, *folder.relative_to(profile).parts):
            if create and fd is not None:
                with suppress(FileExistsError):
                    os.mkdir(part, mode=0o700, dir_fd=fd)
            try:
                fd = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except NotADirectoryError:
                raise UnsafeFirmwarePath(f"Refusing symlink or non-directory in firmware path: {folder}") from None
            stack.callback(os.close, fd)
        yield fd


def _checked_size(directory, name):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        raise UnsafeFirmwarePath(f"Refusing symlink in firmware path: {name}")
    return info.st_size if stat.S_ISREG(info.st_mode) else None


# Never treat writable flash, Xbox disks or EEPROMs as downloadable BIOS files.
_FLYCAST_BIOS = {"naomi": "naomi.zip", "naomigd": "naomi.zip",
                 "naomi2": "naomi2.zip", "atomiswave": "awbios.zip"}
# Flycast's naomi_roms.cpp selects these BIOS sets by exact, case-sensitive driver name.
NAOMI_BIOS = {
    **dict.fromkeys(("hotd2", "hotd2e", "hotd2o", "hotd2p"), "hod2bios.zip"),
    **dict.fromkeys(("alpilot", "alpilotj"), "airlbios.zip"),
}
_REQUIRED = {
    "dreamcast": [("dc_boot.bin", ("dc_boot.bin", "boot.bin"), (2 << 20,))],
    "xbox": [("Complex.bin", ("complex.bin", "complex_4627.bin"), (262144, 524288, 1048576)),
             ("mcpx_1.0.bin", ("mcpx_1.0.bin",), (512,))],
}


def _local(profile, system, folder, required):
    # Check every candidate, including core aliases, even on a cache hit.
    try:
        with _directory(profile, folder) as directory:
            if system in ("ps2", "psx"):
                names = [n for n in os.listdir(directory) if n.lower().endswith(".bin")]
                if system == "psx":
                    aliases = ("ps1_rom.bin", "psx.bin", "psxbios.bin", "psx_bios.bin", "openbios.bin")
                    names = [n for n in names if n.lower().startswith(("scph", "psxonpsp")) or n.lower() in aliases]
            else:
                names = [item[0] for item in required]
            return {name: _checked_size(directory, name) for name in names}
    except FileNotFoundError:
        return {}  # Don't create directories until a verified image is available.


def _install(profile, target, data):
    with _directory(profile, target.parent, create=True) as directory:
        tmp = ".firmware-" + secrets.token_hex(16)
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            # Atomic publication without replacing a concurrent install.
            try:
                os.link(tmp, target.name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            except FileExistsError:
                _checked_size(directory, target.name)  # A symlink must also block optional launch.
                raise
        finally:
            os.unlink(tmp, dir_fd=directory)


def _ps2_priority(entry):
    name = entry["file_name"].lower()
    # Prefer verified dumps and common retail US revisions over early/debug images.
    preferred = name.startswith(("ps2-0220a-", "ps2-0200a-", "scph-70012", "scph-39001"))
    return (not entry["is_verified"], not preferred, name, entry["id"])


def _fetch(profile, system, folder, local, required):
    if system == "ps2":
        if any(size is not None for size in local.values()):
            return  # discs.py also checks for multiple local overrides.
        server = RomM(profile)
        choices = [f for f in server.catalog(system) if f["file_name"].lower().endswith(".bin")
                   and 4 << 20 <= f["file_size_bytes"] <= 8 << 20]
        reason = "No PS2 BIOS .bin in RomM (expected a 4–8 MiB dump)"
        for entry in sorted(choices, key=_ps2_priority):
            try:
                data = server.download(entry)
            except InvalidContent as error:
                reason = str(error)
                continue
            # PCSX2's BiosTools.cpp looks for the RESET and ROMVER directory entries.
            if b"RESET\0" not in data or b"ROMVER\0" not in data:
                reason = "RomM file does not look like a PS2 BIOS"
                continue
            _install(profile, folder / "romm.bin", data)
            return
        raise ValueError(reason)

    if system == "psx":
        names = ("scph5501.bin", "scph5500.bin", "scph5502.bin", "psxonpsp660.bin",
                 "scph101.bin", "scph7001.bin", "scph1001.bin")
        size = 512 << 10
        if any(name.lower() in names and length == size for name, length in local.items()):
            return
        occupied = {name.lower() for name in local}
        server = RomM(profile)
        files = server.catalog(system)
        for name in names:
            if name in occupied:
                continue  # An invalid manual file is still the user's to remove.
            for f in files:
                if f["file_name"].lower() == name and f["file_size_bytes"] == size:
                    _install(profile, folder / name, server.download(f))
                    return
        raise ValueError("No supported PSX BIOS in RomM with a free local filename")

    missing = [item for item in required if local.get(item[0]) is None]
    if not missing:
        return
    server = RomM(profile)
    files = server.catalog(system)
    for name, aliases, sizes in missing:
        choices = [f for f in files if f["file_name"].lower() in aliases and f["file_size_bytes"] in sizes]
        if not choices:
            raise ValueError(f"No compatible {name} in RomM")
        data = _flycast_zip(server, system, name, choices) if system in _FLYCAST_BIOS else server.download(choices[0])
        _install(profile, folder / name, data)


def _flycast_zip(server, system, name, choices):
    import romstore

    reason = f"No verifiable {name} in RomM"
    for entry in choices:
        if not _hashes(entry):
            continue
        try:
            data = server.download(entry)
        except InvalidContent as error:
            reason = str(error)
            continue  # Never retry HTTP or transport failures.
        reason = f"Invalid {name} ZIP in RomM"
        if not data.startswith(b"PK\x03\x04"):
            continue
        # Reuse the bounded arcade member and CRC checks without extracting files.
        with tempfile.TemporaryFile() as archive:
            archive.write(data)
            archive.flush()
            try:
                romstore._check_zip(archive.fileno(), system)
            except ValueError:
                continue
        return data
    raise ValueError(reason)


def ensure(profile, system, *, board=None):
    folders = {"psx": "", "dreamcast": "dc", "ps2": "ps2", "xbox": "xbox",
               **dict.fromkeys(_FLYCAST_BIOS, "dc")}
    if system not in folders:
        raise ValueError("Invalid firmware system")
    folder = profile / "system" / folders[system]
    required = _REQUIRED.get(system, ())
    if system in _FLYCAST_BIOS:
        name = NAOMI_BIOS.get(board, _FLYCAST_BIOS[system])
        required = [(name, (name,), range(1, (32 << 20) + 1))]
    local = _local(profile, system, folder, required)
    try:
        _fetch(profile, system, folder, local, required)
    except UnsafeFirmwarePath:
        raise
    except (ValueError, RuntimeError, OSError) as exc:
        raise ValueError(f"{system} firmware: {exc}. Local override: {folder}") from None
    except (TypeError, KeyError, AttributeError, RecursionError):
        raise ValueError("Invalid firmware catalog from RomM") from None
    finally:
        # Both a successful download and an HLE fallback may return to the emulator.
        _local(profile, system, folder, required)


def optional(profile, system):
    # These libretro cores can still play with high-level emulation (HLE).
    if system not in ("psx", "dreamcast"):
        raise ValueError("Use ES-DE to launch a Retrobox game")
    try:
        ensure(profile, system)
    except UnsafeFirmwarePath:
        raise
    except ValueError as error:
        print(f"Retrobox: {error}; continuing with core defaults", file=sys.stderr)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Use ES-DE to launch a Retrobox game")
    try:
        optional(Path.home(), sys.argv[1])
    except (ValueError, OSError) as error:
        sys.exit(f"Retrobox: {error}")
