"""Exercise the real Sigil binding on synthetic disc and sparse FATX fixtures."""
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
TITLE = 0x5A5A001A
FILES = {"UDATA/5a5a001a/slot/record.bin": b"level 7", "TDATA/5a5a001a/settings.dat": b"slow"}


def disc(path, title=TITLE):
    # XDVDFS volume descriptor, one root record, then an XBE with a title id.
    sector = 2048
    image = bytearray(35 * sector)
    magic = b"MICROSOFT*XBOX*MEDIA"
    struct.pack_into("<20sII", image, 32 * sector, magic, 33, sector)
    struct.pack_into("20s", image, 33 * sector - len(magic), magic)
    struct.pack_into("<4xIIBB11s", image, 33 * sector, 34, sector, 0, 11, b"default.xbe")
    xbe = 34 * sector
    struct.pack_into("<4s256xI16xI", image, xbe, b"XBEH", 0x10000, 0x10184)
    struct.pack_into("<I4xI", image, xbe + 0x184, 12, title)
    path.write_bytes(image)


def blank(path):
    # One sparse retail-sized partition: empty root in cluster 1; no firmware.
    import xbox
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as disk:
        disk.truncate(xbox.E_START + xbox.E_SIZE)
        disk.write(b"private, outside E:")
        disk.seek(xbox.E_START)
        disk.write(struct.pack("<4sIII", b"FATX", 1, 32, 1))
        disk.seek(xbox.E_START + xbox.BLOCK)
        disk.write(struct.pack("<II", 0xfffffff8, 0xffffffff))


def archive(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as out:
        for name, payload in files.items():
            out.writestr(name, payload)
    return data.getvalue()


@unittest.skipUnless(find_spec("sigil"), "requires the optional Sigil Python binding")
class XboxCodec(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(BOX), *sys.path]))
        self.profile = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.rom = self.profile / "Synthetic.iso"
        disc(self.rom)
        self.view = self.profile / "native/xbox/42/view"
        self.view.mkdir(parents=True)
        self.delta = self.view / "xbox.delta"
        self.template = self.profile / "system/xbox/xbox_hdd.raw"

    def source(self, files=FILES):
        # Get a real portable unit and identity independently of Retrobox.
        import sigil
        from snapshots import Unit
        with tempfile.TemporaryDirectory(dir=self.profile) as tmp:
            blank(Path(tmp) / "hdd.img")
            game = sigil.extract(self.rom, platform="xbox")
            args = game, "x1box", self.rom.name, tmp
            sigil.restore(archive(files), *args, writes_parts=True)
            result = sigil.collect(*args)
            self.assertEqual(result.shape, "folder")
            assert result.data is not None
            return Unit(result.artifact, result.data, result.identity_hash, "multi")

    def test_no_delta_never_collects_the_template(self):
        import xboxcodec
        codec = xboxcodec.Codec(self.profile, self.rom)
        self.assertEqual(codec.core, "xemu")
        self.assertEqual(codec.collect(self.view, b""), (None, b""))
        self.assertEqual(list(self.view.iterdir()), [])
        with self.rom.open("r+b") as image:
            image.write(b"QFI\xfb")
        with self.assertRaises(ValueError):
            xboxcodec.Codec(self.profile, self.rom)
        self.rom.write_bytes(b"not a disc")
        with self.assertRaises(ValueError):
            xboxcodec.Codec(self.profile, self.rom)

    def test_real_x1box_unit_round_trips_through_private_xemu_delta(self):
        import xbox
        import xboxcodec
        blank(self.template)
        before = self.template.stat().st_ctime_ns
        codec = xboxcodec.Codec(self.profile, self.rom)
        unit = self.source()
        state = codec.restore(self.view, unit, b"")
        self.assertTrue(state)
        saved = self.delta.read_bytes()
        xbox.validate_delta(saved)
        self.assertEqual(self.delta.stat().st_mode & 0o777, 0o600)
        self.assertIn(b"level 7", saved)
        got, state = codec.collect(self.view, state)
        self.assertTrue(state)
        self.assertEqual(got, unit)
        assert got is not None
        self.assertEqual(got.name, "5A5A001A.zip")
        with zipfile.ZipFile(io.BytesIO(got.data)) as artifact:
            self.assertEqual({p: artifact.read(p) for p in artifact.namelist()}, FILES)
        self.assertNotIn(b"private", got.data)
        self.assertEqual(self.delta.read_bytes(), saved)
        self.assertEqual(list(self.view.iterdir()), [self.delta])
        self.assertEqual(list(self.view.parent.iterdir()), [self.view])
        self.assertEqual(self.template.stat().st_ctime_ns, before)

    def test_rejects_other_titles_unsafe_archives_and_false_identity_before_publication(self):
        import xboxcodec
        blank(self.template)
        codec = xboxcodec.Codec(self.profile, self.rom)
        unit = self.source()
        state = codec.restore(self.view, unit, b"")
        prior = self.delta.read_bytes()
        other = self.source({"UDATA/5a5a001a/other": b"new"})
        for bad in (replace(unit, shape="single"), replace(unit, format="native"),
                    replace(unit, identity=None), replace(unit, data=None),
                    replace(unit, name="../5A5A001A.zip"), replace(unit, name="12345678.zip"),
                    replace(other, identity=unit.identity), replace(unit, data=b"RBX1 xbox 42\n"),
                    replace(unit, data=archive(FILES | {"TDATA/11111111/file": b"stray"})),
                    replace(unit, data=archive(FILES | {"../escape": b"stray"})),
                    replace(unit, data=archive(FILES | {"UDATA/5a5a001a/../odd": b"stray"})),
                    replace(unit, data=archive({"UDATA/11223344/wrong": b"another game"}))):
            with self.subTest(name=bad.name, size=len(bad.data or b"")), self.assertRaises(ValueError):
                codec.restore(self.view, bad, state)
            self.assertEqual(self.delta.read_bytes(), prior)
            self.assertEqual(list(self.view.parent.iterdir()), [self.view])

    def test_corrupt_delta_and_mismatched_template_do_not_become_a_fresh_save(self):
        import xboxcodec
        blank(self.template)
        codec = xboxcodec.Codec(self.profile, self.rom)
        unit = self.source()
        state = codec.restore(self.view, unit, b"")
        valid = self.delta.read_bytes()
        for data in (valid[:-1], valid):
            self.delta.write_bytes(data)
            if data == valid:
                with self.template.open("r+b") as disk:
                    disk.write(b"different")
            with self.assertRaises(ValueError):
                codec.collect(self.view, state)
            with self.assertRaises(ValueError):
                codec.restore(self.view, unit, state)
            self.assertEqual(self.delta.read_bytes(), data)

    def test_refuses_links_extra_files_and_nonraw_or_missing_template(self):
        import xboxcodec
        codec = xboxcodec.Codec(self.profile, self.rom)
        unit = self.source()
        with self.assertRaises(ValueError) as error:
            codec.restore(self.view, unit, b"")
        self.assertNotIn(str(self.profile), str(error.exception))
        blank(self.template)
        state = codec.restore(self.view, unit, b"")
        outside = self.delta.rename(self.profile / "outside")
        prior = outside.read_bytes()
        for link in (self.delta.symlink_to, self.delta.hardlink_to):
            link(outside)
            with self.assertRaises(ValueError):
                codec.collect(self.view, state)
            with self.assertRaises(ValueError):
                codec.restore(self.view, unit, state)
            self.delta.unlink()
            self.assertEqual(outside.read_bytes(), prior)
        outside.rename(self.delta)
        redirect = self.profile / "redirect"
        redirect.symlink_to(self.view)
        with self.assertRaises(ValueError):
            codec.collect(redirect, state)
        extra = self.view / "unknown"
        extra.touch()
        with self.assertRaises(ValueError):
            codec.collect(self.view, state)
        extra.unlink()
        moved = self.template.rename(self.profile / "moved")
        self.template.symlink_to(moved)
        with self.assertRaises(ValueError):
            codec.collect(self.view, state)
        self.template.unlink()
        moved.rename(self.template)
        with self.template.open("r+b") as disk:
            disk.write(b"QFI\xfb")
        with self.assertRaises(ValueError):
            codec.restore(self.view, unit, state)
        self.assertEqual(self.delta.read_bytes(), prior)
        self.delta.unlink()
        with self.assertRaises(ValueError):
            codec.restore(self.view, unit, b"")

    def test_template_must_not_supply_a_titles_saves(self):
        import sigil
        import xboxcodec
        blank(self.template)
        unit = self.source()
        game = sigil.extract(self.rom, platform="xbox")
        sigil.restore(unit.data, game, "xemu", self.rom.name, self.template.parent, writes_parts=True,
                      options={"hdd_path": self.template.name})
        with self.assertRaises(ValueError):
            xboxcodec.Codec(self.profile, self.rom).restore(self.view, unit, b"")
        self.assertEqual(list(self.view.iterdir()), [])

    def test_local_other_title_stays_local_across_restore_and_replacement(self):
        import xboxcodec
        blank(self.template)
        first = xboxcodec.Codec(self.profile, self.rom)
        unit = self.source()
        newer = self.source({"UDATA/5a5a001a/slot/two.bin": b"level 8"})
        self.rom = self.profile / "Another.iso"
        disc(self.rom, 0x5A5A001B)
        second = xboxcodec.Codec(self.profile, self.rom)
        private = self.source({"UDATA/5a5a001b/one.bin": b"private"})
        other_state = second.restore(self.view, private, b"")
        self.assertIsNone(first.collect(self.view, b"")[0])
        state = first.restore(self.view, unit, b"")
        self.assertEqual(first.collect(self.view, state)[0], unit)
        state = first.restore(self.view, newer, state)
        self.assertEqual(first.collect(self.view, state)[0], newer)
        self.assertEqual(second.collect(self.view, other_state)[0], private)

    def test_failed_sigil_write_is_private_and_discarded(self):
        import sigil
        import xboxcodec
        blank(self.template)
        codec = xboxcodec.Codec(self.profile, self.rom)
        state = codec.restore(self.view, self.source(), b"")
        prior = self.delta.read_bytes()
        before = self.template.stat().st_ctime_ns
        unit = self.source({"TDATA/5a5a001a/latest": b"new"})
        restore = sigil.restore

        def fail_after_write(*args, **kwargs):
            restore(*args, **kwargs)
            raise sigil.SigilIOError(-1, str(self.profile))

        with patch.object(sigil, "restore", fail_after_write), self.assertRaises(ValueError) as error:
            codec.restore(self.view, unit, state)
        self.assertNotIn(str(self.profile), str(error.exception))
        self.assertEqual(list(self.view.parent.iterdir()), [self.view])
        self.assertEqual(self.template.stat().st_ctime_ns, before)
        self.assertEqual(self.delta.read_bytes(), prior)
