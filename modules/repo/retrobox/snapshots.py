"""RomM 5.5 snapshot transport for one paired profile and one ROM version."""
import hashlib
import http.client as http
import io
import json
import os
import re
import stat
import zipfile
import zlib
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import romstore
from firmware import RomM
from native import CATALOG, LIMIT, MAX_FILES, checked
from remote import ALIASES, sanitized

_VERSION_TAG = re.compile(r" \[\d{4}-\d\d-\d\d[ _]\d\d-\d\d-\d\d(?:-\d+)?\](?=\.[^.]+$|$)")


@dataclass(frozen=True)
class Unit:
    name: str
    data: bytes
    identity: str
    shape: str
    format: str = "neutral"


@dataclass(frozen=True)
class Head:
    id: int
    unit: Unit | None


@contextmanager
def _response():
    try:
        yield
    except (http.HTTPException, OSError, UnicodeError):
        raise RuntimeError("Cannot communicate with the paired RomM server") from None
    except (KeyError, IndexError, TypeError, AttributeError, RecursionError):
        raise ValueError("Invalid RomM save sync response") from None


def _read(response, limit, *, created=False):
    if response.status != 200 and not (created and response.status == 201):
        raise RuntimeError(f"RomM save sync HTTP {response.status}")
    data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Oversized RomM response")
    return data


def _id(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Invalid RomM identifier")
    return value


def _md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _rom_hashes(chunks, record):
    # One bounded pass even for disc images. ra_hash is a game identifier,
    # not a file checksum; RomM may leave any of the file digests blank.
    expected = [(key, record[key]) for key in ("sha1_hash", "md5_hash", "crc_hash")
                if record.get(key) not in (None, "")]
    digests = {key: hashlib.new(key.removesuffix("_hash"), usedforsecurity=False)
               for key, _ in expected if key != "crc_hash"}
    local = hashlib.sha256()
    crc = 0 if any(key == "crc_hash" for key, _ in expected) else None
    for chunk in chunks:
        local.update(chunk)
        for digest in digests.values():
            digest.update(chunk)
        if crc is not None:
            crc = zlib.crc32(chunk, crc)
    actual = {key: digest.hexdigest() for key, digest in digests.items()}
    if crc is not None:
        actual["crc_hash"] = f"{crc:08x}"
    return local.hexdigest(), all(isinstance(value, str) and value.lower() == actual[key] for key, value in expected)


def _scanned_members(stream, system, members):
    # RomM can include companion files or exclude them from the ROM scan.
    # Hash the reported set in path order, but always require the actual game.
    game = romstore._check_zip(stream.fileno(), system)
    with zipfile.ZipFile(stream) as archive:
        if not members:
            members = [{"name": game, "size": archive.getinfo(game).file_size}]
        if not isinstance(members, list) or len(members) > 64:
            raise ValueError("Unexpected RomM cartridge archive")
        by_name = {m["name"]: m for m in members if isinstance(m, dict) and isinstance(m.get("name"), str)}
        if len(by_name) != len(members) or game not in by_name:
            raise ValueError("Unexpected RomM cartridge list")
        for name in sorted(by_name):
            member = by_name[name]
            if name not in archive.namelist() or name.endswith("/") or member.get("size") != archive.getinfo(name).file_size:
                raise ValueError("Unexpected RomM cartridge member")
            # The installer bounds the entire uncompressed cartridge ZIP at 64 MiB.
            data = archive.read(name)
            if not _rom_hashes((data,), member)[1]:
                raise ValueError("RomM archive member checksum mismatch")
            yield data


class RomGuard:
    def __init__(self, path: Path):
        self.path = path
        self.identity = self._identity(path.lstat())

    @staticmethod
    def _identity(info):
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Expected a regular ROM file")
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def check(self):
        if self._identity(self.path.lstat()) != self.identity:
            raise ValueError("Local ROM changed during save sync or play")

    @contextmanager
    def open(self):
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if self._identity(os.fstat(fd)) != self.identity:
                raise ValueError("Local ROM changed before opening")
            yield stream


def _rom_digest(guard, entry, system):
    with guard.open() as stream:
        # RomM 5.5.1 stores the combined CHD v5 disc SHA-1 separately from
        # sha1_hash, which still covers the complete compressed file.
        disc = entry.get("chd_sha1_hash")
        if disc not in (None, ""):
            header = stream.read(104)
            if (len(header) != 104 or header[:8] != b"MComprHD" or int.from_bytes(header[12:16], "big") != 5
                    or not isinstance(disc, str) or header[84:104].hex() != disc.lower()):
                raise ValueError("Local CHD does not match the linked RomM version")
            stream.seek(0)
        local, matches = _rom_hashes(iter(lambda: stream.read(1 << 20), b""), entry)
        if stream.tell() != entry["file_size_bytes"]:
            raise ValueError("Local ROM size changed")
        members = entry.get("archive_members") or []
        if guard.path.suffix.lower() == ".zip" and (members or not matches):
            try:
                _, matches = _rom_hashes(_scanned_members(stream, system, members), entry)
            except (zipfile.BadZipFile, EOFError, RuntimeError, zlib.error):
                raise ValueError("Damaged ROM archive") from None
        if not matches:
            raise ValueError("Local ROM checksum does not match the linked RomM version")
        return local


def hashes(data, shape):
    # RomM hashes ZIP members, not their compressed representation. This is
    # independent of Sigil's identity (which can omit clocks and scratch RAM).
    if shape == "single":
        digest = _md5(data)
        return digest, "SINGLE", digest
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            files = [f for f in archive.infolist() if not f.is_dir()]
            if (not files or len(archive.infolist()) > MAX_FILES or sum(f.file_size for f in files) > LIMIT
                    or len({f.filename for f in files}) != len(files)):
                raise ValueError("Invalid RomM save archive")
            rows = []
            for f in sorted(files, key=lambda f: f.filename):
                if (checked(f.filename) != f.orig_filename or f.flag_bits & 1
                        or stat.S_IFMT(f.external_attr >> 16) not in (0, stat.S_IFREG)):
                    raise ValueError("Unsafe RomM save archive member")
                rows.append(f"{f.filename}:{_md5(archive.read(f))}")
            wire_shape = "FOLDER" if any("/" in f.filename for f in files) else "MULTI"
            # RomM 5.5.1 zip_identity_hash ignores clocks and, when just
            # one file remains, uses its digest without the member name.
            progress = [row for row in rows if not row.rsplit(":", 1)[0].endswith(".rtc")]
            identity = (progress[0].rsplit(":", 1)[1] if len(progress) == 1
                        else _md5("\n".join(progress).encode()))
            return _md5("\n".join(rows).encode()), wire_shape, identity
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, zlib.error):
        raise ValueError("Damaged RomM save archive") from None


def _content(data, shape):
    digest, wire_shape, _ = hashes(data, shape)
    return digest, wire_shape


def _validate(unit):
    if (not unit.name or not unit.name.isprintable() or unit.name in (".", "..")
            or re.search(r'[/\\"]', unit.name) or len(unit.name.encode()) > 255
            or unit.shape not in ("single", "multi") or unit.format not in ("neutral", "native")
            or not re.fullmatch("[a-f0-9]{32}", unit.identity) or not 0 < len(unit.data) <= LIMIT):
        raise ValueError("Invalid or unsupported RomM save unit")


def _observation(cid, current):
    # Exclude mutable activity metadata such as held_by and pin_count.
    return cid, None if current is None else (current["id"], current["save"], current["states"])


class Client:
    def __init__(self, profile: Path, system: str, rom_id: int, rom: Path, core: str, *, guard=None):
        self.guard = guard or RomGuard(rom)
        if self.guard.path != rom:
            raise ValueError("Unexpected ROM path")
        self.server = RomM(profile)
        self.system = system
        self.rom_id = _id(rom_id)
        self.core = core
        self._channel = None
        self._observed = None
        self.normalize: Callable[[Unit], Unit] = lambda unit: unit
        if not self.server.device_id or not self.server.device_id.isprintable():
            raise ValueError("Pair this profile with a RomM device before syncing saves")
        self.device = quote(self.server.device_id, safe="")
        with _response():
            self.user = _id(self._get("/api/users/me")["id"])
            game = self._get(f"/api/roms/{rom_id}")
            self.file_id = _id(game["channel_file_id"])
            slugs = {game[k].lower() for k in ("platform_slug", "platform_fs_slug") if game[k]}
            matches = [s for s in CATALOG if s in slugs or slugs.intersection(ALIASES.get(s, ()))]
            files = game["files"]
            if (matches != [system] or _id(game["id"]) != rom_id or game["missing_from_fs"] is not False
                    or game["has_simple_single_file"] is not True or game["has_multiple_files"] is not False
                    or not isinstance(files, list) or len(files) != 1):
                raise ValueError("Expected one linked RomM game file on this platform")
            entry = files[0]
            if (_id(entry["id"]) != self.file_id or _id(entry["rom_id"]) != rom_id
                    or entry["missing_from_fs"] is not False or entry["category"] not in (None, "game")
                    or entry["is_top_level"] is not True or entry["file_name"] != game["fs_name"]
                    or sanitized(entry["file_name"]) != rom.name or not rom.is_file() or rom.is_symlink()
                    or _id(entry["file_size_bytes"]) != rom.stat().st_size):
                raise ValueError("Local game does not match the linked RomM version")
        key = (self.server.url.geturl().rstrip("/"), self.user, system, rom_id, self.file_id,
               entry["file_name"], entry["file_size_bytes"], _rom_digest(self.guard, entry, system))
        self.guard.check()
        self.file_name = entry["file_name"]
        self.scope = hashlib.sha256(json.dumps(key).encode()).hexdigest()

    def _get(self, path):
        with self.server.request("GET", path, timeout=30) as response:
            return json.loads(_read(response, 8 << 20))

    def _post(self, manifest, unit):
        # RomM.request supports JSON only. Send multipart to the same fixed
        # origin, with no redirect handling and no server-supplied path.
        boundary = uuid4().hex
        body = b"".join((
            f'--{boundary}\r\nContent-Disposition: form-data; name="manifest"\r\n'
            'Content-Type: application/json\r\n\r\n'.encode(), json.dumps(manifest).encode(),
            f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="save"; filename="{unit.name}"\r\n'
            'Content-Type: application/octet-stream\r\n\r\n'.encode(), unit.data,
            f"\r\n--{boundary}--\r\n".encode(),
        ))
        url = self.server.url
        connect = http.HTTPSConnection if url.scheme == "https" else http.HTTPConnection
        headers = {"Authorization": "Bearer " + self.server.token,
                   "Content-Type": "multipart/form-data; boundary=" + boundary}
        with closing(connect(url.netloc, timeout=60)) as conn:
            self.guard.check()
            conn.request("POST", url.path.rstrip("/") + f"/api/snapshots?device_id={self.device}", body, headers)
            with conn.getresponse() as response:
                return json.loads(_read(response, 8 << 20, created=True))

    def _download(self, save, shape="single"):
        # Never trust a download_path or follow redirects with the pairing token.
        path = f"/api/saves/{_id(save['id'])}/content?optimistic=false"
        size = _id(save["file_size_bytes"])
        if size > LIMIT:
            raise ValueError("Oversized RomM save")
        with self.server.request("GET", path, timeout=60) as response:
            data = _read(response, size)
        if len(data) != size or _content(data, shape)[0] != save["content_hash"]:
            raise ValueError("RomM save size or content hash mismatch")
        return data

    def _current(self):
        channels = self._get(f"/api/channels?rom_file_id={self.file_id}&device_id={self.device}")
        if not isinstance(channels, list) or any(c["is_own"] is not True for c in channels):
            raise ValueError("Invalid RomM channel list")
        matches = [c for c in channels if c["label"].strip().lower() == "default"]
        if not matches:
            return None, None
        if len(matches) != 1:
            raise ValueError("Ambiguous RomM default channel")
        channel = matches[0]
        cid = str(UUID(channel["id"]))
        if (_id(channel["rom_id"]) != self.rom_id or _id(channel["rom_file_id"]) != self.file_id
                or channel["is_hardcore"] is not False or channel["is_public"] is not False):
            raise ValueError("Expected a private casual channel for this RomM game file")
        current = channel["current"]
        if current is not None and (current["channel_id"] != cid or current["kind"] != "channel"
                or _id(current["rom_id"]) != self.rom_id or current["is_hardcore"] is not False
                or not isinstance(current["states"], dict)):
            raise ValueError("Unexpected RomM snapshot")
        if current is not None:
            # Unhashed states may be omitted by the server when resolving the parent.
            for slots in current["states"].values():
                for state in slots.values():
                    _id(state["id"])
                    if not re.fullmatch("[a-f0-9]{32}", state["content_hash"]):
                        raise ValueError("Unverifiable RomM state bank")
        if channel["current_snapshot_id"] != (_id(current["id"]) if current is not None else None):
            raise ValueError("Inconsistent RomM channel head")
        return cid, current

    def _head(self, current) -> Head:
        if current is None:
            return Head(0, None)
        save = current["save"]
        unit = None
        if save is not None:
            if save["format"] == "native" and (save["core"] or save["emulator"]) != self.core:
                raise ValueError("Native RomM save belongs to another emulator")
            # Argosy and RomM distinguish flat ZIPs from folder ZIPs on the wire.
            shape = {"SINGLE": "single", "MULTI": "multi", "FOLDER": "multi"}[save["shape"]]
            name = _VERSION_TAG.sub("", save["file_name"])
            unit = Unit(name, self._download(save, shape), save["identity_hash"], shape, save["format"])
            _validate(unit)
            # The server may identify a whole card by its raw MD5. Compare
            # logical progress only after verifying the bytes on the wire.
            unit = self.normalize(unit)
        return Head(_id(current["id"]), unit)

    def head(self) -> Head:
        with _response():
            cid, current = self._current()
            result = self._head(current)
            self._channel = cid
            self._observed = _observation(cid, current)
            return result

    def push(self, base: Head, unit: Unit) -> Head:
        with _response():
            _validate(unit)
            cid, current = self._current()
            if (self._channel is not None and cid != self._channel) or self._head(current) != base:
                raise RuntimeError("RomM snapshot changed before upload")
            states = current["states"] if current else {}
            content_hash, wire_shape = _content(unit.data, unit.shape)
            # Omit states entirely: RomM inherits every parent bank, including
            # Argosy slots we cannot interpret. Explicit null fences empty heads.
            manifest = {
                "rom_file_id": self.file_id,
                "channel_id": cid or str(uuid5(NAMESPACE_URL, "retrobox/default/" + self.scope)),
                "expected_current_id": base.id or None,
                "parent_snapshot_id": base.id or None,
                "is_hardcore": False,
                "emulator": {"pcsx2-qt": "pcsx2", "dolphin-emu": "dolphin", "xemu": "xemu"}.get(
                    CATALOG[self.system].get("native", "retroarch"), "retroarch"),
                "core": self.core,
                "save": {"hash": content_hash, "shape": wire_shape, "format": unit.format},
            }
            if cid is None:
                manifest["label"] = "default"
            self.guard.check()
            written = self._post(manifest, unit)
            channel, after = self._current()
            result = self._head(after)
            if (result.id != _id(written["id"]) or channel != manifest["channel_id"]
                    or written["channel_id"] != channel or written["kind"] != "channel"
                    or (result.id != base.id and after["parent_snapshot_id"] != (base.id or None))
                    or after["states"] != states or result.unit is None
                    or result.unit.name != unit.name or result.unit.identity != unit.identity
                    or result.unit.shape != unit.shape
                    or result.unit.format != unit.format or after["save"]["content_hash"] != content_hash):
                raise RuntimeError("Could not verify uploaded RomM snapshot")
            self._channel = channel
            return result

    def _migration(self, slot, emulator):
        # Fence even an empty slot lookup: returning None for a newly arrived
        # save would let the caller record a stale base and start a blank game.
        cid, current = self._current()
        observed = _observation(cid, current)
        if self._observed is not None and observed != self._observed:
            raise RuntimeError("RomM snapshot changed before legacy lookup; retry")
        if current is not None and current["save"] is not None:
            return None
        data = self._slot(slot, emulator)
        if _observation(*self._current()) != observed:
            raise RuntimeError("RomM snapshot changed during legacy lookup; retry")
        return data

    def _slot(self, slot, emulator):
        rows = self._get(f"/api/saves?rom_id={self.rom_id}&slot={slot}")
        if not isinstance(rows, list):
            raise TypeError
        versions = {}
        for row in rows:
            if (_id(row["rom_id"]) != self.rom_id or _id(row["user_id"]) != self.user
                    or row["slot"] != slot or row["id"] in versions):
                raise ValueError("Unexpected RomM legacy save")
            if row["emulator"] != emulator:
                continue
            # The old ES-DE provider sent its own name as both emulator and core.
            if row.get("core") not in (None, emulator):
                raise ValueError("Incompatible RomM legacy save core")
            try:
                when = datetime.fromisoformat(row["updated_at"])
                if when.tzinfo is None:
                    raise ValueError
            except ValueError:
                raise ValueError("Invalid RomM legacy save timestamp") from None
            versions[_id(row["id"])] = (when, row)
        if not versions:
            return None
        # /saves is unordered; match RomM's (updated_at, id) slot ordering.
        latest = max(versions, key=lambda i: (versions[i][0], i))
        row = versions[latest][1]
        if row["missing_from_fs"] is not False:
            raise ValueError("Latest RomM legacy save is missing")
        return self._download(row)

    def legacy(self) -> bytes | None:
        with _response():
            data = self._migration("retrobox-v1", f"retrobox-{self.system}-v1")
            if data is not None and not data.startswith(f"RBX1 {self.system} {self.rom_id}\n".encode()):
                raise ValueError("Legacy Retrobox save does not match this game")
            return data

    def autosave(self) -> bytes | None:
        with _response():
            if "native" in CATALOG[self.system]:
                return None
            return self._migration("autosave", self.core)
