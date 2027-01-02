"""Atomic desktop installs in a private scratch library, with synthetic data only."""
import hashlib
import importlib
import io
import multiprocessing
import os
import signal
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

BOX = Path(__file__).resolve().parents[1] / "modules/repo/retrobox"


def archive(*names, method=zipfile.ZIP_STORED):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=method) as z:
        for name in names:
            z.writestr(name, b"payload")
    return data.getvalue()


class RomStore(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(BOX), *sys.path]))
        self.store = importlib.import_module("romstore")
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library = self.tmp / "roms"
        self.library.mkdir()
        self.game = self.library / "gba/Example.gba"

    def install(self, data=b"test", *, source=None, check=lambda: None, **fields):
        entry = {"file_size_bytes": len(data), **fields}
        return self.store.install(self.library, "gba", self.game.name, entry,
                                  source or (lambda: io.BytesIO(data)), check)

    def test_arcade_chip_set_keeps_all_members_and_checks_crc_and_paths(self):
        data = archive("p1.bin", "p2.bin", "audio.rom", "board/graphics.1a")

        def put(system, name, payload):
            return self.store.install(self.library, system, name, {"file_size_bytes": len(payload)},
                                      lambda: io.BytesIO(payload), lambda: None)

        for system in ("arcade", "mame", "fbneo", "fba", "neogeoaes", "neogeomvs"):
            self.assertEqual(put(system, "test.zip", data), "done")
            self.assertEqual((self.library / system / "test.zip").read_bytes(), data)
        for invalid in (archive(), archive("../p.bin"), archive("nested.zip"),
                        data.replace(b"payload", b"invalid"), archive("/a")):
            with self.assertRaises(ValueError):
                put("arcade", "bad.zip", invalid)
        with self.assertRaises(ValueError):
            put("gba", "test.zip", data)

    def test_gdrom_publishes_as_one_game_and_replays_without_replacing(self):
        board, disc = archive("p1.bin"), b"synthetic disc"
        game = self.library / "naomi/board.zip"
        files = ({"file_name": "board.zip", "file_size_bytes": len(board)},
                 {"file_name": "gdl-0001.chd", "file_size_bytes": len(disc),
                  "sha1_hash": hashlib.sha1(disc).hexdigest()})

        def put(data=disc, check=lambda: None):
            return self.store.install_gdrom(self.library, "naomi", 90, files,
                                            lambda f: io.BytesIO(board if f is files[0] else data), check)

        for bad in (b"cut", b"!" * len(disc)):
            with self.assertRaises(ValueError):
                put(bad)
            self.assertFalse(game.exists())

        def cancel():
            self.assertFalse(game.exists())
            raise InterruptedError

        with self.assertRaises(InterruptedError):
            put(check=cancel)
        self.assertEqual(list((self.library / "naomi").iterdir()), [])
        self.assertEqual(put(), "done")
        self.assertEqual((game / "board.zip").read_bytes(), board)
        path = game / "board/gdl-0001.chd"
        self.assertEqual(path.read_bytes(), disc)
        inode = path.stat().st_ino
        self.assertTrue((game / ".retrobox-90").is_file())
        self.assertEqual(put(), "already_installed")
        self.assertEqual(path.stat().st_ino, inode)
        path.write_bytes(b"?" * len(disc))
        with self.assertRaises(ValueError):
            put()
        self.assertEqual(path.read_bytes(), b"?" * len(disc))
        path.unlink()
        path.symlink_to(game / "board.zip")
        with self.assertRaises((ValueError, OSError)):
            put()

    def test_gdrom_worker_death_leaves_no_downloads_and_can_retry(self):
        board, disc = archive("p1.bin"), bytes(2 << 20)
        files = ({"file_name": "board.zip", "file_size_bytes": len(board)},
                 {"file_name": "gdl-0001.chd", "file_size_bytes": len(disc)})

        class Interrupted(io.BytesIO):
            def read1(self, size=-1):
                if self.tell():  # Board complete, first MiB of the disc written.
                    os.kill(os.getpid(), signal.SIGKILL)
                return super().read1(size)

        def terminate():
            os.kill(os.getpid(), signal.SIGTERM)

        def put(stream=io.BytesIO, check=lambda: None):
            return self.store.install_gdrom(self.library, "naomi", 90, files,
                                            lambda f: io.BytesIO(board) if f is files[0] else stream(disc), check)

        for sig, args in ((signal.SIGKILL, (Interrupted,)), (signal.SIGTERM, (io.BytesIO, terminate))):
            with self.subTest(sig=sig):
                worker = multiprocessing.get_context("fork").Process(target=put, args=args)
                worker.start()
                worker.join()
                self.assertEqual(worker.exitcode, -sig)
                self.assertEqual(list(self.library.rglob("*")), [self.library / "naomi"])
        self.assertEqual(put(), "done")
        game = self.library / "naomi/board.zip"
        self.assertEqual((game / "board.zip").read_bytes(), board)
        self.assertEqual((game / "board/gdl-0001.chd").read_bytes(), disc)

    def test_gdrom_refuses_racing_directory_and_redirected_library(self):
        board, disc = archive("p1.bin"), b"disc"
        files = ({"file_name": "board.zip", "file_size_bytes": len(board)},
                 {"file_name": "gdl-0001.chd", "file_size_bytes": len(disc)})
        folder = self.library / "naomi2"
        game = folder / "board.zip"

        def put(check):
            self.store.install_gdrom(self.library, "naomi2", 90, files,
                                     lambda f: io.BytesIO(board if f is files[0] else disc), check)

        with self.assertRaises((ValueError, FileExistsError)):
            put(game.mkdir)
        self.assertEqual(list(game.iterdir()), [])
        game.rmdir()
        folder.rmdir()
        folder.symlink_to(self.library)
        with self.assertRaises(ValueError):
            put(lambda: None)
        self.assertFalse(game.exists())

    def test_publish_only_after_complete_transfer_and_check(self):
        stream = io.BytesIO(b"test")
        checks = []

        def check():
            self.assertTrue(stream.closed)
            self.assertEqual(list(self.game.parent.iterdir()), [])
            checks.append(True)

        old = os.umask(0o077)
        try:
            self.assertEqual(self.install(source=lambda: stream, check=check), "done")
        finally:
            os.umask(old)
        self.assertEqual(checks, [True])
        self.assertEqual(self.game.read_bytes(), b"test")
        self.assertEqual(self.game.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.game.parent.stat().st_mode & 0o777, 0o755)

    def test_reject_truncated_overlong_or_wrong_hash(self):
        for entry in ({"file_size_bytes": 5}, {"file_size_bytes": 3},
                      {"sha1_hash": "0" * 40}, {"md5_hash": "0" * 32},
                      {"md5_hash": hashlib.md5(b"test").hexdigest(), "sha1_hash": 42}):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                self.install(**entry)
            self.assertEqual(list(self.game.parent.iterdir()), [])

    def test_low_space_fails_before_fetch(self):
        with patch.object(os, "fstatvfs") as space:
            space.return_value.f_bavail = 1
            space.return_value.f_frsize = 4096
            with self.assertRaisesRegex(ValueError, "space"):
                self.install(source=self.fail)

    def test_periodic_cancellation_during_bounded_reads(self):
        stream = io.BytesIO(bytes(3 << 20))

        def cancel():
            self.assertLess(stream.tell(), 3 << 20)
            raise RuntimeError("cancelled")

        with patch("time.monotonic", side_effect=[0, 16, 17]), self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.install(source=lambda: stream, check=cancel, file_size_bytes=3 << 20)
        self.assertTrue(stream.closed)
        self.assertEqual(list(self.game.parent.iterdir()), [])

    def test_match_raw_by_hash_or_compare_stream_when_absent(self):
        self.game.parent.mkdir()
        self.game.write_bytes(b"test")
        before = self.game.stat()
        for algorithm in ("md5", "sha1"):
            digest = hashlib.new(algorithm, b"test").hexdigest().upper()
            self.assertEqual(self.install(source=self.fail, **{algorithm + "_hash": digest}), "already_installed")
        self.assertEqual(self.install(), "already_installed")
        with self.assertRaises(ValueError):
            self.install(b"diff")
        with self.assertRaises(ValueError):
            self.install(source=self.fail, md5_hash="0" * 32)
        with self.assertRaises(ValueError):
            self.install(source=self.fail, file_size_bytes=3)
        self.assertEqual(self.game.read_bytes(), b"test")
        self.assertEqual(self.game.stat().st_ctime_ns, before.st_ctime_ns)

    def test_other_playable_stem_conflict_before_and_during_transfer(self):
        self.game.parent.mkdir()
        self.game.with_suffix(".txt").touch()
        other = self.game.with_name("EXAMPLE.ZIP")
        with self.assertRaises(ValueError):
            self.install(check=lambda: other.write_bytes(b"prior"))
        with self.assertRaises(ValueError):
            self.install(source=self.fail)
        self.assertEqual(other.read_bytes(), b"prior")
        self.assertFalse(self.game.exists())
        other.unlink()
        self.assertEqual(self.install(), "done")

    def test_recheck_existing_game_after_hashing(self):
        self.game.parent.mkdir()
        self.game.write_bytes(b"test")
        digest = hashlib.sha1(b"test").hexdigest()
        with self.assertRaisesRegex(ValueError, "changed"):
            self.install(source=self.fail, sha1_hash=digest, check=self.game.unlink)

    def test_never_replace_racing_target(self):
        with self.assertRaises(ValueError):
            self.install(check=lambda: self.game.write_bytes(b"prior"))
        self.assertEqual(self.game.read_bytes(), b"prior")

    def test_no_redirects_in_library_system_or_game(self):
        self.game.parent.mkdir()
        self.game.write_bytes(b"test")
        for path in (self.library, self.game.parent, self.game):
            outside = path.rename(self.tmp / "elsewhere")
            path.symlink_to(outside)
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.install(source=self.fail, md5_hash=hashlib.md5(b"test").hexdigest())
            path.unlink()
            outside.rename(path)

    def test_recheck_pinned_directories_after_cancellation_poll(self):
        for path in (self.library, self.game.parent):
            def swap(path=path):
                path.rename(self.tmp / (path.name + "-moved"))
                path.mkdir()

            with self.subTest(path=path), self.assertRaises(ValueError):
                self.install(check=swap)
            self.assertEqual(list(self.tmp.rglob("*.gba")), [])

    def test_zip_preserved_and_compared_as_bytes_not_romm_payload_hash(self):
        self.game = self.game.with_suffix(".ZIP")
        data = archive("Folder/Test.GBA", "notes.txt", method=zipfile.ZIP_DEFLATED)
        digest = hashlib.sha1(b"payload").hexdigest()
        self.assertEqual(self.install(data, sha1_hash=digest), "done")
        self.assertEqual(self.install(data, sha1_hash=digest), "already_installed")
        other = archive("Folder/Else.GBA", "notes.txt", method=zipfile.ZIP_DEFLATED)
        self.assertEqual(len(data), len(other))
        with self.assertRaises(ValueError):
            self.install(other, sha1_hash=digest)
        self.assertEqual(self.game.read_bytes(), data)

    def test_refuse_corrupt_ambiguous_or_oversized_zip(self):
        self.game = self.game.with_suffix(".zip")
        data = archive("Play.gba")
        oversized = bytearray(data)
        offset = data.index(b"PK\x01\x02") + 24
        oversized[offset:offset + 4] = (1 << 30).to_bytes(4, "little")
        short = data[:offset] + (8).to_bytes(4, "little") + data[offset + 4:]
        for invalid in (b"garbage", data[:-10], data.replace(b"payload", b"damaged"), short,
                        archive("README"), archive("game.gb"), archive("a.gba", "b.GBA"),
                        archive("a.gba", "b.gbc"), archive("../unsafe.gba"), bytes(oversized)):
            with self.subTest(raw=invalid[:12]), self.assertRaisesRegex(ValueError, "ZIP"):
                self.install(invalid)
            self.assertEqual(list(self.game.parent.iterdir()), [])

    def test_zip_requires_one_cartridge_for_the_selected_system(self):
        for system, names in (("snes", ("one.sfc", "two.SMC")), ("snes", ("one.fig", "two.sfc")),
                              ("megadrive", ("one.bin", "two.gen")), ("megadrive", ("one.smd", "two.md")),
                              ("mastersystem", ("one.gg",)), ("gamegear", ("one.sms", "two.gg")),
                              ("gamegear", ("nested.zip",)), ("psp", ("disc.iso",))):
            with self.subTest(system=system, names=names):
                data = archive(*names)
                with self.assertRaisesRegex(ValueError, "ZIP"):
                    self.store.install(self.library, system, "bad.zip", {"file_size_bytes": len(data)},
                                       lambda data=data: io.BytesIO(data), lambda: None)
                self.assertFalse((self.library / system / "bad.zip").exists())

    def test_oversized_zip_refused_before_transfer(self):
        self.game = self.game.with_suffix(".zip")
        with self.assertRaisesRegex(ValueError, "ZIP"):
            self.install(source=self.fail, file_size_bytes=1 << 30)

    def test_network_error_and_last_moment_cancellation_leave_no_file(self):
        class Disconnected(io.BytesIO):
            def read1(self, size=-1):
                if self.tell():
                    raise ConnectionResetError("disconnected")
                return super().read1(2)

        def cancel():
            raise RuntimeError("cancelled")

        with self.assertRaisesRegex(ConnectionResetError, "disconnected"):
            self.install(source=lambda: Disconnected(b"test"))
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.install(check=cancel)
        self.assertEqual(list(self.game.parent.iterdir()), [])
