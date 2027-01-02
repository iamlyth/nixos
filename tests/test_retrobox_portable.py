"""Transaction tests with disposable per-game directories and a fenced peer."""
import errno
import hashlib
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

BOX = Path(__file__).resolve().parents[1] / "modules/repo/retrobox"
sys.path.insert(0, str(BOX))
import native
from snapshots import Head, RomGuard, Unit


@contextmanager
def unreadable(target):
    def fail(probe):
        def check(path, *args, **kwargs):
            if path == target:
                raise OSError(errno.EIO, "save probe failed")
            return probe(path, *args, **kwargs)
        return check

    with patch("os.stat", fail(os.stat)), patch("os.lstat", fail(os.lstat)):
        yield


def unit(data):
    return Unit("cart.srm", data, hashlib.md5(data, usedforsecurity=False).hexdigest(), "single")


class Cartridge:
    core = "genesis_plus_gx"

    def collect(self, view, state):
        path = view / "cart.srm"
        return (unit(path.read_bytes()) if path.exists() else None), b"index"

    def restore(self, view, incoming, state):
        (view / "cart.srm").write_bytes(incoming.data)
        return b"restored"


class Peer:
    guard: RomGuard
    scope = "server-user-file"
    old = None
    failed = False

    def __init__(self):
        self.current = Head(0, None)
        self.writes = []

    def legacy(self):
        return self.old

    autosave = legacy

    def head(self):
        return self.current

    def push(self, base, data):
        if base != self.current or self.failed:
            raise RuntimeError("upload refused")
        self.writes.append(data.data)
        self.current = Head(base.id + 1, data)
        return self.current


class Migration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.rom = self.home / "megadrive/cart.md"
        self.rom.parent.mkdir()
        self.rom.write_bytes(b"rom")
        self.aa = self.home / "desktop/native/megadrive/12"
        self.bb = self.home / "wolf/native/megadrive/12"
        self.peer = Peer()

    def game(self, root):
        import portable
        self.peer.guard = RomGuard(self.rom)
        sync = portable.Sync(root, self.rom, Cartridge(), self.peer)
        return native.session(root, sync=sync)

    def save(self, root, data):
        with native.session(root) as directory:
            (directory / "cart.srm").write_bytes(data)
        return (root / "current.sav").read_bytes()

    def test_probe_errors_block_migration_and_preserve_current(self):
        for name in ("current.sav", "snapshot.json", "snapshot-scope", "before-snapshots.sav",
                     "pending", "local/xbox.raw", "legacy-server.sav"):
            root = self.home / name / "native/megadrive/12"
            self.peer = Peer()
            before = self.save(root, b"level1")
            self.peer.old = self.save(self.bb, b"legacy") if name == "current.sav" else before
            with self.subTest(name=name), unreadable(root / name), self.assertRaises(OSError), self.game(root):
                self.fail("started despite an unreadable save path")
            self.assertEqual((root / "current.sav").read_bytes(), before)
            self.assertEqual(self.peer.writes, [])

    def test_restore_and_recovery_never_treat_io_error_as_empty(self):
        before = self.save(self.aa, b"level1")
        current = self.aa / "current.sav"
        with unreadable(current), self.assertRaises(OSError), native.session(self.aa):
            self.fail("restored an empty game")
        pending = self.aa / "pending"
        pending.mkdir()
        (pending / "cart.srm").write_bytes(b"level2")
        for path in (pending, self.aa / "local/xbox.raw", current, self.aa / "previous.sav"):
            with self.subTest(path=path), unreadable(path), self.assertRaises(OSError):
                native.recover(self.aa)
            self.assertEqual(current.read_bytes(), before)
            self.assertEqual((pending / "cart.srm").read_bytes(), b"level2")

    def test_dangling_save_links_are_not_missing(self):
        before = self.save(self.aa, b"level1")
        for name in ("snapshot-scope", "snapshot.json", "before-snapshots.sav", "pending", "local/xbox.raw"):
            path = self.aa / name
            path.parent.mkdir(exist_ok=True)
            path.symlink_to(self.home / "missing")
            with self.subTest(name=name), self.assertRaises(ValueError), self.game(self.aa):
                self.fail("ignored a redirected save path")
            self.assertTrue(path.is_symlink())
            path.unlink()
            self.assertEqual((self.aa / "current.sav").read_bytes(), before)
            self.assertEqual(self.peer.writes, [])

    def test_raw_probe_errors_block_import(self):
        root = self.home / "desktop/native/nes/12"
        self.rom = self.home / "nes/cart.nes"
        self.rom.parent.mkdir()
        self.rom.write_bytes(b"rom")
        old = self.home / "desktop/saves/nes/cart.srm"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"level1")
        marker = old.with_suffix(".srm.rommid")
        marker.write_text("12\n")
        for path in (old, marker, old.with_suffix(".rtc")):
            with self.subTest(path=path), unreadable(path), self.assertRaises(OSError), self.game(root):
                self.fail("ignored an unreadable raw save path")
            self.assertFalse((root / "current.sav").exists())
            self.assertEqual(self.peer.writes, [])

    def test_states_only_head_inherits_banks_when_importing_legacy(self):
        import portable
        import test_retrobox_snapshots as wire

        server = wire.Snapshots()
        self.addCleanup(server.doCleanups)
        server.setUp()
        parent = server.current()
        parent["save"] = None
        legacy = self.save(self.aa.with_name("715"), b"level1")
        server.slot("retrobox-v1", "retrobox-megadrive-v1", legacy)

        def written():
            _, body, name, data = server.posts[-1]
            self.assertEqual(body["parent_snapshot_id"], parent["id"])
            self.assertEqual(body["expected_current_id"], parent["id"])
            self.assertNotIn("states", body)
            snap = server.current(data, file_name=name)
            snap.update(id=56, parent_snapshot_id=parent["id"], states=parent["states"])
            server.channel.update(current_snapshot_id=56)
            return 201, snap

        server.reply = written
        root = server.profile / "native/megadrive/715"
        sync = portable.Sync(root, server.rom, Cartridge(), server.client())
        with native.session(root, sync=sync) as view:
            self.assertEqual([post[-1] for post in server.posts], [b"level1"])
            self.assertEqual((view / "cart.srm").read_bytes(), b"level1")
        self.assertEqual(len(server.posts), 1)

    def test_states_only_imports_local_or_allows_first_save_without_legacy(self):
        for system in ("megadrive", "nes"):
            for local in (True, False):
                self.peer = Peer()
                self.peer.current = Head(55, None)
                root = self.home / str(local) / "native" / system / "12"
                self.rom = self.home / system / "cart.rom"
                self.rom.parent.mkdir(exist_ok=True)
                self.rom.write_bytes(b"rom")
                if local:
                    self.save(root, b"level1")
                with self.subTest(system=system, local=local), self.game(root) as view:
                    self.assertEqual(self.peer.writes, [b"level1"] if local else [])
                    if not local:
                        (view / "cart.srm").write_bytes(b"level1")
                self.assertEqual(self.peer.current, Head(56, unit(b"level1")))

    def test_states_only_raw_conflict_and_no_reimport_after_sync(self):
        import portable
        root = self.home / "desktop/native/nes/12"
        self.rom = self.home / "nes/cart.nes"
        self.rom.parent.mkdir()
        self.rom.write_bytes(b"rom")
        self.peer.current = Head(55, None)
        self.peer.old = b"legacy"
        before = self.save(root, b"level1")
        with self.assertRaisesRegex(ValueError, "conflict"), self.game(root):
            self.fail("silently chose a save")
        self.assertEqual((root / "current.sav").read_bytes(), before)
        self.assertEqual(self.peer.writes, [])
        portable.resolve(root, "cloud")
        with self.game(root) as view:
            self.assertEqual((view / "cart.srm").read_bytes(), b"legacy")
        self.peer.current = Head(57, None)
        (root / "current.sav").unlink()
        with self.assertRaisesRegex(ValueError, "missing"), self.game(root):
            self.fail("revived a removed save")
        self.assertEqual(self.peer.writes, [b"legacy"])
        self.assertFalse((root / "current.sav").exists())

    def test_migrate_once_and_round_trip_without_private_wire_format(self):
        self.peer.old = self.save(self.aa, b"level1")
        with self.game(self.aa) as view:
            self.assertEqual((view / "cart.srm").read_bytes(), b"level1")
            self.assertEqual(self.peer.writes, [b"level1"])
            (view / "cart.srm").write_bytes(b"level2")
        with self.game(self.bb) as view:
            self.assertEqual((view / "cart.srm").read_bytes(), b"level2")
            (view / "cart.srm").write_bytes(b"level3")
        with self.game(self.aa) as view:
            self.assertEqual((view / "cart.srm").read_bytes(), b"level3")
        self.assertEqual(self.peer.writes, [b"level1", b"level2", b"level3"])
        self.assertEqual((self.aa / "before-snapshots.sav").read_bytes(), self.peer.old)

    def test_legacy_server_only_migrates_once_and_wrong_game_never_opens(self):
        self.peer.old = self.save(self.aa, b"level1")
        with self.game(self.bb) as view:
            self.assertEqual((view / "cart.srm").read_bytes(), b"level1")
        self.assertEqual(self.peer.writes, [b"level1"])
        self.assertEqual((self.bb / "legacy-server.sav").read_bytes(), self.peer.old)
        self.peer.current = Head(0, None)
        with self.assertRaisesRegex(ValueError, "Wrong game"), self.game(self.bb.with_name("99")):
            self.fail("accepted another game's save")
        self.assertFalse((self.bb.with_name("99") / "pending").exists())

    def test_different_legacy_and_local_need_explicit_choice(self):
        self.peer.old = self.save(self.aa, b"level1")
        before = self.save(self.bb, b"level2")
        with self.assertRaisesRegex(ValueError, "conflict"), self.game(self.bb):
            self.fail("should not play")
        self.assertEqual((self.bb / "current.sav").read_bytes(), before)
        self.assertEqual(self.peer.writes, [])
        import portable
        portable.resolve(self.bb, "cloud")
        with self.game(self.bb) as view:
            self.assertEqual((view / "cart.srm").read_bytes(), b"level1")
        self.assertEqual((self.bb / "before-snapshots.sav").read_bytes(), before)
        self.assertEqual(self.peer.writes, [b"level1"])

    def test_retry_fences_and_stale_choice(self):
        with self.assertRaises(RuntimeError), self.game(self.aa) as view:
            (view / "cart.srm").write_bytes(b"level1")
            self.peer.failed = True
        self.assertFalse((self.aa / "pending").exists())
        self.assertEqual((self.aa.parents[2] / ".snapshot-status").read_text(), "upload")
        self.peer.failed = False
        with self.game(self.aa) as view:
            self.assertEqual(self.peer.writes, [b"level1"])
        with self.assertRaises(RuntimeError), self.game(self.aa) as view:
            (view / "cart.srm").write_bytes(b"level2")
            self.peer.current = Head(2, unit(b"mobile"))
        with self.assertRaisesRegex(ValueError, "conflict"), self.game(self.aa):
            self.fail("divergent progress")
        import portable
        portable.resolve(self.aa, "local")
        self.peer.current = Head(3, unit(b"phone2"))
        with self.assertRaisesRegex(ValueError, "conflict"), self.game(self.aa):
            self.fail("choice no longer current")
        portable.resolve(self.aa, "local")
        with self.game(self.aa) as view:
            self.assertEqual((view / "cart.srm").read_bytes(), b"level2")
        self.assertEqual(self.peer.writes, [b"level1", b"level2"])

    def test_different_account_missing_head_or_truncated_save_preserves_local(self):
        original = self.save(self.aa, b"level1")
        with self.game(self.aa):
            pass
        self.peer.scope = "different user"
        with self.assertRaisesRegex(ValueError, "account"), self.game(self.aa):
            self.fail("different player")
        self.peer.scope = "server-user-file"
        for changed in (Head(0, None), Head(2, None), Head(3, unit(b"x"))):
            self.peer.current = changed
            with self.assertRaises(ValueError), self.game(self.aa):
                self.fail("bad download")
            self.assertEqual((self.aa / "current.sav").read_bytes(), original)
            self.assertFalse((self.aa / "pending").exists())

    def test_cloud_choice_keeps_divergent_progress_past_next_rotation(self):
        with self.game(self.aa) as view:
            (view / "cart.srm").write_bytes(b"level1")
        current = self.save(self.aa, b"level2")
        self.peer.current = Head(2, unit(b"mobile"))
        with self.assertRaisesRegex(ValueError, "conflict"), self.game(self.aa):
            self.fail("conflict")
        import portable
        portable.resolve(self.aa, "cloud")
        with self.game(self.aa) as view:
            self.assertEqual((view / "cart.srm").read_bytes(), b"mobile")
            (view / "cart.srm").write_bytes(b"level4")
        self.assertIn(current, [p.read_bytes() for p in self.aa.glob("conflict-*.sav")])

    def test_receipt_and_scope_corruption_cannot_restart_migration(self):
        with self.game(self.aa) as view:
            (view / "cart.srm").write_bytes(b"level1")
        self.peer.current = Head(0, None)
        receipt = self.aa / "snapshot.json"
        for bad in ("null", "{}", "[]", "{", '{"scope":"server-user-file","state":""}'):
            receipt.write_text(bad)
            with self.assertRaises(ValueError), self.game(self.aa):
                self.fail("malformed sync record")
            self.assertEqual(self.peer.writes, [b"level1"])

    def test_raw_marker_backup_and_autosave_import(self):
        root = self.home / "desktop/native/nes/12"
        self.rom = self.home / "nes/cart.nes"
        self.rom.parent.mkdir()
        self.rom.write_bytes(b"cart")
        old = self.home / "desktop/saves/nes/cart.srm"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"level1")
        marker = old.with_suffix(".srm.rommid")
        for value in ("99\n", "12\n99\n"):
            marker.write_text(value)
            with self.assertRaisesRegex(ValueError, "binding"), self.game(root):
                self.fail("wrong raw save")
        marker.write_text("12\n")
        self.peer.old = b"level1"
        with self.game(root) as view:
            self.assertEqual((view / "cart.srm").read_bytes(), b"level1")
            (view / "cart.srm").write_bytes(b"level2")
        self.assertEqual(old.read_bytes(), b"level1")
        self.assertEqual(self.peer.writes, [b"level1", b"level2"])
        self.peer.current = Head(0, None)
        with self.game(self.home / "wolf/native/nes/12") as view:
            self.assertEqual((view / "cart.srm").read_bytes(), b"level1")


@unittest.skipUnless(find_spec("sigil"), "needs argosy-sigil 2.3.0")
class RomChanges(unittest.TestCase):
    def setUp(self):
        import test_retrobox_snapshots as wire

        self.server = wire.Snapshots()
        self.addCleanup(self.server.doCleanups)
        self.server.setUp()
        self.server.routes["/api/saves?rom_id=715&slot=retrobox-v1"] = []
        self.root = self.server.profile / "native/megadrive/715"
        self.save = self.server.rom.with_suffix(".srm").name
        self.launch = self.enterContext(patch("native.subprocess.run"))
        self.launch.return_value.returncode = 0

    def play(self):
        native.run(self.server.profile, Path("/app"), "megadrive", "715", self.server.rom, online=True)

    def test_browser_uses_verified_server_title_not_local_esde_sanitization(self):
        # ES-DE maps the colon to an underscore, RomM to a dash.
        self.server.current(b"one!" * 2048, file_name="Test- 1 (Rev A) [2026-12-31_01-02-03-004].srm",
                            format="native", emulator="genesis_plus_gx")
        self.play()
        self.launch.assert_called_once()
        self.assertEqual(self.server.posts, [])
        with tempfile.TemporaryDirectory() as tmp:
            native.restore(self.root, Path(tmp))
            self.assertEqual((Path(tmp) / self.save).read_bytes(), b"one!" * 2048)
        self.server.current(b"two!" * 2048, file_name="Other [2026-12-31_01-02-03-004].srm", format="native")
        with self.assertRaisesRegex(ValueError, "name or shape"):
            self.play()
        self.launch.assert_called_once()

    def test_rom_replaced_during_identification_blocks_client(self):
        import savecodec
        codec = savecodec.Codec

        def identify(system, rom):
            result = codec(system, rom)
            self.server.replace_rom()
            return result

        with patch("savecodec.Codec", identify), self.assertRaisesRegex(ValueError, "ROM changed"):
            self.play()
        self.launch.assert_not_called()
        self.assertEqual(self.server.requests, [])

    def test_rom_replaced_during_negotiation_blocks_migration_and_launch(self):
        with native.session(self.root) as view:
            (view / self.save).write_bytes(b"level1")

        def channels():
            self.server.replace_rom()
            return [self.server.channel]

        self.server.routes[self.server.feed] = channels
        with self.assertRaisesRegex(ValueError, "ROM changed"):
            self.play()
        self.launch.assert_not_called()
        self.assertEqual(self.server.posts, [])
        self.assertFalse((self.root / "snapshot-scope").exists())

    def test_rom_edited_during_retroarch_setup_blocks_launch(self):
        write = Path.write_text

        def configure(path, text):
            if path.name == "retroarch.cfg":
                self.server.rom.write_bytes(b"edit")
            return write(path, text)

        with patch.object(Path, "write_text", configure), self.assertRaisesRegex(ValueError, "ROM changed"):
            self.play()
        self.launch.assert_not_called()
        self.assertEqual(self.server.posts, [])

    def test_rom_replaced_during_play_keeps_changes_pending_even_on_retry(self):
        def play(command, **kwargs):
            self.assertEqual(command[-1], self.server.rom)
            (self.root / "pending" / self.save).write_bytes(b"level2")
            self.server.replace_rom()
            return self.launch.return_value

        self.launch.side_effect = play
        with self.assertRaisesRegex(ValueError, "ROM changed"):
            self.play()
        self.server.rom.write_bytes(b"game")
        with self.assertRaisesRegex(ValueError, "Interrupted save"):
            self.play()
        self.launch.assert_called_once()
        self.assertFalse((self.root / "current.sav").exists())
        self.assertEqual((self.root / "pending" / self.save).read_bytes(), b"level2")
        self.assertEqual(self.server.posts, [])


@unittest.skipUnless(find_spec("sigil"), "needs argosy-sigil 2.3.0")
class Launcher(unittest.TestCase):
    def test_ps2_from_legacy_to_default_then_mobile_change_to_wolf(self):
        import sigil
        import test_retrobox_snapshots as wire
        from test_retrobox_savecodec import iso

        server = wire.Snapshots()
        self.addCleanup(server.doCleanups)
        server.setUp()
        rom = server.profile / "Game.iso"
        rom.write_bytes(iso(b"SYSTEM.CNF", b"BOOT2 = cdrom0:\\SLUS_999.99;1\r\n"))
        server.game.update(fs_name=rom.name, platform_slug="ps2", platform_fs_slug="ps2")
        server.file.update(file_name=rom.name, file_size_bytes=rom.stat().st_size)
        game = sigil.result_from_id("ps2", "SLUS-99999")
        android = server.profile / "mobile"
        slot = android / "memcards/Mcd001.ps2/BASLUS-99999TEST/data.bin"
        slot.parent.mkdir(parents=True)
        slot.write_bytes(b"progress A")
        first = sigil.collect(game, "pcsx2_standalone", rom.name, android)
        root = server.profile / "native/ps2/715"
        with native.session(root) as view:
            (view / "Mcd001.ps2").write_bytes(first.data)
        original = (root / "current.sav").read_bytes()
        server.slot("retrobox-v1", "retrobox-ps2-v1", original)

        def written():
            _, body, name, payload = server.posts[-1]
            self.assertEqual(name, "Game.ps2")
            self.assertEqual(body["save"]["format"], "neutral")
            self.assertTrue(payload.startswith(b"Sony PS2 Memory Card Format "))
            self.assertIn(b"progress A", payload)
            # RomM hashing._identity falls back to the file hash when
            # Sigil has no platform-specific identity rule (PS2).
            identity = wire.md5(payload)
            snap = server.current(payload, file_name=name, identity_hash=identity)
            snap["states"] = {}
            return 201, snap

        server.reply = written
        played = []

        def emulator(system, exe, image, home, work, view, **kwargs):
            played.append((view / "Mcd001.ps2").read_bytes())
            return 0

        self.enterContext(patch("gamepads.detect", return_value=[(0, "pad")]))
        self.enterContext(patch("firmware.ensure"))
        self.enterContext(patch("discs.run", side_effect=emulator))
        native.run(server.profile, Path("/app"), "ps2", "715", rom, online=True)
        self.assertEqual((root / "before-snapshots.sav").read_bytes(), original)
        self.assertEqual(len(server.posts), 1)
        slot.write_bytes(b"progress B")
        second = sigil.collect(game, "pcsx2_standalone", rom.name, android)
        snap = server.current(second.data, file_name=second.artifact, identity_hash=wire.md5(second.data))
        snap.update(id=56, parent_snapshot_id=55)
        server.channel.update(current_snapshot_id=56)
        wolf = server.profile / "wolf"
        settings = wolf / "ES-DE/settings/es_settings.xml"
        settings.parent.mkdir(parents=True)
        settings.write_bytes(server.xml.read_bytes())
        native.run(wolf, Path("/app"), "ps2", "715", rom, online=True)
        self.assertIn(b"progress A", played[0])
        self.assertIn(b"progress B", played[1])
        self.assertEqual(len(server.posts), 1)
        self.assertEqual((wolf / ".snapshot-status").read_text(), "ok")
