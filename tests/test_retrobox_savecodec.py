"""Original synthetic images, exercised with the real argosy-sigil binding."""
import hashlib
import io
import struct
import sys
import tempfile
import unittest
import zipfile
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

BOX = Path(__file__).resolve().parents[1] / "modules/repo/retrobox"


def iso(name, data):
    # Minimal ISO9660: PVD, one root directory sector, one file.
    image = bytearray(19 * 2048)
    struct.pack_into("6s", image, 16 * 2048, b"\1CD001")
    struct.pack_into("<I4xI", image, 16 * 2048 + 158, 17, 2048)
    struct.pack_into("<BxI4xI18xB", image, 17 * 2048, 33 + len(name), 18, len(data), len(name))
    image[17 * 2048 + 33:17 * 2048 + 33 + len(name)] = name
    image[18 * 2048:18 * 2048 + len(data)] = data
    return image


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


@unittest.skipUnless(find_spec("sigil"), "needs argosy-sigil 2.3.0")
class SaveCodec(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(BOX), *sys.path]))
        import savecodec
        import sigil
        self.sigil = sigil
        self.Codec = savecodec.Codec
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.view = self.root / "desktop"
        self.other = self.root / "wolf"
        self.view.mkdir()
        self.other.mkdir()

    def codec(self, system, ext, image):
        rom = self.root / f"Game.{ext}"
        rom.write_bytes(image)
        return self.Codec(system, rom)

    def roundtrip(self, codec):
        before, state = codec.collect(self.view, b"")
        self.assertIsNotNone(before)
        from snapshots import _content
        wire = replace(before, identity=_content(before.data, before.shape)[0])
        self.assertEqual(codec.normalize(wire).identity, before.identity)
        self.assertFalse(before.data.startswith(b"RBX1 "))
        self.assertEqual(codec.collect(self.view, state)[0].identity, before.identity)
        restored = codec.restore(self.other, before, b"")
        after, _ = codec.collect(self.other, restored)
        self.assertEqual(after.identity, before.identity)
        return before

    def ps2_card(self, serial="SLUS-99999"):
        # Argosy can run against a folder card; Retrobox uses a file card.
        root = self.root / "android"
        folder = root / "memcards/Mcd001.ps2" / f"BA{serial}TEST"
        put(folder / "data.bin", b"save marker")
        game = self.sigil.result_from_id("ps2", serial)
        return self.sigil.collect(game, "pcsx2_standalone", "Game.iso", root).data

    def test_ps2_from_android_folder_card_to_both_pcsx2_profiles(self):
        codec = self.codec("ps2", "iso", iso(b"SYSTEM.CNF", b"BOOT2 = cdrom0:\\SLUS_999.99;1\r\n"))
        self.assertEqual(codec.core, "pcsx2_standalone")
        self.assertIsNone(codec.collect(self.view, b"")[0])
        (self.view / "Mcd001.ps2").write_bytes(self.ps2_card())
        unit = self.roundtrip(codec)
        self.assertEqual((unit.name, unit.shape), ("Game.ps2", "single"))
        self.assertIn(b"save marker", (self.other / "Mcd001.ps2").read_bytes())
        self.assertEqual(len(unit.data), 16384 * 528)

    def test_blank_ps2_card_is_absent_but_an_unmatched_card_is_not(self):
        codec = self.codec("ps2", "iso", iso(b"SYSTEM.CNF", b"BOOT2 = cdrom0:\\SLUS_999.99;1\r\n"))
        card = self.view / "Mcd001.ps2"
        card.write_bytes(b"\xff" * (528 * 16384))
        self.assertIsNone(codec.collect(self.view, b"")[0])
        card.write_bytes(self.ps2_card("SLUS-55555"))
        with self.assertRaises(ValueError):
            codec.collect(self.view, b"")

    def test_ps2_rejects_foreign_or_mislabeled_units_without_writing(self):
        codec = self.codec("ps2", "iso", iso(b"SYSTEM.CNF", b"BOOT2 = cdrom0:\\SLUS_999.99;1\r\n"))
        put(self.view / "Mcd001.ps2", self.ps2_card())
        unit, _ = codec.collect(self.view, b"")
        for bad in (replace(unit, name="../Game.ps2"), replace(unit, name="Game.gci"),
                    replace(unit, shape="multi"), replace(unit, data=self.ps2_card("SLUS-55555")),
                    replace(unit, identity="0" * 32)):
            with self.subTest(name=bad.name), self.assertRaises(ValueError):
                codec.restore(self.other, bad, b"")
            self.assertEqual(list(self.other.iterdir()), [])

    def test_no_filename_fallback_or_unknown_system(self):
        for system in ("ps2", "arcade", "xbox"):
            with self.subTest(system=system), self.assertRaises(ValueError):
                rom = self.root / "Game [SLUS-99999].iso"
                rom.write_bytes(bytes(65536))
                self.Codec(system, rom).collect(self.view, b"")

    def test_disc_psp_single_file_romm_identity(self):
        codec = self.codec("psp", "iso", iso(b"UMD_DATA.BIN", b"ULUS-99999|"))
        put(self.view / "ULUS99999DATA/save.dat", b"progress")
        unit = self.roundtrip(codec)
        digest = hashlib.md5(b"progress", usedforsecurity=False).hexdigest()
        self.assertEqual(codec.normalize(replace(unit, identity=digest)), unit)
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            codec.normalize(replace(unit, identity="0" * 32))
        # With more than one non-clock member, that same digest is invalid.
        put(self.view / "ULUS99999DATA/other.dat", b"other")
        other, _ = codec.collect(self.view, b"")
        assert other is not None
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            codec.normalize(replace(other, identity=digest))

    def test_disc_psp_multiple_slots_and_empty_files(self):
        codec = self.codec("psp", "iso", iso(b"UMD_DATA.BIN", b"ULUS-99999|"))
        put(self.view / "ULUS99999DATA/save.dat", b"progress")
        put(self.view / "ULUS99999SLOT/marker", b"")
        put(self.other / "ULUS99999OLD/a", b"stale slot")
        unit = self.roundtrip(codec)
        self.assertEqual(unit.name, "ULUS99999.zip")
        self.assertEqual((self.other / "ULUS99999SLOT/marker").read_bytes(), b"")
        self.assertFalse((self.other / "ULUS99999OLD").exists())
        put(self.view / "ULUS12345SLOT/oops", b"foreign")
        with self.assertRaises(ValueError):
            codec.collect(self.view, b"")

    def test_disc_wii_ticket_category_and_zip_root(self):
        image = bytearray(0x60000)
        image[:6] = b"RZZE01"
        struct.pack_into(">I", image, 0x18, 0x5d1c9ea3)
        struct.pack_into(">II", image, 0x40000, 1, 0x40020 >> 2)
        struct.pack_into(">II", image, 0x40020, 0x50000 >> 2, 0)
        struct.pack_into(">I4s", image, 0x501dc, 0x10004, b"RZZE")
        codec = self.codec("wii", "iso", image)
        put(self.view / "dir/save.dat", b"slot")
        unit = self.roundtrip(codec)
        self.assertEqual(unit.name, "525a5a45.zip")
        digest = hashlib.md5(b"slot", usedforsecurity=False).hexdigest()
        self.assertEqual(codec.normalize(replace(unit, identity=digest)), unit)
        with zipfile.ZipFile(io.BytesIO(unit.data)) as archive:
            self.assertEqual(archive.namelist(), ["525a5a45/data/dir/save.dat"])
        self.assertEqual((self.other / "dir/save.dat").read_bytes(), b"slot")
        with self.assertRaises(ValueError):
            self.codec("wii", "iso", image[:0x40000]).collect(self.view, b"")

    def test_disc_gamecube_ciso_single_and_multi_gci(self):
        image = bytearray(0x8000 + 0x200000)
        struct.pack_into("<4sIB", image, 0, b"CISO", 0x200000, 1)
        struct.pack_into(">6s22xI", image, 0x8000, b"GZZE01", 0xc2339f3d)
        codec = self.codec("gc", "ciso", image)
        put(self.view / "MC_SYSTEM_AREA", b"a" * (5 * 8192))
        put(self.other / "MC_SYSTEM_AREA", b"b" * (5 * 8192))
        self.assertIsNone(codec.collect(self.view, b"")[0])
        for name, shape in (("one", "single"), ("two", "multi")):
            gci = bytearray(64 + 8192)
            struct.pack_into(">6s2x32s16xH", gci, 0, b"GZZE01", name.encode(), 1)
            put(self.view / f"01-GZZE-{name}.gci", gci)
            unit = self.roundtrip(codec)
            self.assertEqual(unit.shape, shape)
            self.assertEqual((self.other / "MC_SYSTEM_AREA").read_bytes(), b"b" * (5 * 8192))
            self.assertEqual((self.other / f"01-GZZE-{name}.gci").read_bytes()[64:], gci[64:])
        gci[:4] = b"GXXE"
        put(self.view / "01-GZZE-two.gci", gci)
        with self.assertRaises(ValueError):
            codec.collect(self.view, b"")

    def test_disc_no_links_or_traversal_within_save_archives(self):
        codec = self.codec("psp", "iso", iso(b"UMD_DATA.BIN", b"ULUS-99999|"))
        put(self.view / "ULUS99999DATA/save.dat", b"progress")
        unit, _ = codec.collect(self.view, b"")
        (self.view / "ULUS99999DATA/unsafe").symlink_to(self.other)
        with self.assertRaises(ValueError):
            codec.collect(self.view, b"")
        for path in ("../bad", "/absolute", "ULUS22222/data", "ULUS99999DATA/../foo", "ULUS99999DATA/a\\b"):
            payload = io.BytesIO()
            with zipfile.ZipFile(payload, "w") as out:
                out.writestr("ULUS99999DATA/save.dat", b"progress")
                out.writestr(path, b"refuse")
            with self.subTest(path=path), self.assertRaises(ValueError):
                codec.restore(self.other, replace(unit, data=payload.getvalue()), b"")
            self.assertFalse(list(self.other.iterdir()))

    def test_cart_sega_and_nintendo_raw_sram(self):
        # Sigil has locate/hash but no collect/restore for NES and SNES.
        for system, ext in (("megadrive", "md"), ("gamegear", "gg"), ("mastersystem", "sms"),
                            ("nes", "nes"), ("snes", "sfc"), ("gb", "gb"), ("gbc", "gbc")):
            with self.subTest(system=system):
                image = bytearray(32768)
                image[0x100:0x104] = b"SEGA"
                image[0x14d] = (-sum(image[0x134:0x14d]) - 25) & 255
                image[0x7fdc:0x7fde] = b"\xff\xff"
                codec = self.codec(system, ext, image)
                data = b"save" * 2048
                put(self.view / "Game.srm", data)
                unit = self.roundtrip(codec)
                self.assertEqual(unit.data, data)
                self.assertEqual((self.other / "Game.srm").read_bytes(), data)
                self.assertEqual(unit.name, "Game.srm" if system in ("megadrive", "gamegear", "mastersystem")
                                 else "save.sram")

    def test_cart_sega_zip_uses_member_on_android_and_archive_in_backups(self):
        import native
        from snapshots import Unit

        rom = self.root / "Outer.zip"
        for system, ext in (("megadrive", "md"), ("gamegear", "gg"), ("mastersystem", "sms")):
            with self.subTest(system=system):
                with zipfile.ZipFile(rom, "w") as archive:
                    archive.writestr(f"folder/Inner.{ext}", bytes(32768))
                codec = self.Codec(system, rom)
                android = self.root / system / "android"
                put(android / "Inner.srm", b"save" * 2048)
                result = self.sigil.collect(codec.game, codec.core, f"Inner.{ext}", android)
                assert result.data is not None
                unit = Unit(result.artifact, result.data, result.identity_hash, result.shape)
                self.assertEqual(unit.name, "Inner.srm")
                self.assertEqual(codec.normalize(unit), unit)
                codec.restore(self.view, unit, b"")
                self.assertEqual(list(self.view.iterdir()), [self.view / "Outer.srm"])
                self.assertEqual((self.view / "Outer.srm").read_bytes(), unit.data)
                self.assertEqual(self.roundtrip(codec), unit)

                # A preexisting upload and a sealed desktop backup both use the ZIP stem.
                codec.restore(self.other, replace(unit, name="Outer.srm"), b"")
                root = self.root / system / "1"
                root.mkdir()
                backup = root / "previous.sav"
                with backup.open("wb") as out:
                    native.pack(root, self.other, out)
                (self.other / "Outer.srm").unlink()
                native.read_bundle(root, backup, self.other)
                self.assertEqual(codec.collect(self.other, b"")[0], unit)
                for name in ("Foreign.srm", "folder/Inner.srm", "save.sram"):
                    with self.assertRaises(ValueError):
                        codec.restore(self.other, replace(unit, name=name), b"")
                    self.assertEqual((self.other / "Outer.srm").read_bytes(), unit.data)

    def test_cart_sega_zip_romm_labels_are_stable_and_game_specific(self):
        from snapshots import _VERSION_TAG

        for outer, member, label, old_label in (
            ("Outer", "Inner: Rev A", "Inner- Rev A", "Outer"),
            ("Outer|B", "  Inner|B*?<> [2025-01-02_03-04-05] Rev B", "Inner-B Rev B", "Outer-B"),
        ):
            with self.subTest(member=member):
                rom = self.root / (outer + ".zip")
                with zipfile.ZipFile(rom, "w") as archive:
                    archive.writestr(f"folder/{member}.md", bytes(32768))
                codec = self.Codec("megadrive", rom)
                view = self.view / outer
                put(view / (outer + ".srm"), b"save" * 2048)
                unit, _ = codec.collect(view, b"")
                assert unit is not None
                self.assertEqual(unit.name, label + ".srm")
                server = _VERSION_TAG.sub("", label + " [2026-12-31_23-59-59-999].srm")
                self.assertEqual(codec.normalize(replace(unit, name=server)), unit)
                for stem in (member, outer, old_label):
                    codec.restore(view, replace(unit, name=stem + ".srm"), b"")
                for foreign in ("Foreign.srm", label + "?.srm"):
                    with self.assertRaises(ValueError):
                        codec.normalize(replace(unit, name=foreign))
                self.assertEqual((view / (outer + ".srm")).read_bytes(), unit.data)

    def test_cart_sega_browser_uses_romm_compound_extension(self):
        from snapshots import _VERSION_TAG

        for title, browser, wrong in (("Racer [2025-01-02_03-04-05]", "Racer", "Foreign"),
                                      ("Racer: Cup.Rev2", "Racer- Cup.Rev2", "Racer- Cup")):
            with self.subTest(title=title):
                filename = title + ".md.zip"
                rom = self.root / filename.replace(":", "_")
                with zipfile.ZipFile(rom, "w") as archive:
                    archive.writestr("Inner.md", bytes(32768))
                codec = self.Codec("megadrive", rom)
                view = self.view / title
                put(view / codec.sram, b"save" * 2048)
                unit, _ = codec.collect(view, b"")
                assert unit is not None
                self.assertEqual(unit.name, "Inner.srm")
                name = _VERSION_TAG.sub("", browser + " [2026-12-31_23-59-59-999].srm")
                incoming = replace(unit, name=name, format="native")
                with self.assertRaises(ValueError):
                    codec.normalize(incoming)
                codec.bind_server_name(filename)
                self.assertEqual(codec.normalize(incoming), incoming)
                for alias in (codec.sram, browser + ".md.srm", "Inner.srm"):
                    codec.normalize(replace(unit, name=alias))
                with self.assertRaises(ValueError):
                    codec.normalize(replace(incoming, name=wrong + ".srm"))

    def test_cart_sega_nested_tags_interoperate_with_argosy_and_browser(self):
        from snapshots import _VERSION_TAG, Unit

        tag = " [2026-01-01_01-01-01]"
        previous = " [2025-01-02_03-04-05]"
        nested = previous[:-1] + tag + "]"
        version = " [2026-12-31_23-59-59-999].srm"
        for system, ext in (("megadrive", "md"), ("mastersystem", "sms"), ("gamegear", "gg")):
            with self.subTest(system=system):
                rom = self.root / ("Outer" + nested + ".zip")
                member = "Inner" + nested + "." + ext
                with zipfile.ZipFile(rom, "w") as archive:
                    archive.writestr(member, bytes(32768))
                codec = self.Codec(system, rom)
                android = self.root / system / "android"
                put(android / ("Inner" + nested + ".srm"), b"save" * 2048)
                source = self.sigil.collect(codec.game, codec.core, member, android)
                assert source.data is not None
                # RomM replaces one layer on upload, then appends its own version.
                for stem, fmt in (("Inner", "neutral"), ("Outer", "native")):
                    name = _VERSION_TAG.sub("", stem + previous + version)
                    unit = Unit(name, source.data, source.identity_hash, "single", fmt)
                    codec.restore(self.view, codec.normalize(unit), b"")
                    self.assertEqual((self.view / codec.sram).read_bytes(), source.data)
                put(self.view / codec.sram, b"next" * 2048)
                sent = self.roundtrip(codec)
                self.assertEqual(sent.name, "Inner.srm")
                self.assertEqual(sent.data, b"next" * 2048)  # Browser uses the bytes directly.
                self.sigil.restore(sent.data, codec.game, codec.core, member, android,
                                   unit_name=sent.name, overwrite_local=True)
                self.assertEqual((android / source.artifact).read_bytes(), sent.data)
                with self.assertRaises(ValueError):
                    codec.normalize(replace(sent, name="Inner" + tag + ".srm"))

    def test_cart_sega_zip_keeps_sigil_label_for_unpublishable_member(self):
        rom = self.root / "Outer.zip"
        put(self.view / "Outer.srm", b"save" * 2048)
        for stem in ('A "Title"', "*?<>"):
            with zipfile.ZipFile(rom, "w") as archive:
                archive.writestr(stem + ".md", bytes(32768))
            with self.subTest(stem=stem):
                codec = self.Codec("megadrive", rom)
                unit = self.roundtrip(codec)
                self.assertEqual(unit.name, "Outer.srm")
                if '"' in stem:
                    codec.normalize(replace(unit, name="A Title.srm"))

    def test_cart_sega_labels_fit_romm_version_in_utf8(self):
        tag = " [2026-12-31_23-59-59-999]"
        for stem, expected in (("a" * 230, "a" * 225), ("x" * 252, "x" * 225),
                               ("A" + "星" * 100, "A" + "星" * 74)):
            with self.subTest(stem=stem):
                rom = self.root / "Outer.zip"
                with zipfile.ZipFile(rom, "w") as archive:
                    archive.writestr(stem + ".md", bytes(32768))
                put(self.view / "Outer.srm", b"save" * 2048)
                unit = self.roundtrip(self.Codec("megadrive", rom))
                self.assertEqual(unit.name, expected + ".srm")
                self.assertLessEqual(len((unit.name + tag).encode()), 255)
                self.assertEqual((self.other / "Outer.srm").read_bytes(), unit.data)

    def test_cart_sega_loose_rom_keeps_local_name(self):
        stem = "Game:" + "B" * 230
        rom = self.root / (stem + ".md")
        rom.write_bytes(bytes(32768))
        put(self.view / (stem + ".srm"), b"save" * 2048)
        unit = self.roundtrip(self.Codec("megadrive", rom))
        self.assertEqual(unit.name, "Game-" + "B" * 220 + ".srm")
        self.assertEqual((self.other / (stem + ".srm")).read_bytes(), unit.data)

    def test_cart_browser_progress_keeps_local_clock(self):
        from snapshots import Unit, _md5

        for system in ("gb", "gbc", "gba"):
            with self.subTest(system=system):
                image = bytearray(32768)
                if system == "gba":
                    image[0xb2] = 0x96
                    image[0xbd] = (-sum(image[0xa0:0xbd]) - 25) & 255
                    marker = b"SRAM_V113\0SIIRTC_V001"
                    image[512:512 + len(marker)] = marker
                    clock = bytes(range(16))
                    ram = b"A" * 32768
                else:
                    image[0x147] = 0x10
                    image[0x14d] = (-sum(image[0x134:0x14d]) - 25) & 255
                    clock = struct.pack(">Q", 1700000000)
                    ram = b"A" * 8192
                codec = self.codec(system, system, image)
                view = self.root / system
                if system == "gba":
                    put(view / codec.sram, (ram + clock).ljust(131072, b"\xff"))
                else:
                    put(view / codec.sram, ram)
                    put(view / codec.rtc, clock)
                progress = b"B" * len(ram)
                for name, fmt in (("Game.srm", "native"), ("save.sram", "neutral")):
                    incoming = Unit(name, progress, _md5(progress), "single", fmt)
                    codec.restore(view, codec.normalize(incoming), b"")
                    with self.assertRaises(ValueError):
                        codec.restore(view, replace(incoming, name="Wrong.srm"), b"")
                    self.assertTrue((view / codec.sram).read_bytes().startswith(progress))
                    if system == "gba":
                        self.assertEqual((view / codec.sram).read_bytes()[len(ram):len(ram) + 16], clock)
                    else:
                        self.assertEqual((view / codec.rtc).read_bytes(), clock)
                    sent, _ = codec.collect(view, b"")
                    assert sent is not None
                    self.assertEqual(sent.shape, "single")
                    self.assertTrue(sent.data.startswith(progress))
                    self.assertEqual(sent.identity, codec.normalize(sent).identity)

    def test_cart_gambatte_rtc_zipped_rom_and_blank_ram(self):
        image = bytearray(32768)
        image[0x147] = 0x10
        image[0x14d] = (-sum(image[0x134:0x14d]) - 25) & 255
        rom = self.root / "Game.zip"
        with zipfile.ZipFile(rom, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("README.txt", b"notes" * 10000)
            archive.writestr("folder/Inner.gbc", image)
        codec = self.Codec("gbc", rom)
        self.assertTrue(codec.game.has_rtc)
        put(self.view / "Game.rtc", struct.pack(">Q", 1700000000))
        put(self.view / "Game.srm", b"\xff" * 8192)
        self.assertIsNone(codec.collect(self.view, b"")[0])
        put(self.view / "Game.srm", b"save" * 2048)
        from snapshots import Unit
        unit = self.roundtrip(codec)
        self.assertEqual((unit.name, unit.data), ("save.sram", b"save" * 2048))
        source = self.sigil.collect(codec.game, codec.core, rom.name, self.view)
        assert source.data is not None
        with zipfile.ZipFile(io.BytesIO(source.data)) as archive:
            self.assertEqual(set(archive.namelist()), {"save.sram", "clock.rtc"})
        clocked = Unit(source.artifact, source.data, source.identity_hash, source.shape)
        self.assertEqual(unit.identity, clocked.identity)
        # Equal RAM is a no-op to Sigil; test the cold import separately.
        (self.other / codec.sram).unlink()
        codec.restore(self.other, clocked, b"")
        self.assertEqual((self.other / "Game.rtc").stat().st_size, 8)
        put(self.view / "Game.rtc", b"x")
        with self.assertRaises(ValueError):
            codec.collect(self.view, b"")

    def test_cart_gba_chip_and_padded_file(self):
        image = bytearray(32768)
        image[0xb2] = 0x96
        image[0xbd] = (-sum(image[0xa0:0xbd]) - 25) & 255
        image[0x200:0x209] = b"SRAM_V113"
        codec = self.codec("gba", "gba", image)
        chip = b"save" * 8192
        put(self.view / "Game.srm", chip.ljust(131072, b"\xff"))
        unit = self.roundtrip(codec)
        self.assertEqual(unit.data, chip)
        self.assertEqual(unit.name, "save.sram")
        self.assertEqual((self.other / "Game.srm").read_bytes()[:len(chip)], chip)

    def test_cart_n64_native_browser_and_argosy_exchange(self):
        from snapshots import Unit, _md5

        image = bytearray(4096)
        image[:4] = bytes.fromhex("80371240")
        image[0x3b:0x3f] = b"NZZE"
        codec = self.codec("n64", "z64", image)
        sram = 0x20800
        # Have Sigil format the paks, then add a note to controller two.
        self.sigil.restore(b"a" * 512, codec.game, codec.core, codec.rom.name, self.view,
                           unit_name="eeprom", overwrite_local=True)
        raw = bytearray((self.view / codec.sram).read_bytes())
        pak = 0x800 + 0x8000
        raw[pak + 0x10a:pak + 0x10c] = b"\x00\x05"
        raw[pak + 0x500:pak + 0x504] = b"note"
        raw[sram:sram + 4] = b"abcd"
        browser = Unit("Game.srm", bytes(raw), _md5(raw), "single", "native")
        codec.restore(self.view, codec.normalize(browser), b"")
        self.assertEqual((self.view / codec.sram).read_bytes(), raw)
        raw[0] = 7
        raw[-1] = 5
        put(self.view / codec.sram, raw)
        sent = self.roundtrip(codec)
        self.assertEqual((sent.name, sent.format, sent.shape), ("Game.srm", "native", "single"))
        self.assertEqual(sent.data, raw)
        android = self.root / "android"
        android.mkdir()
        self.sigil.restore(sent.data, codec.game, codec.core, codec.rom.name, android,
                           unit_name="Game [2027-01-02_01-02-03-004].srm", overwrite_local=True)
        local = android / codec.sram
        self.assertEqual(local.read_bytes()[sram:sram + 4], b"abcd")
        content = bytearray(local.read_bytes())
        content[sram:sram + 4] = b"next"
        put(local, content)
        split = self.sigil.collect(codec.game, codec.core, codec.rom.name, android)
        assert split.data is not None
        with zipfile.ZipFile(io.BytesIO(split.data)) as archive:
            self.assertEqual(archive.read("sram")[:4], b"txen")
            self.assertEqual(archive.read("pak2")[0x500:0x504], b"note")
        neutral = Unit(split.artifact, split.data, split.identity_hash, split.shape)
        codec.restore(self.view, codec.normalize(neutral), b"")
        saved = self.roundtrip(codec)
        self.assertEqual(saved.identity, split.identity_hash)
        self.assertEqual(saved.data[sram:sram + 4], b"next")
        self.assertEqual(saved.data[pak + 0x500:pak + 0x504], b"note")
        self.assertEqual((saved.data[0], saved.data[-1]), (7, 5))
        for bad in (replace(browser, name="Wrong.srm"), replace(browser, format="neutral"),
                    replace(browser, data=b"a" * 32768, identity=_md5(b"a" * 32768)),
                    replace(browser, identity="0" * 32)):
            with self.assertRaises(ValueError):
                codec.normalize(bad)

    def test_cart_n64_blank_and_multiple_devices(self):
        image = bytearray(4096)
        image[:4] = bytes.fromhex("80371240")
        image[0x3b:0x3f] = b"NZZE"
        codec = self.codec("n64", "z64", image)
        data = bytearray(0x48800)
        put(self.view / "Game.srm", data)
        self.assertIsNone(codec.collect(self.view, b"")[0])
        data[0] = 7
        put(self.view / "Game.srm", data)
        from snapshots import Unit
        for end, members in ((0, {"eeprom"}), (5, {"eeprom", "flash"})):
            data[-1] = end
            put(self.view / "Game.srm", data)
            split = self.sigil.collect(codec.game, codec.core, codec.rom.name, self.view)
            assert split.data is not None
            if end:
                with zipfile.ZipFile(io.BytesIO(split.data)) as archive:
                    self.assertEqual(set(archive.namelist()), members)
            else:
                self.assertEqual(split.artifact, "eeprom")
            unit = Unit(split.artifact, split.data, split.identity_hash, split.shape)
            codec.restore(self.other, unit, b"")
            result, _ = codec.collect(self.other, b"")
            assert result is not None
            self.assertEqual((result.identity, result.data[0], result.data[-1]), (unit.identity, 7, end or 255))

    def test_cart_rejects_stray_paths_and_private_bundles(self):
        codec = self.codec("nes", "nes", b"NES\x1a" + bytes(32768))
        put(self.view / "Game.srm", b"data" * 2048)
        unit, _ = codec.collect(self.view, b"")
        for name in ("wrong.srm", "Game.rtc", "folder/Game.srm"):
            put(self.view / name, b"stray")
            with self.assertRaises(ValueError):
                codec.collect(self.view, b"")
            (self.view / name).unlink()
        put(self.view / "Game.srm", b"RBX1 ps2 5\n" + bytes(8192))
        with self.assertRaises(ValueError):
            codec.collect(self.view, b"")
        with self.assertRaises(ValueError):
            codec.restore(self.other, replace(unit, name="wrong.srm"), b"")

    def test_memory_psx_raw_card_in_libretro_slot_one(self):
        # Uncompressed v5 CHD, one 2048-byte sector per hunk.
        disc = iso(b"SYSTEM.CNF", b"BOOT = cdrom:\\SLUS_999.99;1\r\n")
        header = bytearray(2048)
        struct.pack_into(">8sII16xQQ8xII", header, 0, b"MComprHD", 124, 5, len(disc), 124, 2048, 2048)
        struct.pack_into(">19I", header, 124, *range(1, 20))
        codec = self.codec("psx", "chd", header + disc)
        card = bytearray(131072)
        card[:2] = b"MC"
        for frame in range(1, 16):
            struct.pack_into("<B7xH", card, frame * 128, 0xa0, 0xffff)
        put(self.view / "Game.srm", card)
        self.assertIsNone(codec.collect(self.view, b"")[0])
        struct.pack_into("<IIH20s", card, 128, 0x51, 8192, 0xffff, b"BASLUS-99999TEST")
        card[8192:8199] = b"example"
        put(self.view / "Game.srm", card)
        unit = self.roundtrip(codec)
        self.assertEqual(unit.name, "Game.srm")
        codec.restore(self.other, replace(unit, name="SLUS-99999_1.mcd"), b"")
        self.assertIn(b"example", (self.other / "Game.srm").read_bytes())

    def test_memory_dreamcast_uses_per_game_vmus_only(self):
        image = bytearray(2048)
        image[:16] = b"SEGA SEGAKATANA "
        image[64:74] = b"T-9999N   "
        codec = self.codec("dreamcast", "cdi", image)
        card = bytearray(131072)
        struct.pack_into("<16s54x4H2xH", card, 255 * 512, b"U" * 16, 254, 1, 253, 13, 200)
        struct.pack_into("<256H", card, 254 * 512, *([0xfffc] * 200 + [0xfffa] * 56))
        put(self.view / "T-9999N.A1.bin", card)
        self.assertIsNone(codec.collect(self.view, b"")[0])
        struct.pack_into("<H", card, 254 * 512, 0xfffa)
        struct.pack_into("<B3x12s8xH", card, 253 * 512, 0x33, b"SAVE_FILE", 1)
        card[:7] = b"example"
        put(self.view / "T-9999N.A1.bin", card)
        self.assertEqual(self.roundtrip(codec).name, "vmu_A1.bin")
        put(self.view / "T-9999N.B1.bin", card)
        unit = self.roundtrip(codec)
        with zipfile.ZipFile(io.BytesIO(unit.data)) as archive:
            self.assertEqual(set(archive.namelist()), {"vmu_A1.bin", "vmu_B1.bin"})
        put(self.view / "vmu_save_C2.bin", card)
        with self.assertRaises(ValueError):
            codec.collect(self.view, b"")

    def test_romm_ps2_card_content_hash_is_not_sigil_identity(self):
        codec = self.codec("ps2", "iso", iso(b"SYSTEM.CNF", b"BOOT2 = cdrom0:\\SLUS_999.99;1\r\n"))
        put(self.view / "Mcd001.ps2", self.ps2_card())
        unit, _ = codec.collect(self.view, b"")
        # RomM 5.5.1's hashing.py falls back to the whole-file digest for cards.
        wire = replace(unit, identity=hashlib.md5(unit.data, usedforsecurity=False).hexdigest())
        self.assertNotEqual(wire.identity, unit.identity)
        self.assertEqual(codec.normalize(wire), unit)
        self.assertNotEqual(wire.identity, unit.identity)
        with self.assertRaises(ValueError):
            codec.normalize(replace(wire, identity="0" * 32))
        foreign = self.ps2_card("SLUS-11111")
        with self.assertRaises(ValueError):
            codec.normalize(replace(wire, data=foreign,
                                    identity=hashlib.md5(foreign, usedforsecurity=False).hexdigest()))
        codec.restore(self.other, wire, b"")
        self.assertIn(b"save marker", (self.other / "Mcd001.ps2").read_bytes())

    def test_romm_native_nes_save_and_bad_payload(self):
        codec = self.codec("nes", "nes", b"NES\x1a" + bytes(16384))
        put(self.view / "Game.srm", b"save" * 2048)
        unit, _ = codec.collect(self.view, b"")
        codec.restore(self.other, replace(unit, name="Game.srm", format="native"), b"")
        self.assertEqual((self.other / "Game.srm").read_bytes(), unit.data)
        for data in (b"RBX1 ps2 5\n", b"PK\x03\x04zip"):
            bad = replace(unit, data=data, identity=hashlib.md5(data, usedforsecurity=False).hexdigest())
            with self.assertRaises(ValueError):
                codec.restore(self.other, bad, b"")

    def test_guard_gba_embedded_clock_survives_cold_restore(self):
        image = bytearray(32768)
        image[0xb2] = 0x96
        image[0xbd] = (-sum(image[0xa0:0xbd]) - 25) & 255
        signature = b"SRAM_V113\0SIIRTC_V001"
        image[512:512 + len(signature)] = signature
        codec = self.codec("gba", "gba", image)
        data = (b"save" * 8192 + bytes(range(16))).ljust(131072, b"\xff")
        put(self.view / "Game.srm", data)
        from snapshots import Unit
        unit = self.roundtrip(codec)
        self.assertEqual((unit.shape, unit.data), ("single", data))
        self.assertEqual((self.other / "Game.srm").read_bytes(), data)
        source = self.sigil.collect(codec.game, codec.core, codec.rom.name, self.view)
        assert source.data is not None
        self.assertEqual(source.shape, "multi")
        (self.other / "Game.srm").unlink()
        codec.restore(self.other, Unit(source.artifact, source.data, source.identity_hash, source.shape), b"")
        self.assertEqual((self.other / "Game.srm").read_bytes(), data)

    def test_guard_ambiguous_rom_archive_is_not_the_largest_file(self):
        rom = self.root / "Game.zip"
        image = bytearray(32768)
        image[0x14d] = 231
        with zipfile.ZipFile(rom, "w") as archive:
            archive.writestr("Game.gb", image)
            archive.writestr("Different.gb", image + bytes(32768))
        with self.assertRaises(ValueError):
            self.Codec("gb", rom)

    def test_guard_rom_archive_checks_companions_and_crc(self):
        rom = self.root / "Outer.zip"
        for name in ("alternate.smd", "alternate.gg", "../notes.txt"):
            with zipfile.ZipFile(rom, "w") as archive:
                archive.writestr("Inner.md", b"cartridge")
                archive.writestr(name, b"other")
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.Codec("megadrive", rom)
        with zipfile.ZipFile(rom, "w") as archive:
            archive.writestr("Inner.md", b"cartridge")
            archive.writestr("notes.txt", b"companion")
        intact = rom.read_bytes()
        for data in (b"cartridge", b"companion"):
            rom.write_bytes(intact.replace(data, bytes(len(data))))
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.Codec("megadrive", rom)

    def test_guard_do_not_promote_truncated_gambatte_sram(self):
        image = bytearray(32768)
        image[0x14d] = 231
        codec = self.codec("gb", "gb", image)
        put(self.view / "Game.srm", b"short")
        with self.assertRaises(ValueError):
            codec.collect(self.view, b"")

    def test_guard_do_not_ignore_files_beyond_sigil_scan_depth(self):
        codec = self.codec("psp", "iso", iso(b"UMD_DATA.BIN", b"ULUS-99999|"))
        put(self.view / "ULUS99999DATA/a", b"progress")
        put(self.view / "ULUS99999DATA" / ("deep/" * 13) / "b", b"more progress")
        with self.assertRaises(ValueError):
            codec.collect(self.view, b"")
