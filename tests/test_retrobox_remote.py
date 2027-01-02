"""Exercise the desktop install protocol without a paired account or real games."""
import fcntl
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

BOX = Path(__file__).resolve().parents[1] / "modules/repo/retrobox"
sys.path.insert(0, str(BOX))


class Queue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.library = root / "roms"
        self.library.mkdir()
        self.profile = root / "retrobox"
        self.xml = self.profile / "ES-DE/settings/es_settings.xml"
        self.xml.parent.mkdir(parents=True)
        (self.profile / ".session").touch()
        self.device = str(uuid4())
        self.route = f"/api/devices/{self.device}"
        self.queue = self.route + "/installs"
        self.cap = {"other": True}
        self.claim_error = None
        self.jobs = []
        self.reports = []
        self.reported = threading.Event()
        self.pages: dict = {}
        self.rom: dict = {"id": 90, "platform_id": 7, "platform_slug": "ps2", "platform_fs_slug": "ps2",
                    "has_simple_single_file": True, "has_multiple_files": False,
                    "fs_name": "Test #1.iso", "missing_from_fs": False,
                    "user_collections": [{"id": 3, "is_smart": False}],
                    "files": [{"id": 109, "rom_id": 90, "file_name": "Test #1.iso",
                               "file_size_bytes": 9, "is_top_level": True,
                               "category": "game", "missing_from_fs": False}]}
        self.content = "/api/roms/109/files/content/Test%20%231.iso"
        self.data = b"demo-disc"
        self.companions = {}
        self.store = Mock(side_effect=self.consume)
        self.seen = []
        self.auth = uuid4().hex
        self.options: dict = {"systems": ["ps2"], "collectionId": None, "library": str(self.library)}
        test = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                size = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(size)) if size else None
                if self.headers.get("Authorization") != "Bearer " + test.auth:
                    self.send_error(401)
                    return
                test.seen.append((self.command, self.path, body))
                result = test.handle(self.command, self.path, body)
                if isinstance(result, int):
                    self.send_error(result)
                    return
                binary = isinstance(result, bytes)
                payload = result if binary else json.dumps(result).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream" if binary else "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                # Don't terminate the test worker while its receipt is still being sent.
                if self.command == "PUT" and self.path.startswith(test.queue + "/"):
                    test.reported.set()

            do_POST = do_PUT = do_GET

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(self.http.server_close)
        thread = threading.Thread(target=self.http.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.http.shutdown)
        self.xml.write_text(
            '<?xml version="1.0"?>\n'
            f'<string name="RomMServerURL" value="http://127.0.0.1:{self.http.server_port}"/>\n'
            f'<string name="RomMToken" value="{self.auth}"/>\n'
            f'<string name="RomMServerDeviceIdentifier" value="{self.device}"/>\n'
        )

    def handle(self, method, path, body):
        if path == self.route:
            if method == "PUT":
                self.cap = body["capabilities"]
            return {"id": self.device, "capabilities": self.cap}
        if (method, path) == ("POST", self.queue + "/claim"):
            return self.claim_error or self.jobs
        if (method, path) == ("GET", self.queue):
            return self.jobs
        if path == "/api/roms/90":
            return self.rom
        if method == "GET" and path.startswith("/api/roms?"):
            offset = int(parse_qs(urlsplit(path).query)["offset"][0])
            return self.pages.get(offset, {"total": 1, "items": [self.rom]})
        if path in self.companions:
            return self.companions[path]
        if path == self.content:
            return self.data
        if method == "PUT" and path.startswith(self.queue + "/"):
            job = next(j for j in self.jobs if path == self.queue + "/" + j["id"])
            self.jobs.remove(job)
            self.reports.append(body)
            return {**job, **body}
        return 404

    def enqueue(self, **changes):
        self.jobs.append({"id": str(uuid4()), "device_id": self.device, "rom_id": 90,
                          "status": "taken", "file_ids": [109], **changes})

    def consume(self, library, system, name, entry, source, check, commit):
        with source() as stream:
            self.assertEqual(stream.read(), self.data)
        check()
        with commit:
            return "done"

    def test_arcade_uses_romm_platform_not_overlapping_folder(self):
        import remote
        self.rom.update(platform_slug="arcade", platform_fs_slug="mame", fs_name="board.zip")
        self.rom["files"][0]["file_name"] = "board.zip"
        self.options["systems"] = ["mame", "arcade"]
        job = {"rom_id": 90, "file_ids": [109]}
        self.assertEqual(remote.select(self.rom, job, self.options)[:2], ("arcade", "board.zip"))
        self.options["systems"] = ["mame"]
        with self.assertRaises(remote.Rejected):
            remote.select(self.rom, job, self.options)

    def gdrom(self, system, nested):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("pic.bin", b"synthetic chip")
        self.data = buffer.getvalue()
        self.content = "/api/roms/109/files/content/board.zip"
        self.companions["/api/roms/110/files/content/GDL-0001.CHD"] = b"disc"
        self.options.update(systems=["arcade", "naomi", "naomi2", "naomigd", "atomiswave"])
        self.rom.update(platform_slug=system, platform_fs_slug="arcade", fs_name="Set Folder",
                        has_simple_single_file=False, has_multiple_files=not nested,
                        has_nested_single_file=nested)
        board = dict(self.rom["files"][0], id=109, is_top_level=True, file_name="board.zip",
                     file_size_bytes=len(self.data), sha1_hash=hashlib.sha1(b"synthetic chip").hexdigest())
        disc = dict(board, id=110, file_name="GDL-0001.CHD", is_top_level=not nested,
                    file_size_bytes=4, sha1_hash=hashlib.sha1(b"disc").hexdigest())
        self.rom["files"] = [disc, board]
        return board, disc

    def test_gdrom_queue_nested_and_sibling_files(self):
        import romstore
        self.store.side_effect = romstore.install
        for system, nested in (("naomi", True), ("naomi2", False), ("naomigd", True)):
            self.gdrom(system, nested)
            for outcome in ("done", "already_installed"):
                self.enqueue(file_ids=[109, 110])
                self.poll()
                self.assertEqual(self.reports.pop(), {"status": outcome})
                game = self.library / system / "board.zip"
                self.assertEqual((game / "board.zip").read_bytes(), self.data)
                self.assertEqual((game / "board/gdl-0001.chd").read_bytes(), b"disc")
                self.assertTrue((game / ".retrobox-90").is_file())

    def test_gdrom_invalid_file_sets_never_download(self):
        for change in ({"rom_id": 89}, {"category": "update"}, {"file_name": "../bad.chd"},
                       {"file_name": "game.zip"}, {"id": 109}, {"missing_from_fs": True},
                       {"file_size_bytes": 0}, {"file_size_bytes": 32 << 30}):
            _, disc = self.gdrom("naomi", True)
            disc.update(change)
            self.enqueue(file_ids=[109, 110])
            self.poll()
            self.assertEqual(self.reports.pop()["status"], "failed")
        self.gdrom("naomi2", True)
        for ids in ([109], [110], [109, 109], [109, 111]):
            self.enqueue(file_ids=ids)
        self.poll()
        self.assertEqual([r["status"] for r in self.reports], ["failed"] * 4)
        self.gdrom("atomiswave", False)
        self.enqueue(file_ids=[109, 110])
        self.poll()
        self.assertEqual(self.reports.pop()["status"], "failed")
        self.assertFalse(any("/content/" in path for _, path, _ in self.seen))

    def test_flycast_single_files(self):
        import romstore
        self.store.side_effect = romstore.install
        for system, slug, name in (("dreamcast", "dc", "Game.chd"), ("dreamcast", "dc", "Other.CDI"),
                                   ("naomi", "naomi", "board.zip"), ("naomi2", "naomi2", "board.zip"),
                                   ("atomiswave", "atomiswave", "board.zip")):
            if name.endswith(".zip"):
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w") as archive:
                    archive.writestr("p1.bin", b"chip")
                self.data = buffer.getvalue()
            self.options["systems"] = [system, "arcade"]
            self.rom.update(platform_slug=slug, platform_fs_slug=system, fs_name=name)
            assert isinstance(self.data, bytes)
            self.rom["files"][0].update(file_name=name, file_size_bytes=len(self.data))
            self.content = f"/api/roms/109/files/content/{name}"
            self.enqueue()
            self.poll()
            self.assertEqual(self.reports.pop()["status"], "done")
            self.assertEqual((self.library / system / name).read_bytes(), self.data)

    def test_cartridge_archives_and_psp_images(self):
        import romstore
        self.store.side_effect = romstore.install
        self.options["systems"] = ["snes", "megadrive", "mastersystem", "gamegear", "psp"]
        for system, slug, formats in (("snes", "snes", ("sfc", "SMC")),
                                      ("megadrive", "genesis-slash-megadrive", ("md", "GEN", "bin")),
                                      ("mastersystem", "sms", ("sms",)), ("gamegear", "gg", ("GG",)),
                                      ("psp", "psp", ("iso", "CSO"))):
            for ext in formats:
                with self.subTest(slug=slug, ext=ext):
                    name = f"Game-{ext}.{ext}"
                    self.data = b"demo-disc"
                    if system != "psp":
                        buffer = io.BytesIO()
                        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                            archive.writestr("notes.txt", b"notes")
                            archive.writestr("folder/" + name, b"demo-cart")
                        self.data = buffer.getvalue()
                        name = ext + (".ZIP" if ext.isupper() else ".zip")
                    self.rom.update(platform_slug=slug, platform_fs_slug=slug, fs_name=name)
                    self.rom["files"][0].update(file_name=name, file_size_bytes=len(self.data))
                    self.content = f"/api/roms/109/files/content/{name}"
                    self.enqueue()
                    self.poll()
                    self.assertEqual(self.reports.pop()["status"], "done")
                    self.assertEqual((self.library / system / name).read_bytes(), self.data)

    def test_ciso_downloads_for_gamecube_and_wii(self):
        import romstore
        self.store.side_effect = romstore.install
        self.options["systems"] = ["gc", "wii"]
        for system, slug in (("gc", "ngc"), ("wii", "wii")):
            for name in ("First.ciso", "Second.CISO"):
                with self.subTest(system=system, name=name):
                    self.rom.update(platform_slug=slug, platform_fs_slug=system, fs_name=name)
                    self.rom["files"][0]["file_name"] = name
                    self.content = f"/api/roms/109/files/content/{name}"
                    self.enqueue()
                    self.poll()
                    self.assertEqual(self.reports.pop()["status"], "done")
                    self.assertEqual((self.library / system / name).read_bytes(), self.data)

    def test_claim_by_file_id_stream_and_report(self):
        self.enqueue()
        self.poll()
        self.assertEqual([r["status"] for r in self.reports], ["done"])
        self.assertEqual(self.store.call_args.args[:4],
                         (self.library, "ps2", "Test #1.iso", self.rom["files"][0]))
        self.assertIn(("GET", self.content, None), self.seen)
        self.assertEqual(self.seen[-2][:2], ("GET", self.queue))

    def test_allowed_systems_id_binding_and_single_file_only(self):
        for change in ({"platform_slug": "wii", "platform_fs_slug": "wii"},
                       {"id": 77}, {"has_simple_single_file": False}, {"has_multiple_files": True},
                       {"missing_from_fs": True}, {"fs_name": "bad.exe"}):
            with self.subTest(change=change):
                original = self.rom
                self.rom = {**original, **change}
                self.enqueue()
                self.poll()
                self.assertEqual(self.reports.pop()["status"], "failed")
                self.rom = original
        for change in ({"id": 108}, {"file_name": "Other.iso"}, {"rom_id": 42},
                       {"category": "dlc"}, {"file_size_bytes": 0}, {"is_top_level": False},
                       {"missing_from_fs": True}, {"file_size_bytes": 1 << 50}):
            with self.subTest(change=change):
                entry = self.rom["files"][0]
                self.rom["files"] = [{**entry, **change}]
                self.enqueue()
                self.poll()
                self.assertEqual(self.reports.pop()["status"], "failed")
                self.rom["files"] = [entry]
        self.enqueue(file_ids=[109, 110])
        self.enqueue(file_ids=[])  # a rejected job must not starve the next one
        self.poll()
        self.assertEqual([r["status"] for r in self.reports], ["failed", "failed"])
        self.store.assert_not_called()

    def test_collection_is_regular_not_smart(self):
        self.options["collectionId"] = 3
        for groups in ([], [{"id": 3, "is_smart": True}], [{"id": 5, "is_smart": False}],
                       [{"id": 3, "is_smart": False}]):
            self.rom["user_collections"] = groups
            self.enqueue()
            self.poll()
        self.assertEqual([r["status"] for r in self.reports], ["failed"] * 3 + ["done"])
        self.store.assert_called_once()

    def test_match_in_paged_platform_collection_before_download(self):
        self.options["collectionId"] = 3
        self.pages = {0: {"total": 2, "items": [{"id": 91, "fs_name": "Else.iso"}]},
                      1: {"total": 2, "items": [self.rom]}}
        self.enqueue()
        self.poll()
        queries = [parse_qs(urlsplit(path).query) for _, path, _ in self.seen if path.startswith("/api/roms?")]
        self.assertEqual([q["offset"] for q in queries], [["0"], ["1"]])
        for query in queries:
            self.assertEqual(query["platform_ids"], ["7"])
            self.assertEqual(query["collection_id"], ["3"])
            self.assertNotIn("rom_ids", query)
            self.assertGreater(int(query["limit"][0]), 0)
            for key in ("with_provider_metadata", "with_files", "with_char_index"):
                self.assertEqual(query[key], ["false"])
        self.assertEqual(self.reports[0]["status"], "done")

    def test_ambiguous_or_incomplete_library_never_downloads(self):
        self.rom["fs_name"] = self.rom["files"][0]["file_name"] = "Test: Game.iso"
        self.content = "/api/roms/109/files/content/Test%3A%20Game.iso"
        other = {"id": 91, "fs_name": "Test? Game.iso"}
        for pages in ({0: {"total": 1, "items": [other]}},
                      {0: {"total": 2, "items": [self.rom]}, 1: {"total": 2, "items": [other]}},
                      {0: {"total": 2, "items": [self.rom]}, 1: {"total": 2, "items": []}},
                      {0: {"total": 2, "items": [self.rom, self.rom]}},
                      {0: {"items": [self.rom]}}):
            with self.subTest(pages=pages):
                self.pages = pages
                self.enqueue()
                self.poll()
                self.assertEqual(self.reports.pop()["status"], "failed")
        self.store.assert_not_called()

    def test_esde_alias_and_safe_filename(self):
        self.options["systems"] = ["gc"]
        self.rom.update(platform_slug="ngc", platform_fs_slug="gamecube")
        self.store.side_effect = None
        self.store.return_value = "already_installed"
        for name in ("../Test.iso", "Folder/Test.iso", "a\\Test.iso", ".hidden.iso", "Test.iso\x00",
                     "Test.EXE", "Test.iSo", "`id`.iso", "Test|id.iso", "%ROMRAW%.iso", "Test %BASENAME%.iso"):
            with self.subTest(name=name):
                self.enqueue()
                self.rom["fs_name"] = self.rom["files"][0]["file_name"] = name
                self.poll()
                self.assertEqual(self.reports.pop()["status"], "failed")
        self.rom["fs_name"] = self.rom["files"][0]["file_name"] = "Game's: Special #1 (USA).ISO"
        self.enqueue()
        self.poll()
        self.assertEqual(self.reports.pop()["status"], "already_installed")
        self.store.assert_called_once()
        self.assertEqual(self.store.call_args.args[1:3], ("gc", "Game's_ Special #1 (USA).ISO"))

    def test_cancel_during_download_stops_before_publish(self):
        self.enqueue()
        def cancel(*args):
            self.jobs.clear()
            return self.consume(*args)
        self.store.side_effect = cancel
        self.poll()
        self.store.assert_called_once()
        self.assertFalse(self.reports)

    def test_mismatched_device_and_stale_jobs_are_skipped(self):
        self.enqueue(device_id=str(uuid4()))
        self.enqueue(status="pending")
        self.enqueue()
        self.store.side_effect = [OSError(self.auth), "already_installed"]
        self.enqueue()
        self.poll()
        self.assertEqual([r["status"] for r in self.reports], ["failed", "already_installed"])
        self.assertNotIn(self.auth, str(self.reports))

    def test_invalid_rom_id_never_reaches_journal(self):
        import remote
        self.enqueue(rom_id="\n" + self.auth)
        with patch("builtins.print") as log:
            remote.poll(self.profile, self.options, self.store)
        self.assertNotIn(self.auth, str(log.mock_calls))
        self.assertEqual(self.reports[0]["status"], "failed")
        self.store.assert_not_called()

    def test_unauthorized_redirect_error_and_malformed_file_do_not_install(self):
        for code in (302, 403, 404, 500):
            self.data = code
            self.enqueue()
            self.poll()
            self.assertEqual(self.reports.pop()["status"], "failed")
        self.data = b"wrong size"
        self.enqueue()
        self.poll()
        self.assertEqual(self.reports.pop()["status"], "failed")

    def test_defer_for_desktop_editor_and_recheck_pairing(self):
        self.enqueue()
        with (self.profile / ".session").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.poll()
            self.assertFalse(self.seen)
            self.store.assert_not_called()
            self.assertFalse(self.reports)
        def logout(*args):
            self.xml.unlink()
            return self.consume(*args)
        self.store.side_effect = logout
        self.poll()
        self.store.assert_called_once()
        self.assertFalse(self.reports)

    def test_wait_for_login_then_handle_api_outage_without_leaking_response(self):
        import remote
        original = self.xml.read_text()
        previous = self.auth
        self.xml.unlink()
        state = []
        def tick(_):
            state.append(len(self.reports))
            if len(state) == 1:
                self.xml.write_text(original)
                self.auth = uuid4().hex
            elif len(state) == 2:
                self.xml.write_text(original.replace(previous, self.auth))
            else:
                raise StopIteration
        self.enqueue()
        with patch("builtins.print") as log, self.assertRaises(StopIteration):
            remote.serve(self.profile, self.options, self.store, tick)
        self.assertEqual(state, [0, 0, 1])
        self.assertNotIn(self.auth, str(log.mock_calls))
        self.assertEqual(self.reports[0]["status"], "done")

    def test_withdraw_only_own_flag_without_claiming(self):
        import remote
        self.cap = {"other": True, "remote_install": True}
        remote.withdraw(self.profile)
        self.assertEqual(self.cap.get("other"), True)
        self.assertFalse(self.cap.get("remote_install"))
        self.assertFalse(any("installs" in p for _, p, _ in self.seen))

    def test_desktop_lock_only_covers_local_commit(self):
        import remote
        import romstore

        def probe(operation, locked=False):
            def call(*args, **kwargs):
                with (self.profile / ".session").open() as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        self.assertTrue(locked, operation)
                    else:
                        self.assertFalse(locked, operation)
                return operation(*args, **kwargs)
            return call

        self.store.side_effect = romstore.install
        assert isinstance(self.data, bytes)
        self.rom["files"][0]["sha1_hash"] = hashlib.sha1(self.data).hexdigest()
        with (patch.object(remote, "api", probe(remote.api)),
              patch.object(hashlib, "new", probe(hashlib.new)),
              patch.object(os, "fsync", probe(os.fsync)),
              patch.object(os, "link", probe(os.link, locked=True))):
            for status in ("done", "already_installed"):
                self.enqueue()
                self.poll()
                self.assertEqual(self.reports.pop()["status"], status)

    def poll_with_desktop_start(self, during):
        handle = self.handle
        with (self.profile / ".session").open() as lock:
            def begin_desktop(method, path, body):
                if path == during:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return handle(method, path, body)
            with patch.object(self, "handle", begin_desktop):
                self.poll()
        self.assertFalse(self.reports)

    def test_desktop_start_during_claim_defers_all_jobs(self):
        self.enqueue()
        self.poll_with_desktop_start(self.queue + "/claim")
        self.assertEqual(self.seen, [("POST", self.queue + "/claim", None)])
        self.store.assert_not_called()

    def test_desktop_start_during_lookup_defers_library_scan(self):
        self.enqueue()
        self.poll_with_desktop_start("/api/roms/90")
        self.assertEqual(self.seen[-1][1], "/api/roms/90")
        self.store.assert_not_called()

    def test_desktop_opens_while_downloading_defers_without_publishing(self):
        import romstore
        self.store.side_effect = romstore.install
        self.enqueue()
        self.poll_with_desktop_start(self.content)
        self.assertFalse((self.library / "ps2/Test #1.iso").exists())
        self.poll()
        self.assertEqual(self.reports[0]["status"], "done")

    def test_worker_process_publishes_and_replays_after_lost_receipt(self):
        root = self.profile.parent
        command = [sys.executable, "-I", "-B", "-u", str(BOX / "remote.py")]
        settings = root / "install.json"
        settings.write_text(json.dumps(self.options))
        env = {**os.environ, "XDG_DATA_HOME": str(root)}
        self.enqueue()
        claimed = self.jobs[0]
        game = self.library / "ps2/Test #1.iso"
        inodes = []
        for expected in ("done", "already_installed"):
            self.reported.clear()
            with subprocess.Popen([*command, str(settings)], env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT) as proc:
                reported = self.reported.wait(6)
                proc.terminate()
                output, _ = proc.communicate(timeout=4)
            self.assertNotIn(self.auth.encode(), output)
            self.assertTrue(reported, output)
            self.assertEqual(self.reports[-1]["status"], expected)
            self.assertEqual(game.read_bytes(), self.data)
            self.assertEqual(game.stat().st_mode & 0o777, 0o644)
            inodes.append(game.stat().st_ino)
            if expected == "done":
                self.jobs.append(claimed)  # server never got the first receipt
        self.assertEqual(inodes[0], inodes[1])
        subprocess.run([*command, "--withdraw"], env=env, check=True, timeout=6)
        self.assertFalse(self.cap.get("remote_install"))

    def poll(self):
        import remote
        with patch("builtins.print"):
            remote.poll(self.profile, self.options, self.store)

    def test_register_existing_desktop_only_once(self):
        self.store = Mock()
        self.poll()
        self.assertEqual(self.cap, {"other": True, "remote_install": True})
        self.assertEqual(self.seen[0][:2], ("POST", self.queue + "/claim"))
        self.poll()
        self.assertEqual([req[1] for req in self.seen if req[0] == "PUT"], [self.route])
        self.store.assert_not_called()

    def test_claim_denial_withdraws_stale_support_but_outage_does_not(self):
        for code in (401, 403, 404, 500):
            with self.subTest(code=code):
                self.claim_error = code
                self.cap = {"other": True, "remote_install": True}
                with self.assertRaises(RuntimeError):
                    self.poll()
                self.assertEqual(self.cap, {"other": True, "remote_install": code == 500})
        self.cap = {"other": True}
        self.seen.clear()
        self.claim_error = 403
        with self.assertRaises(RuntimeError):
            self.poll()
        self.assertFalse(any(method == "PUT" for method, _, _ in self.seen))

    def test_missing_session_withdraws_without_claiming(self):
        self.cap["remote_install"] = True
        (self.profile / ".session").unlink()
        with self.assertRaises(FileNotFoundError):
            self.poll()
        self.assertEqual(self.cap, {"other": True, "remote_install": False})
        self.assertFalse(any("installs" in path for _, path, _ in self.seen))
