"""Wire-level tests against an isolated RomM 5.5.1 fixture."""
import hashlib
import io
import json
import sys
import tempfile
import threading
import unittest
import zipfile
import zlib
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

BOX = Path(__file__).resolve().parents[1] / "modules/repo/retrobox"
sys.path.insert(0, str(BOX))
from snapshots import Client, Head, Unit


def md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


class Snapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.profile = Path(tmp.name)
        self.rom = self.profile / "Test_ 1 (Rev A).md"
        self.rom.write_bytes(b"game")
        self.file: dict = {"id": 41, "rom_id": 715, "file_name": "Test: 1 (Rev A).md", "file_size_bytes": 4,
                           "missing_from_fs": False, "category": "game", "is_top_level": True, "sha1_hash": None}
        self.game = {"id": 715, "fs_name": self.file["file_name"], "platform_slug": "genesis-slash-megadrive",
                     "platform_fs_slug": "genesis", "has_simple_single_file": True, "has_multiple_files": False,
                     "missing_from_fs": False, "channel_file_id": 41, "files": [self.file]}
        self.token = uuid4().hex
        self.device = str(uuid4())
        self.routes: dict = {"/api/users/me": {"id": 3}, "/api/roms/715": self.game}
        self.feed = f"/api/channels?rom_file_id=41&device_id={self.device}"
        self.channel: dict = {
            "id": str(uuid4()), "rom_id": 715, "rom_file_id": 41, "label": "Default", "is_own": True,
            "is_hardcore": False, "is_public": False, "current_snapshot_id": None, "current": None,
        }
        self.routes[self.feed] = [self.channel]
        self.requests = []
        self.posts = []
        self.reply = lambda: (500, {})
        test = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                test.requests.append((self.command, self.path))
                if self.headers.get("Authorization") != "Bearer " + test.token:
                    self.send_error(401)
                    return
                if not self.path.startswith("/paired/api/"):
                    self.send_error(404)
                    return
                status = 200
                if self.command == "POST":
                    if self.path != f"/paired/api/snapshots?device_id={test.device}":
                        self.send_error(404)
                        return
                    raw = self.rfile.read(int(self.headers["Content-Length"]))
                    msg = BytesParser(policy=default).parsebytes(self.headers.as_bytes() + raw)
                    manifest, save = msg.iter_parts()
                    fields = [p.get_param("name", header="content-disposition") for p in (manifest, save)]
                    info = manifest.get_payload(decode=True)
                    assert isinstance(info, bytes)
                    test.posts.append((fields, json.loads(info),
                                       save.get_filename(), save.get_payload(decode=True)))
                    status, result = test.reply()
                else:
                    result = test.routes.get(self.path.removeprefix("/paired"), 404)
                    if callable(result):
                        result = result()
                if isinstance(result, int):
                    self.send_error(result)
                    return
                binary = isinstance(result, bytes)
                payload = result if binary else json.dumps(result).encode()
                self.send_response(status)
                if status == 307:
                    self.send_header("Location", "/paired/api/elsewhere")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Content-Type", "application/octet-stream" if binary else "application/json")
                self.end_headers()
                self.wfile.write(payload)

            do_POST = do_GET

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.xml = self.profile / "ES-DE/settings/es_settings.xml"
        self.xml.parent.mkdir(parents=True)
        self.xml.write_text(
            f'<string name="RomMServerURL" value="http://127.0.0.1:{server.server_port}/paired/"/>\n'
            f'<string name="RomMToken" value="{self.token}"/>\n'
            f'<string name="RomMServerDeviceIdentifier" value="{self.device}"/>\n'
        )

    def client(self):
        return Client(self.profile, "megadrive", 715, self.rom, "genesis_plus_gx")

    def test_same_size_local_swap_changes_scope_without_server_hashes(self):
        self.file.update(md5_hash="", crc_hash=None)
        scope = self.client().scope
        self.rom.write_bytes(b"swap")
        self.assertNotEqual(self.client().scope, scope)

    def replace_rom(self):
        replacement = self.profile / "replacement.md"
        replacement.write_bytes(b"swap")
        replacement.replace(self.rom)

    def test_rom_replaced_while_hashing_is_not_bound(self):
        import snapshots
        hashes = snapshots._rom_hashes

        def replace(chunks, record):
            self.replace_rom()
            return hashes(chunks, record)

        with patch("snapshots._rom_hashes", replace), self.assertRaisesRegex(ValueError, "ROM changed"):
            self.client()

    def test_rom_replaced_during_upload_preflight_never_posts(self):
        client = self.client()
        self.current()
        base = client.head()

        def download():
            self.replace_rom()
            return b"mobile"

        self.routes["/api/saves/88/content?optimistic=false"] = download
        with self.assertRaisesRegex(ValueError, "ROM changed"):
            client.push(base, Unit("save.sram", b"new", md5(b"new"), "single"))
        self.assertEqual(self.posts, [])

    def test_verifies_all_available_file_hashes_streaming(self):
        data = (1 << 20) * b"a" + b"tail"
        self.rom.write_bytes(data)
        self.file.update(file_size_bytes=len(data), sha1_hash=hashlib.sha1(data).hexdigest().upper(),
                         md5_hash=md5(data), crc_hash=f"{zlib.crc32(data):08x}")
        self.client()
        for field, wrong in [("sha1_hash", "0" * 40), ("md5_hash", "0" * 32), ("crc_hash", "0" * 8),
                             ("sha1_hash", 0), ("md5_hash", "bad")]:
            self.routes["/api/roms/715"] = self.game | {"files": [self.file | {field: wrong}]}
            with self.subTest(field=field, wrong=wrong), self.assertRaises(ValueError):
                self.client()

    def test_zip_scan_may_include_companions_but_must_include_the_game(self):
        self.rom = self.rom.with_suffix(".zip")
        self.game["fs_name"] = self.file["file_name"] = self.rom.name
        with zipfile.ZipFile(self.rom, "w") as archive:
            archive.writestr("notes.txt", b"documentation")
            archive.writestr("folder/cart.md", b"game")
        note = {"name": "notes.txt", "size": 13, "md5_hash": md5(b"documentation")}
        cart = {"name": "folder/cart.md", "size": 4, "md5_hash": md5(b"game")}
        self.file.update(file_size_bytes=self.rom.stat().st_size, archive_members=[cart, note],
                         sha1_hash=hashlib.sha1(b"gamedocumentation").hexdigest())
        scope = self.client().scope
        self.file["archive_members"] = [cart | {"md5_hash": md5(b"swap")}, note]
        with self.assertRaises(ValueError):
            self.client()
        self.file.update(archive_members=[cart], sha1_hash=hashlib.sha1(b"game").hexdigest())
        self.assertEqual(self.client().scope, scope)
        self.file.update(archive_members=[note], sha1_hash=hashlib.sha1(b"documentation").hexdigest())
        with self.assertRaises(ValueError):
            self.client()

    def test_zip_rom_verifies_unpacked_cart_not_container_and_binds_local_archive(self):
        self.rom = self.rom.with_suffix(".ZIP")
        self.game["fs_name"] = self.file["file_name"] = self.rom.name
        with zipfile.ZipFile(self.rom, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("cart.md", b"game")
            archive.comment = b"one"
        self.file.update(file_size_bytes=self.rom.stat().st_size, sha1_hash=hashlib.sha1(b"game").hexdigest())
        scope = self.client().scope
        with zipfile.ZipFile(self.rom, "a") as archive:
            archive.comment = b"two"
        self.assertNotEqual(self.client().scope, scope)
        self.file["archive_members"] = [{"name": "cart.md", "size": 4, "md5_hash": md5(b"game")}]
        self.client()
        for member in [{}, {"name": "cart.md", "size": 4, "md5_hash": md5(b"swap")}]:
            self.routes["/api/roms/715"] = self.game | {"files": [self.file | {"archive_members": [member]}]}
            with self.subTest(member=member), self.assertRaises(ValueError):
                self.client()
        self.routes["/api/roms/715"] = self.game
        self.file["sha1_hash"] = hashlib.sha1(b"swap").hexdigest()
        with self.assertRaises(ValueError):
            self.client()
        self.file.update(archive_members=None, sha1_hash=hashlib.sha1(self.rom.read_bytes()).hexdigest())
        self.client()  # RomM's raw fallback after unsuccessful member scanning.

    def test_chd_file_digest_is_distinct_from_embedded_v5_disc_hash(self):
        rom = self.profile / "Game.chd"
        disc = bytes(range(20))
        data = b"MComprHD" + (124).to_bytes(4) + (5).to_bytes(4) + bytes(68) + disc + bytes(20)
        rom.write_bytes(data)
        self.game.update(platform_slug="ps2", platform_fs_slug="ps2", fs_name=rom.name)
        self.file.update(file_name=rom.name, file_size_bytes=len(data), chd_sha1_hash=disc.hex(),
                         sha1_hash=hashlib.sha1(data).hexdigest(), ra_hash=md5(b"other"))
        Client(self.profile, "ps2", 715, rom, "pcsx2_standalone")
        self.file["chd_sha1_hash"] = "0" * 40
        with self.assertRaises(ValueError):
            Client(self.profile, "ps2", 715, rom, "pcsx2_standalone")
        self.file.update(chd_sha1_hash=disc.hex(), sha1_hash=disc.hex())
        with self.assertRaises(ValueError):
            Client(self.profile, "ps2", 715, rom, "pcsx2_standalone")

    def test_file_binding_scope_survives_pairing_refresh_not_account_or_file_change(self):
        scope = self.client().scope
        self.assertTrue(scope)
        self.assertNotIn(self.token, scope)
        old = self.token
        self.token = uuid4().hex
        self.xml.write_text(self.xml.read_text().replace(old, self.token).replace(self.device, str(uuid4())))
        self.assertEqual(scope, self.client().scope)
        self.routes["/api/users/me"] = {"id": 4}
        self.assertNotEqual(scope, self.client().scope)
        self.routes["/api/users/me"] = {"id": 3}
        self.file["id"] = self.game["channel_file_id"] = 42
        self.assertNotEqual(scope, self.client().scope)

    def test_rejects_another_version_bad_link_and_unavailable_game(self):
        for fields in [{"id": 714}, {"channel_file_id": 42}, {"files": [self.file, self.file]},
                       {"platform_slug": "gb", "platform_fs_slug": "gb"}, {"missing_from_fs": True},
                       {"fs_name": "Test: 1 (Rev B).md"}, {"has_multiple_files": True}, {"files": []},
                       {"files": [self.file | {"file_size_bytes": 5}]}, {"files": [self.file | {"rom_id": 2}]},
                       {"files": [self.file | {"category": "manual"}]}, {"files": [self.file | {"id": True}]}]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.routes["/api/roms/715"] = self.game | fields
                self.client()
        self.routes["/api/roms/715"] = self.game
        self.rom = self.rom.rename(self.rom.with_name("Test_ 1 (Rev B).md"))
        with self.assertRaises(ValueError):
            self.client()

    def test_malformed_reply_and_incomplete_pairing_fail_closed(self):
        for value in [None, {}, [3], {"id": True}, {"id": "3"}, b"<html>login</html>"]:
            self.routes["/api/users/me"] = value
            with self.assertRaises(ValueError):
                self.client()
        self.routes["/api/users/me"] = {"id": 3}
        self.xml.write_text(self.xml.read_text().replace(self.device, ""))
        with self.assertRaises(ValueError):
            self.client()

    def current(self, data=b"mobile", **fields):
        self.routes["/api/saves/88/content?optimistic=false"] = data
        save = {"id": 88, "file_name": "save [2026-07-14_01-02-03].sram", "file_size_bytes": len(data),
                "content_hash": md5(data), "identity_hash": md5(data), "shape": "SINGLE", "format": "neutral",
                "emulator": "libretro", "core": "genesis_plus_gx", "download_path": "https://other.invalid/raw"}
        save.update(fields)
        snap = {"id": 55, "kind": "channel", "channel_id": self.channel["id"], "rom_id": 715,
                "parent_snapshot_id": None, "is_hardcore": False, "save": save,
                "states": {"android": {"auto": {"id": 20, "content_hash": md5(b"state")}}}}
        self.channel.update(current_snapshot_id=55, current=snap)
        return snap

    def test_distinguishes_no_channel_empty_and_states_only_from_a_save(self):
        client = self.client()
        self.routes[self.feed] = []
        self.assertEqual(client.head(), Head(0, None))
        self.routes[self.feed] = [self.channel, self.channel | {"id": str(uuid4()), "label": "Other"}]
        self.assertEqual(client.head(), Head(0, None))
        self.current()["save"] = None
        self.assertEqual(client.head(), Head(55, None))
        self.current()
        self.assertEqual(client.head(), Head(55, Unit("save.sram", b"mobile", md5(b"mobile"), "single")))
        self.assertEqual(self.requests[-1], ("GET", "/paired/api/saves/88/content?optimistic=false"))

    def test_rejects_ambiguous_detached_hardcore_or_malformed_heads(self):
        client = self.client()
        snap = self.current()
        feed = self.channel
        for channels in [{}, [feed, feed | {"id": str(uuid4()), "label": "default"}],
                         *([feed | fields] for fields in [{"id": "bad"}, {"is_own": 1}, {"is_own": False}, {"is_public": True},
                            {"rom_id": 73}, {"rom_file_id": 83}, {"is_hardcore": True},
                            {"current_snapshot_id": 57}, {"current": None}]),
                         *([feed | {"current": snap | fields}] for fields in [{"id": 0}, {"rom_id": 12},
                            {"kind": "branch"}, {"channel_id": str(uuid4())}, {"is_hardcore": True},
                            {"states": None}])]:
            with self.subTest(channels=channels), self.assertRaises(ValueError):
                self.routes[self.feed] = channels
                client.head()

    def test_rejects_corrupt_truncated_and_unsafe_save_metadata(self):
        client = self.client()
        for fields in [{"id": 0}, {"file_name": "../bad"}, {"file_size_bytes": 7}, {"file_size_bytes": 0},
                       {"file_size_bytes": 1 << 32}, {"shape": "FOLDER"}, {"shape": "MULTI"},
                       {"format": "other"}, {"identity_hash": None}, {"content_hash": md5(b"bad")}]:
            with self.subTest(fields=fields), self.assertRaises((ValueError, RuntimeError)):
                self.current(**fields)
                client.head()

    def test_multi_uses_romm_entry_hash_not_archive_or_sigil_identity(self):
        client = self.client()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("top.bin", bytes(range(3)))
            archive.writestr("inner/b.txt", b"beta")
            archive.writestr("inner/a.txt", b"alpha")
        data = buf.getvalue()
        # RomM test_zip_hash_pinned_mixed, reordered and repacked.
        self.current(data, shape="MULTI", content_hash="8cf6bb36a82a5ee4d7d15fc98599908d", identity_hash=md5(b"sigil"))
        unit = client.head().unit
        assert unit is not None
        self.assertEqual((unit.data, unit.shape, unit.identity), (data, "multi", md5(b"sigil")))
        self.current(data, shape="MULTI", content_hash=md5(data))
        with self.assertRaises(ValueError):
            client.head()

    def test_append_fences_on_parent_leaving_android_states_to_inherit(self):
        client = self.client()
        self.current()
        base = client.head()
        data = b"desktop\r\n\0\xff"
        unit = Unit("save.sram", data, md5(data), "single")

        def written():
            snap = self.current(data)
            snap.update(id=56, parent_snapshot_id=55)
            self.channel.update(current_snapshot_id=56)
            return 201, snap

        self.reply = written
        result = client.push(base, unit)
        self.assertEqual(result.id, 56)
        assert result.unit is not None
        self.assertEqual(result.unit.data, data)
        self.assertEqual(self.posts, [(["manifest", "save"], {
            "channel_id": self.channel["id"], "rom_file_id": 41, "parent_snapshot_id": 55,
            "expected_current_id": 55, "is_hardcore": False, "emulator": "retroarch", "core": "genesis_plus_gx",
            "save": {"shape": "SINGLE", "format": "neutral", "hash": md5(data)},
        }, "save.sram", data)])
        self.assertEqual(self.requests[-2:], [("GET", "/paired" + self.feed),
                                              ("GET", "/paired/api/saves/88/content?optimistic=false")])

    def test_first_push_binds_empty_channel_or_creates_default_with_explicit_null_fence(self):
        unit = Unit("save.sram", b"start", md5(b"start"), "single")
        for present in [True, False]:
            self.channel.update(current=None, current_snapshot_id=None)
            self.routes[self.feed] = [self.channel] if present else []
            client = self.client()
            base = client.head()
            existing_id = self.channel["id"]

            def written():
                self.channel["id"] = self.posts[-1][1]["channel_id"]
                self.routes[self.feed] = [self.channel]
                snap = self.current(unit.data)
                snap["states"] = {}
                return 201, snap

            self.reply = written
            self.assertEqual(client.push(base, unit).id, 55)
            body = self.posts[-1][1]
            self.assertIsNone(body["expected_current_id"])
            self.assertIsNone(body["parent_snapshot_id"])
            if present:
                self.assertEqual(body["channel_id"], existing_id)
                self.assertNotIn("label", body)
            else:
                self.assertNotEqual(body["channel_id"], existing_id)
                self.assertEqual(body["label"], "default")

    def test_stale_or_unsafe_push_never_writes(self):
        self.current()["save"] = None
        client = self.client()
        unit = Unit("save.sram", b"safe", md5(b"safe"), "single")
        base = client.head()
        for stale in [Head(0, None), Head(54, None), Head(55, unit)]:
            with self.assertRaises((RuntimeError, ValueError)):
                client.push(stale, unit)
        for name in ["bad\r\nX-Key: contents", 'bad"name', "../bad"]:
            with self.assertRaises(ValueError):
                client.push(base, Unit(name, unit.data, unit.identity, unit.shape))
        self.assertEqual(self.posts, [])

    def test_post_conflict_or_credential_redirect_no_retry_no_leak(self):
        client = self.client()
        unit = Unit("save.sram", b"safe", md5(b"safe"), "single")
        for status in [409, 307, 401]:
            self.reply = lambda status=status: (status, {"detail": self.token})
            with self.assertRaisesRegex(RuntimeError, str(status)) as raised:
                client.push(client.head(), unit)
            self.assertNotIn(self.token, str(raised.exception))
        self.assertEqual(len(self.posts), 3)

    def test_readback_rejects_wrong_parent_changed_save_and_dropped_states(self):
        unit = Unit("save.sram", b"new", md5(b"new"), "single")
        for mismatch in ["parent", "data", "identity", "states", "id", "channel", "name"]:
            client = self.client()
            self.current()["save"] = None
            base = client.head()

            def written(mismatch=mismatch):
                snap = self.current(b"bad" if mismatch == "data" else unit.data)
                snap.update(id=56, parent_snapshot_id=54 if mismatch == "parent" else 55)
                if mismatch == "states":
                    snap["states"] = {}
                if mismatch == "name":
                    snap["save"]["file_name"] = "foreign.sram"
                if mismatch == "identity":
                    snap["save"]["identity_hash"] = md5(b"other")
                self.channel.update(current_snapshot_id=56)
                if mismatch == "channel":
                    self.channel["id"] = snap["channel_id"] = str(uuid4())
                return 201, snap | {"id": 57} if mismatch == "id" else snap

            self.reply = written
            with self.subTest(mismatch=mismatch), self.assertRaises((RuntimeError, ValueError)):
                client.push(base, unit)

    def test_removes_only_romms_version_tag_for_sigil(self):
        self.current(file_name="Test (USA) [a] [2026-07-24 12-04-52-733].ps2")
        unit = self.client().head().unit
        assert unit is not None
        self.assertEqual(unit.name, "Test (USA) [a].ps2")

    def slot(self, slot, emulator, data):
        self.routes["/api/saves/61/content?optimistic=false"] = data
        rows = [{"id": 61, "rom_id": 715, "user_id": 3, "missing_from_fs": False, "file_size_bytes": len(data),
                 "content_hash": md5(data), "slot": slot, "emulator": emulator,
                 "updated_at": "2026-08-02T03:00:00+00:00"}]
        self.routes[f"/api/saves?rom_id=715&slot={slot}"] = rows
        return rows

    def test_legacy_lookups_fence_empty_and_states_only_heads_without_downloading_new_save(self):
        native = self.client()
        self.game.update(platform_slug="nes", platform_fs_slug="nes", fs_name="Game.nes")
        self.file["file_name"] = "Game.nes"
        raw = Client(self.profile, "nes", 715, self.rom.rename(self.profile / "Game.nes"), "fceumm")
        for client, lookup, slot, emulator, data in (
            (native, native.legacy, "retrobox-v1", "retrobox-megadrive-v1", b"RBX1 megadrive 715\nold"),
            (raw, raw.autosave, "autosave", "fceumm", b"sram"),
        ):
            with self.subTest(slot=slot):
                rows = self.slot(slot, emulator, data)
                self.routes[self.feed] = []
                client.head()
                self.routes[self.feed] = [self.channel]
                self.channel.update(current=None, current_snapshot_id=None)
                with self.assertRaisesRegex(RuntimeError, "changed"):
                    lookup()
                client.head()
                self.channel["id"] = str(uuid4())
                with self.assertRaisesRegex(RuntimeError, "changed"):
                    lookup()
                client.head()
                snap = self.current()
                snap["save"] = None
                with self.assertRaisesRegex(RuntimeError, "changed"):
                    lookup()
                client.head()
                snap["held_by"] = []  # Other devices can refresh without changing this snapshot.
                self.assertEqual(lookup(), data)
                snap["id"] = self.channel["current_snapshot_id"] = 56
                with self.assertRaisesRegex(RuntimeError, "changed"):
                    lookup()
                client.head()
                rows.clear()
                self.current()
                with self.assertRaisesRegex(RuntimeError, "changed"):
                    lookup()
                self.assertNotIn(("GET", "/paired/api/saves/88/content?optimistic=false"), self.requests)

    def test_empty_legacy_response_cannot_hide_snapshot_arriving_during_lookup(self):
        client = self.client()
        client.head()

        def arriving():
            self.current()
            return []

        self.routes["/api/saves?rom_id=715&slot=retrobox-v1"] = arriving
        with self.assertRaisesRegex(RuntimeError, "changed"):
            client.legacy()

    def test_legacy_uses_latest_verified_provider_save_not_order_or_largest_id(self):
        client = self.client()
        data = b"RBX1 megadrive 715\nopaque"
        rows = self.slot("retrobox-v1", "retrobox-megadrive-v1", data)
        rows.insert(0, rows[0] | {"id": 69, "updated_at": "2026-08-02T04:00:00+02:00"})
        rows.append(rows[0] | {"id": 71, "emulator": "other", "updated_at": "2027-02-01T02:00:00Z"})
        self.assertEqual(client.legacy(), data)
        rows.clear()
        self.assertIsNone(client.legacy())
        self.assertFalse(self.posts)

    def test_bad_latest_never_falls_back_to_an_older_legacy_save(self):
        client = self.client()
        data = b"RBX1 megadrive 715\nopaque"
        for fields in [{"missing_from_fs": True}, {"content_hash": md5(b"wrong")}, {"rom_id": 716},
                       {"user_id": 4}, {"updated_at": ""}, {"slot": "other"},
                       {"core": "genesis_plus_gx"}, {"core": ""}, {"core": 1}]:
            rows = self.slot("retrobox-v1", "retrobox-megadrive-v1", data)
            rows.append(rows[0] | {"id": 62, "updated_at": "2026-01-01T03:00:00Z"})
            rows[0].update(fields)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                client.legacy()
        self.slot("retrobox-v1", "retrobox-megadrive-v1", b"RBX1 megadrive 718\nwrong id")
        with self.assertRaises(ValueError):
            client.legacy()

    def test_raw_autosave_only_for_matching_browser_core_before_first_head(self):
        self.assertIsNone(self.client().autosave())  # Native provider, not browser SRAM.
        self.game.update(platform_slug="nes", platform_fs_slug="nes", fs_name="Game.nes")
        self.file["file_name"] = "Game.nes"
        rom = self.rom.rename(self.profile / "Game.nes")
        client = Client(self.profile, "nes", 715, rom, "fceumm")
        rows = self.slot("autosave", "fceumm", b"sram")
        rows.append(rows[0] | {"id": 63, "emulator": "nestopia", "updated_at": "2027-01-01T00:00:00Z"})
        self.assertEqual(client.autosave(), b"sram")
        rows[0]["core"] = None
        self.assertEqual(client.autosave(), b"sram")
        rows[0]["core"] = "fceumm"
        self.assertEqual(client.autosave(), b"sram")
        rows[0]["core"] = "nestopia"
        with self.assertRaises(ValueError):
            client.autosave()
        rows.pop(0)
        self.assertIsNone(client.autosave())
        self.slot("autosave", "fceumm", b"other")
        self.current()
        self.assertIsNone(client.autosave())

    def test_folder_shaped_argosy_archives_roundtrip_as_multi(self):
        client = self.client()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("PSP000001/data.bin", b"slot")
        data = buf.getvalue()
        digest = md5(f"PSP000001/data.bin:{md5(b'slot')}".encode())
        unit = Unit("slot.zip", data, md5(b"slot"), "multi")

        def written():
            snap = self.current(data, shape="FOLDER", file_name="slot [2026-01-01_00-00-00].zip",
                                content_hash=digest, identity_hash=unit.identity)
            snap["states"] = {}
            return 201, snap

        self.reply = written
        self.assertEqual(client.push(client.head(), unit).unit, unit)
        self.assertEqual(self.posts[0][1]["save"], {"hash": digest, "shape": "FOLDER", "format": "neutral"})

    def test_unverifiable_banks_and_changed_empty_channel_are_not_writable(self):
        client = self.client()
        base = client.head()
        self.channel["id"] = str(uuid4())
        with self.assertRaises((ValueError, RuntimeError)):
            client.push(base, Unit("save.sram", b"data", md5(b"data"), "single"))
        self.assertFalse(self.posts)
        for states in [{"Android": None}, {"android": {"auto": {"id": 25, "content_hash": None}}}]:
            self.current()["states"] = states
            with self.assertRaises(ValueError):
                client.head()

    def test_rejects_unsafe_archive_before_forwarding_to_codec(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("../bad", b"save")
        digest = md5(f"../bad:{md5(b'save')}".encode())
        self.current(buf.getvalue(), shape="MULTI", content_hash=digest)
        with self.assertRaises(ValueError):
            self.client().head()

    def test_native_emulator_is_not_reported_as_retroarch(self):
        self.game.update(platform_slug="ps2", platform_fs_slug="ps2", fs_name="Game.iso")
        self.file["file_name"] = "Game.iso"
        rom = self.rom.rename(self.profile / "Game.iso")
        client = Client(self.profile, "ps2", 715, rom, "pcsx2_standalone")
        unit = Unit("Game.ps2", b"card", md5(b"card"), "single")

        def written():
            snap = self.current(unit.data, file_name="Game [2026-07-24_12-04-52].ps2")
            snap["states"] = {}
            return 201, snap

        self.reply = written
        self.assertEqual(client.push(client.head(), unit).unit, unit)
        self.assertEqual(self.posts[0][1]["emulator"], "pcsx2")
        self.assertEqual(self.posts[0][1]["core"], "pcsx2_standalone")

    def test_mismatched_native_core_is_not_a_neutral_unit(self):
        self.current(format="native", core="another_engine")
        with self.assertRaises(ValueError):
            self.client().head()

    def test_normalization_applies_to_download_preflight_and_upload_verification(self):
        self.game.update(platform_slug="ps2", platform_fs_slug="ps2", fs_name="Game.iso")
        self.file["file_name"] = "Game.iso"
        rom = self.rom.rename(self.profile / "Game.iso")
        client = Client(self.profile, "ps2", 715, rom, "pcsx2_standalone")
        self.current(b"old card", file_name="Game.ps2")
        seen = []

        def normalize(unit):
            seen.append(unit.identity)
            return Unit(unit.name, unit.data, md5(b"logical:" + unit.data), unit.shape)

        client.normalize = normalize
        base = client.head()
        self.assertEqual(base.unit, Unit("Game.ps2", b"old card", md5(b"logical:old card"), "single"))
        unit = Unit("Game.ps2", b"new card", md5(b"logical:new card"), "single")

        def written():
            snap = self.current(unit.data, file_name="Game.ps2")
            snap.update(id=56, parent_snapshot_id=55)
            self.channel.update(current_snapshot_id=56)
            return 201, snap

        self.reply = written
        self.assertEqual(client.push(base, unit), Head(56, unit))
        self.assertEqual(self.posts[0][1]["save"]["hash"], md5(b"new card"))
        self.assertEqual(seen, [md5(b"old card"), md5(b"old card"), md5(b"new card")])
        self.current(content_hash=md5(b"wrong"))
        with self.assertRaises(ValueError):
            client.head()
        self.assertEqual(len(seen), 3)
