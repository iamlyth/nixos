"""Convert one materialized Retrobox game tree, never an emulator's live home."""
import io
import re
import shutil
import stat
import tempfile
import zipfile
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path

import romstore
import sigil
from native import CATALOG, LIMIT, MAX_FILES, checked
from snapshots import Unit, hashes

RAW = {"nes", "snes"}
GB = {"gb", "gbc", "gba"}
SEGA = {"megadrive", "gamegear", "mastersystem"}
SYSTEMS = RAW | GB | SEGA | {"ps2", "gc", "wii", "psp", "n64", "psx", "dreamcast"}
OPTIONS = {
    "dreamcast": {"reicast_per_content_vmus": "All VMUs"},
    "psx": {"pcsx_rearmed_memcard1": "libretro", "pcsx_rearmed_memcard2": "none"},
}


@contextmanager
def _errors():
    try:
        yield
    except sigil.SigilError as exc:
        raise ValueError(f"Sigil: {exc}") from exc


def _files(root):
    """No links, special files, ambiguous names, or suppressed scan errors."""
    paths = []
    total = 0

    def walk(folder):
        nonlocal total
        for path in folder.iterdir():
            name = path.relative_to(root)
            checked(str(name))
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                walk(path)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                paths.append(name)
                total += info.st_size
                if total > LIMIT or len(paths) > MAX_FILES:
                    raise ValueError("Save too large")
            else:
                raise ValueError("Unsafe save file")

    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid save root")
    walk(root)
    return paths


def _archive(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            files = archive.infolist()
            if (not files or len(files) > MAX_FILES or sum(f.file_size for f in files) > LIMIT
                    or len({f.filename.casefold() for f in files}) != len(files)):
                raise ValueError("Invalid save archive")
            for f in files:
                if (f.filename != f.orig_filename or f.flag_bits & 1
                        or stat.S_IFMT(f.external_attr >> 16) not in (0, stat.S_IFREG)):
                    raise ValueError("Unsafe save archive member")
            return {checked(f.filename) for f in files}
    except zipfile.BadZipFile as exc:
        raise ValueError("Bad save archive") from exc


@contextmanager
def _image(rom, system):
    if rom.suffix.lower() != ".zip":
        yield rom, None
        return
    # Sigil would inspect the largest member, which could be a README.
    # Only the validated cartridge bytes go to a generated temporary path.
    by_name = system in SEGA or system == "nes"
    with rom.open("rb") as src, (nullcontext() if by_name else tempfile.NamedTemporaryFile()) as image:
        member = romstore._check_zip(src.fileno(), system, cartridge=image)
        if image is not None:
            image.flush()
            rom = Path(image.name)
        yield rom, Path(checked(member)).stem


_ROMM_TAG = re.compile(r" \[\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d(?:-\d{3})?\]")


def _cart_label(stem, aliases):
    # RomM 5.5.1 sanitizes the whole filename, then replaces existing
    # datetime tags in its stem. Spaces immediately before .srm survive.
    stem = re.sub(r"[\\/:|]", "-", stem)
    stem = re.sub(r'[*?"<>\x00-\x1f\x7f]', "", stem).lstrip()
    # Each RomM upload strips one layer. Accept those exact intermediate
    # names from other clients, but send a name RomM cannot change again.
    while True:
        stripped = _ROMM_TAG.sub("", stem)
        if stripped == stem:
            break
        stem = stripped
        aliases.add(stem + ".srm")
    # reserve_version_name advances the second on collision; the tag
    # (including milliseconds) always occupies the same number of bytes.
    room = 255 - len(" [YYYY-MM-DD_HH-MM-SS-fff].srm")
    stem = stem.encode()[:room].decode(errors="ignore")
    if not stem.strip(". ") or not stem.isprintable():
        return None
    return stem + ".srm"


def _disc(rom, platform):
    # Nintendo CISO is a sparse disc, not PSP CSO. Sigil 2.3 would read
    # 'CISO' as the game ID. Its first mapped block holds the disc header
    # and normally the Wii ticket; never guess if the ticket isn't there.
    with rom.open("rb") as src:
        header = src.read(0x8000)
        if header[:4] == b"CISO":
            size = int.from_bytes(header[4:8], "little")
            if header[8:9] != b"\1" or not 0 < size <= 8 << 20:
                raise ValueError("Unsupported Dolphin CISO")
            header = src.read(size)
            if len(header) != size or header.startswith(b"CISO"):
                raise ValueError("Short Dolphin CISO")
            with tempfile.NamedTemporaryFile(suffix=".iso") as image:
                image.write(header)
                image.flush()
                return _disc(Path(image.name), platform)
    offset = 0x58 if header[:3] == b"RVZ" else 0
    if header[:4] == b"WBFS":
        offset = 1 << header[8] if len(header) > 8 and 9 <= header[8] <= 16 else 0
        with rom.open("rb") as src:
            src.seek(offset)
            header = src.read(32)
            offset = 0
    code = 28 if platform == "gc" else 24
    magic = "c2339f3d" if platform == "gc" else "5d1c9ea3"
    if header[offset + code:offset + code + 4].hex() != magic:
        raise ValueError("Wrong Dolphin disc platform")
    return sigil.extract(rom, platform, filename_fallback=False)


class Codec:
    def __init__(self, system: str, rom: Path):
        if (system not in SYSTEMS or rom.is_symlink() or not rom.is_file()
                or rom.suffix[1:].lower() not in CATALOG[system]["extensions"]):
            raise ValueError("Unsupported game for save conversion")
        self.system = system
        self.core = {"ps2": "pcsx2_standalone", "gc": "dolphin_standalone",
                     "wii": "dolphin_standalone"}.get(system) or CATALOG[system]["core"]
        self.rom = rom
        with _errors(), _image(rom, system) as (image, member_stem):
            if system in ("gc", "wii"):
                self.game = _disc(rom, system)
            elif system in SEGA or system == "nes":
                # These layouts use the content stem, not a cartridge ID.
                slug = "genesis" if system == "megadrive" else system
                self.game = sigil.SigilResult.persisted(slug, "", "", 0)
            else:
                self.game = sigil.extract(image, system, filename_fallback=False)
        key = self.game.save_id
        if system == "gc":
            region = {"E": "USA", "J": "JAP", "K": "JAP"}.get(key[-1], "EUR")
            self.folder = Path("GC", region, "Card A")
        elif system == "wii":
            if not re.fullmatch("0001000[04]/[a-f0-9]{8}", key):
                raise ValueError("Missing Wii disc ticket")
            self.folder = Path("Wii/title", key, "data")
        elif system == "psp":
            if not re.fullmatch("[A-Z]{4}[0-9]{5}", key):
                raise ValueError("Missing PSP save ID")
            self.folder = Path("PSP/SAVEDATA")
        else:
            self.folder = Path("memcards" if system == "ps2" else ".")
        self.sram = rom.stem + ".srm"
        self.rtc = rom.stem + ".rtc"
        # Argosy launches the extracted cartridge; RetroArch and local
        # backups keep using the archive stem. Change only the wire label.
        self.cart_label = self.sram
        self.cart_aliases = {self.sram}
        if system in RAW | GB | SEGA | {"n64", "psx"}:
            label = _cart_label(rom.stem, self.cart_aliases)
            if label:
                self.cart_aliases.add(label)
            if system in SEGA and member_stem:
                member = _cart_label(member_stem, self.cart_aliases)
                self.cart_aliases.add(member_stem + ".srm")
                # Keep the archive fallback for unsafe multipart names.
                if member:
                    self.cart_aliases.add(member)
                    if '"' not in member_stem and member_stem.isprintable():
                        label = member
            if not label and system in SEGA | {"n64", "gba"}:
                raise ValueError("Invalid cartridge save label")
            self.cart_label = label or self.sram

    def bind_server_name(self, filename):
        # ES-DE and the browser sanitize the same game name differently.
        # Only derive aliases from the file verified by snapshots.Client.
        if self.system in RAW | GB | SEGA | {"n64", "psx"}:
            # EmulatorJS uses RomM 5.5.1's compute_file_name_no_ext; keep
            # the single-suffix alias too for existing saves.
            browser = re.sub(r"\.(([a-z]+\.)*\w+)$", "", filename).strip()
            for stem in {Path(filename).stem.strip(), browser}:
                label = _cart_label(stem, self.cart_aliases)
                if label:
                    self.cart_aliases.add(label)

    def _check_card(self, card):
        # A new PCSX2 slot is erased, not formatted. A populated but
        # unmatched card must never be mistaken for the first launch.
        if (self.system == "ps2" and card.stat().st_size == 16384 * 528
                and card.read_bytes().count(255) == 16384 * 528):
            return
        listing = sigil.list_card(card)
        expected = "ps2" if self.system == "ps2" else "ps1-raw"
        if listing.format != expected or listing.corrupt_count:
            raise ValueError("Damaged or unsupported memory card")
        for entry in listing.entries:
            if entry.name in ("BADATA-SYSTEM", "BEDATA-SYSTEM", "BIDATA-SYSTEM", "BWNETCNF"):
                continue
            if entry.owner_id != self.game.title_id:
                raise ValueError("Unmatched game on memory card")

    def _check_files(self, view):
        files = _files(view)
        if self.system == "dreamcast":
            found = sigil.locate_saves(self.game, self.core, self.rom.name, save_root=view,
                                       options=OPTIONS[self.system])
            if ({m.path for m in found.members} != set(map(str, files))
                    or len({p.name[-6:] for p in files}) != len(files)):
                raise ValueError("Unexpected or ambiguous Flycast VMU")
            return files
        for path in files:
            if self.system in ("ps2", "psx"):
                if str(path) != ("Mcd001.ps2" if self.system == "ps2" else self.sram):
                    raise ValueError("Unexpected memory card")
                self._check_card(view / path)
            elif self.system == "gc":
                # Optional Dolphin card header; local only, never a GCI.
                if str(path) == "MC_SYSTEM_AREA" and (view / path).stat().st_size == 5 * 8192:
                    continue
                if len(path.parts) != 1 or not path.name.lower().endswith((".gci", ".gci.deleted")):
                    raise ValueError("Unexpected GameCube save file")
                with (view / path).open("rb") as src:
                    if src.read(4) != self.game.save_id.encode():
                        raise ValueError("Wrong GameCube save ID")
            elif self.system == "psp":
                if len(path.parts) < 2 or not path.parts[0].startswith(self.game.save_id):
                    raise ValueError("Wrong PSP save folder")
            elif self.system != "wii":
                size = (view / path).stat().st_size
                if str(path) == self.rtc:
                    if (self.system not in {"gb", "gbc"} or not self.game.has_rtc or size != 8
                            or Path(self.sram) not in files):
                        raise ValueError("Unsupported clock sidecar")
                elif str(path) != self.sram or not size:
                    raise ValueError("Unexpected cartridge save")
                elif self.system in GB and size not in (512, 2048, 8192, 32768, 65536, 131072):
                    raise ValueError("Invalid battery save size")
                elif self.system == "n64" and size != 0x48800:
                    raise ValueError("Invalid Mupen64Plus save size")
        return files

    @contextmanager
    def _stage(self, view):
        # Recreate the layout Sigil expects. Do not publish even to the
        # caller's disposable tree until the restored game reads back.
        with _errors(), tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / self.folder
            folder.mkdir(parents=True, exist_ok=True)
            for path in self._check_files(view):
                (folder / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(view / path, folder / path)
            yield root

    def _validate(self, unit):
        if (not unit.data or len(unit.data) > LIMIT or unit.data.startswith(b"RBX1 ")
                or unit.format not in ("neutral", "native") or not unit.name.isprintable()
                or unit.shape not in ("single", "multi") or "/" in checked(unit.name)
                or (unit.shape == "single" and unit.data.startswith(b"PK\x03\x04"))
                or not re.fullmatch(r"[0-9a-f]{32}", unit.identity)):
            raise ValueError("Invalid save unit")
        if unit.shape == "multi":
            members = _archive(unit.data)
            key = self.game.save_id
            if self.system == "wii":
                if not all(m.startswith(key.split("/")[1] + "/data/") for m in members):
                    raise ValueError("Wrong Wii save folder")
            elif self.system == "psp":
                if not all(m.startswith(key) and "/" in m for m in members):
                    raise ValueError("Wrong PSP save folder")
            elif self.system == "gc":
                if not all("/" not in m and m.endswith(".gci") for m in members):
                    raise ValueError("Invalid GCI archive")
            elif self.system == "dreamcast":
                if not all(re.fullmatch(r"vmu_[A-D][12]\.bin", m) for m in members):
                    raise ValueError("Invalid VMU archive")
            elif self.system in GB:
                if members != {"save.sram", "clock.rtc"} or not self.game.has_rtc:
                    raise ValueError("Invalid clock save archive")
            elif self.system == "n64":
                if not members <= {"eeprom", "sram", "flash", "pak1", "pak2", "pak3", "pak4"}:
                    raise ValueError("Invalid N64 archive")
            else:
                raise ValueError("Unexpected save archive")

    def _collect(self, root, state):
        if self.system in ("psp", "wii"):
            # Sigil stops listing after twelve levels. Don't sync a partial tree.
            visible = set(sigil.list_save_root(root, self.core))
            if any(str(path) not in visible for path in _files(root)):
                raise ValueError("Save tree extends beyond Sigil's scan")
        if self.system in RAW:
            # Sigil 2.3 only locates these. Both cores store the neutral
            # battery bytes directly; SNES clocks are not interchangeable.
            found = sigil.locate_saves(self.game, self.core, self.rom.name, save_root=root)
            if not found.members:
                return None, state
            if found.shape != "single" or found.members[0].path != self.sram:
                raise ValueError("Ambiguous battery save")
            digest = sigil.hash_saves(found, root).identity_hash
            unit = Unit("save.sram", (root / self.sram).read_bytes(), digest, "single")
            self._validate(unit)
            return unit, state
        result = sigil.collect(self.game, self.core, self.rom.name, root,
                               options=OPTIONS.get(self.system), state=state or None)
        if result.restore_again or result.other_ids or result.unowned or result.alternates:
            raise ValueError("Incomplete or ambiguous game saves")
        if not result.data:
            return None, result.state
        name = self.cart_label if self.system in SEGA else result.artifact
        # Match Argosy's SigilSaveHandler.pushName for GB family singles.
        if self.system in GB and result.shape == "single":
            name = "save.sram"
        unit = Unit(name, result.data, result.identity_hash,
                    "multi" if result.shape == "folder" else result.shape)
        self._validate(unit)
        return unit, result.state

    def collect(self, view: Path, state: bytes) -> tuple[Unit | None, bytes]:
        with self._stage(view) as root:
            unit, state = self._collect(root, state)
            # EmulatorJS reads the stored bytes without asking RomM to convert.
            # Keep Sigil's logical identity, but send the complete libretro
            # image (which Sigil also reads), not a ZIP or bus-order region.
            if unit and (self.system == "n64" or (self.system in GB and unit.shape == "multi")):
                data = (root / self.sram).read_bytes()
                if self.system in ("gb", "gbc"):
                    # Gambatte's clock stays in the local backup. A peer
                    # restoring SRAM alone keeps its own clock as well.
                    unit = Unit("save.sram", data, unit.identity, "single")
                else:
                    unit = Unit(self.cart_label, data, unit.identity, "single", "native")
                self._validate(unit)
            return unit, state

    def _check_label(self, unit, restored):
        if self.system == "n64" and unit.format == "native":
            if unit.shape != "single" or unit.name not in self.cart_aliases:
                raise ValueError("Unexpected native N64 image")
            return
        # Restoring RAM over a clock-bearing save keeps the existing clock.
        # Sigil then recollects two members, even for a single-file input.
        if (self.system in GB and unit.shape == "single" and restored.shape == "multi"
                and self.game.has_rtc and unit.name in self.cart_aliases | {"save.sram"}):
            return
        names = {restored.name}
        if self.system in RAW | GB | SEGA and restored.shape == "single":
            names.update(self.cart_aliases)
        elif self.system == "psx":
            # DuckStation per-title and per-serial cards, respectively.
            names.update(self.cart_aliases)
            names.update((self.rom.stem + "_1.mcd", self.game.title_id + "_1.mcd"))
        if unit.name not in names or restored.shape != unit.shape:
            raise ValueError("Save name or shape does not match the game")

    def _apply(self, root, unit, state):
        self._validate(unit)
        raw = self.system in RAW or (self.system == "n64" and unit.format == "native")
        if raw:
            # _check_files enforces the full Mupen image size before Sigil
            # recollects it. Preserve even unused paks byte-for-byte.
            (root / self.sram).write_bytes(unit.data)
        else:
            if self.system == "gba" and (unit.shape == "multi" or len(unit.data) == 131072):
                # Sigil embeds mGBA's clock only in an existing full-sized
                # libretro buffer. Stage that erased buffer on first restore.
                path = root / self.sram
                data = path.read_bytes() if path.exists() else b""
                path.write_bytes(data.ljust(131072, b"\xff"))
            result = sigil.restore(unit.data, self.game, self.core, self.rom.name, root,
                                   state=state or None, unit_name=unit.name, options=OPTIONS.get(self.system),
                                   overwrite_local=True)
            if result.hardcore_marker or result.other_ids or result.unowned:
                raise ValueError("Unexpected companion or hardcore save")
            state = result.state
        files = self._check_files(root / self.folder)
        restored, _ = self._collect(root, state)
        if not restored or (not raw and restored.identity != result.identity_hash):
            raise ValueError("Save did not survive conversion")
        self._check_label(unit, restored)
        # RomM's fallback identity may differ from Sigil's game-specific
        # identity. Derive both alternatives from the already verified data.
        if restored.identity != unit.identity:
            content, _, fallback = hashes(unit.data, unit.shape)
            if unit.identity not in (content, fallback):
                raise ValueError("Restored save identity mismatch")
        return restored.identity, files, state

    def normalize(self, unit: Unit) -> Unit:
        """Resolve RomM's fallback identity to Sigil's before comparing heads."""
        with _errors(), tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / self.folder).mkdir(parents=True, exist_ok=True)
            identity, _, _ = self._apply(root, unit, b"")
            return replace(unit, identity=identity)

    def restore(self, view: Path, unit: Unit, state: bytes) -> bytes:
        with self._stage(view) as root:
            _, files, state = self._apply(root, unit, state)
            for child in view.iterdir():
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            for path in files:
                (view / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / self.folder / path, view / path)
            return state
