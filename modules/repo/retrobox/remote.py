"""Poll RomM's install queue as the paired desktop, never as the Wolf profile."""
import fcntl
import http.client
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from firmware import RomM
from romstore import valid_gdrom
from runtime import CATALOG

# Only aliases from the pinned ES-DE RomMUtils::platformNameMatches.
ALIASES = {"psx": {"ps"}, "dreamcast": {"dc"}, "gc": {"ngc"}, "gamegear": {"gg"},
           "mastersystem": {"sms"}, "megadrive": {"genesis", "genesis-slash-megadrive"}}


class Rejected(ValueError):
    """Safe, user-visible reason for declining an install."""


def sanitized(name):
    # RomMLibrarySync::sanitizeForFileName, including separators in other records.
    return re.sub(r'[\\/:*?"<>|]', "_", name).strip().rstrip(". ")


def select(rom, job, config):
    slugs = {rom[key].lower() for key in ("platform_slug", "platform_fs_slug") if rom.get(key)}
    slug = (rom.get("platform_slug") or "").lower()
    if "arcade" in CATALOG.get(slug, {}):
        slugs = {slug}  # A RomM Arcade platform can itself live under roms/mame.
    matches = [s for s in config["systems"] if s in slugs or slugs.intersection(ALIASES.get(s, ()))]
    if len(matches) != 1:
        raise Rejected("Platform not enabled or ambiguous in Retrobox")
    system, = matches
    collection = config["collectionId"]
    if collection and not any(c["id"] == collection and c["is_smart"] is False
                              for c in rom["user_collections"]):
        raise Rejected("Game not in the selected Retrobox collection")
    files = rom["files"]
    if (type(rom["id"]) is not int or rom["id"] != job["rom_id"] or rom["missing_from_fs"] is not False
            or not isinstance(files, list) or len(files) not in (1, 2)):
        raise Rejected("Expected one game file or a NAOMI ZIP and CHD")
    for entry in files:
        if (type(entry["rom_id"]) is not int or entry["rom_id"] != rom["id"]
                or type(entry["id"]) is not int or entry["id"] <= 0
                or entry["missing_from_fs"] is not False or entry["category"] not in (None, "game")):
            raise Rejected("Queued file no longer matches the game; check the RomM scan")
        if type(entry["file_size_bytes"]) is not int or entry["file_size_bytes"] <= 0:
            raise Rejected("Expected a non-empty game file")
    ids = {f["id"] for f in files}
    if (len(ids) != len(files) or any(type(i) is not int for i in job["file_ids"])
            or sorted(ids) != sorted(job["file_ids"])):
        raise Rejected("Queued files changed; check the RomM scan")
    if sum(f["file_size_bytes"] for f in files) > 32 << 30:
        raise Rejected("Expected a game up to 32 GiB")
    if len(files) == 2:
        # A nested CHD doesn't count towards RomM's has_multiple_files flag.
        board, disc = sorted(files, key=lambda f: not f["file_name"].lower().endswith(".zip"))
        if board["is_top_level"] is not True or not valid_gdrom(system, board, disc):
            raise Rejected("Expected a NAOMI shortname ZIP and one GD-ROM CHD")
        return system, board["file_name"], (board, disc)
    entry, = files
    if (rom["has_simple_single_file"] is not True or rom["has_multiple_files"] is not False
            or entry["is_top_level"] is not True or entry["file_name"] != rom["fs_name"]):
        raise Rejected("Retrobox needs one flat, available game file")
    raw = entry["file_name"]
    # ES-DE leaves backticks and pipes unescaped and expands more variables after %ROM%.
    if not raw.isprintable() or re.search(r"[/\\`|]|%.*%", raw) or raw.strip().startswith("."):
        raise Rejected("Unsafe filename")
    # Link by ES-DE's sanitized filename, not the display title. Never unpack ZIPs.
    name = sanitized(raw)
    suffix = Path(raw).suffix[1:]
    if len(name.encode()) > 255 or not any(suffix in (ext, ext.upper()) for ext in CATALOG[system]["extensions"]):
        raise Rejected("Filename or format not supported by Retrobox")
    return system, name, entry


def require_unique_match(get, rom, name, collection):
    # ES-DE links by filename. Explicit rom_ids would bypass RomM's library filters.
    platform = rom["platform_id"]
    if type(platform) is not int or platform <= 0:
        raise Rejected("Invalid RomM platform")
    filters = "&with_provider_metadata=false&with_files=false&with_char_index=false"
    if collection is not None:
        filters += f"&collection_id={collection}"
    seen = set()
    matches = []
    total = None
    while total is None or len(seen) < total:
        path = f"/api/roms?platform_ids={platform}&limit=250&offset={len(seen)}{filters}"
        page = get(path)
        items = page["items"]
        if (type(page["total"]) is not int or total not in (None, page["total"])
                or page.get("offset", len(seen)) != len(seen) or not isinstance(items, list)
                or not items or len(seen) + len(items) > page["total"]):
            raise Rejected("Incomplete RomM library listing")
        total = page["total"]
        for item in items:
            identifier = item["id"]
            if type(identifier) is not int or identifier <= 0 or identifier in seen:
                raise Rejected("Invalid or repeated RomM library entry")
            seen.add(identifier)
            if sanitized(item["fs_name"]) == name:
                matches.append(identifier)
    if matches != [rom["id"]]:
        raise Rejected("Missing or ambiguous game filename in the RomM library")


class Cancelled(Exception):
    """The request disappeared from the active queue."""


class DesktopActive(Exception):
    """Defer the whole batch until the desktop exits."""


class Denied(RuntimeError):
    """The device cannot use this endpoint."""


@contextmanager
def desktop_idle(profile):
    # The desktop owns an exclusive .session lock; Wolf has its own independent one.
    with (profile / ".session").open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DesktopActive from None
        yield


def check_idle(profile):
    with desktop_idle(profile):
        pass  # Probe only; never hold this lock across a request.


@contextmanager
def content(client, entry):
    name = quote(entry["file_name"], safe="")
    path = f'/api/roms/{entry["id"]}/files/content/{name}'
    with client.request("GET", path, timeout=60) as response:
        if response.status != 200:
            raise RuntimeError(f"RomM download HTTP {response.status}")
        if (response.headers.get_content_type() in ("text/html", "application/json")
                or response.headers.get("Content-Encoding", "identity") != "identity"
                or response.length not in (None, entry["file_size_bytes"])):
            raise Rejected("Unexpected download response; check the game on RomM")
        yield response


def api(client, method, path, body=None):
    with client.request(method, path, body, timeout=30) as response:
        if response.status in (401, 403, 404):
            raise Denied(f"RomM HTTP {response.status}")
        if response.status != 200:
            raise RuntimeError(f"RomM HTTP {response.status}")
        data = response.read((8 << 20) + 1)
        if len(data) > 8 << 20:
            raise ValueError("Oversized RomM response")
        return json.loads(data)


def advertise(client, enabled):
    device = str(UUID(client.device_id))
    base = f"/api/devices/{device}"
    info = api(client, "GET", base)
    if info["id"] != device:
        raise ValueError("Unexpected RomM device")
    capabilities = info.get("capabilities") or {}
    if capabilities.get("remote_install", False) is not enabled:
        ack = api(client, "PUT", base, {"capabilities": {**capabilities, "remote_install": enabled}})
        if ack["id"] != device or ack["capabilities"]["remote_install"] is not enabled:
            raise RuntimeError("Device update rejected")


def withdraw(profile):
    try:
        advertise(RomM(profile), False)
    except (ValueError, OSError, RuntimeError, http.client.HTTPException, KeyError, TypeError, AttributeError):
        print("Retrobox: could not withdraw remote install support; check the device in RomM")


def poll(profile, config, store):
    client = RomM(profile)
    queue = f"/api/devices/{UUID(client.device_id)}/installs"
    try:
        # RomM 5.5.1 authorizes claims independently of the advertised flag.
        check_idle(profile)
        jobs = api(client, "POST", queue + "/claim")
        if not isinstance(jobs, list):
            raise TypeError("Invalid RomM claim response")
        check_idle(profile)
        advertise(client, True)
        for job in jobs:
            if job["status"] == "taken" and job["device_id"] == client.device_id:
                process(client, queue, job, profile, config, store)
    except DesktopActive:
        return False
    except (Denied, FileNotFoundError):
        advertise(client, False)
        raise
    return True


def process(client, queue, job, profile, config, store):
    request_id = str(UUID(job["id"]))
    try:
        result = {"status": install(client, queue, job, profile, config, store)}
    except Cancelled:
        return
    except Rejected as exc:
        result = {"status": "failed", "reason": str(exc)}
    except (KeyError, TypeError, ValueError, AttributeError):
        result = {"status": "failed", "reason": "Invalid ROM metadata or file verification failed"}
    except (OSError, http.client.HTTPException, RuntimeError):
        result = {"status": "failed", "reason": "Could not download or store the game"}
    check_idle(profile)
    ack = api(client, "PUT", queue + "/" + request_id, result)
    if ack["id"] != request_id or ack["status"] != result["status"]:
        raise RuntimeError("Unexpected RomM receipt")
    rom_id = job.get("rom_id")
    print(f"Retrobox: ROM {rom_id if type(rom_id) is int else 'invalid'}: {result['status']}")


def install(client, queue, job, profile, config, store):
    def get(path):
        check_idle(profile)
        return api(client, "GET", path)

    def check():
        try:
            current = RomM(profile)
        except ValueError:
            raise Cancelled from None
        if (current.url, current.device_id, current.token) != (client.url, client.device_id, client.token):
            raise Cancelled
        if job not in get(queue):
            raise Cancelled

    if type(job["rom_id"]) is not int or job["rom_id"] <= 0:
        raise Rejected("Invalid ROM id")
    rom = get(f'/api/roms/{job["rom_id"]}')
    system, name, entry = select(rom, job, config)
    # For a pair the visible library record is a folder, not the board ZIP.
    record = sanitized(rom["fs_name"]) if isinstance(entry, tuple) else name
    require_unique_match(get, rom, record, config["collectionId"])
    check()
    check_idle(profile)
    return store(Path(config["library"]), system, name, entry,
                 lambda item=entry: content(client, item), check, desktop_idle(profile))


def serve(profile, config, store, pause=time.sleep):
    previous = None
    while True:
        try:
            if poll(profile, config, store):
                state = "Desktop paired; remote installs enabled"
            else:
                state = "Desktop active; deferring remote installs"
        except (ValueError, FileNotFoundError):
            state = "Check desktop Retrobox pairing and RomM response; retrying"
        except (OSError, RuntimeError, http.client.HTTPException, KeyError, TypeError, AttributeError):
            # Do not log URLs, tokens, API response bodies or server filenames.
            state = "Check server connectivity, device permissions and install queue; retrying"
        if state != previous:
            print("Retrobox:", state)
            previous = state
        pause(30)


if __name__ == "__main__":
    import romstore

    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    if sys.argv[1:] == ["--withdraw"]:
        withdraw(data / "retrobox")
    else:
        serve(data / "retrobox", json.loads(Path(sys.argv[1]).read_text()), romstore.install)
