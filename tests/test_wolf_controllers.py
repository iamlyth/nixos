"""Exercise Wolf's client settings protocol on a temporary Unix socket."""
import http.server
import json
from pathlib import Path
import socketserver
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/wolf-controllers.py'


class TestServer(socketserver.UnixStreamServer):
    clients: list[dict]
    posts: list[dict]
    ignore_updates = False


class WolfAPI(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def reply(self, **fields):
        body = json.dumps({'success': True, **fields}).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        assert isinstance(self.server, TestServer)
        if self.path != '/api/v1/clients':
            return self.send_error(404)
        self.reply(clients=self.server.clients)

    def do_POST(self):
        assert isinstance(self.server, TestServer)
        if self.path != '/api/v1/clients/settings':
            return self.send_error(404)
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.posts.append(payload)
        for client in self.server.clients:
            if client['client_id'] == payload['client_id']:
                if not self.server.ignore_updates:
                    client['settings'].update(payload['settings'])
                return self.reply()
        self.send_error(404)


class ControllerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.socket = Path(temp.name) / 'wolf.sock'
        self.api = TestServer(str(self.socket), WolfAPI)
        self.addCleanup(self.api.server_close)
        self.api.clients = []
        self.api.posts = []
        thread = threading.Thread(target=self.api.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.api.shutdown)

    def run_helper(self):
        return subprocess.run([sys.executable, '-Werror', SCRIPT, self.socket],
                              capture_output=True, text=True, timeout=10)

    def sync(self):
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_only_override_controller_slots_on_changed_and_new_clients(self):
        self.api.clients = [
            {'client_id': '1', 'settings': {'controllers_override': [], 'run_uid': 2000}},
            {'client_id': '2', 'settings': {'controllers_override': ['PS', 'NINTENDO']}},
            {'client_id': '3', 'settings': {'controllers_override': ['XBOX'] * 16}},
        ]
        self.sync()
        self.sync()  # Wolf's own save can trigger another path event.
        self.api.clients.append({'client_id': '4', 'settings': {'controllers_override': ['XBOX']}})
        self.sync()
        self.assertEqual(self.api.posts, [
            {'client_id': key, 'settings': {'controllers_override': ['XBOX'] * 16}}
            for key in ('1', '2', '4')
        ])

    def test_no_paired_clients_is_normal(self):
        self.sync()
        self.assertFalse(self.api.posts)

    def test_success_response_alone_is_not_enough(self):
        self.api.clients = [{'client_id': '1', 'settings': {'controllers_override': []}}]
        self.api.ignore_updates = True
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('verification failed', result.stderr)


class BeforeStartTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name) / 'config.toml'

    def prepare(self):
        return subprocess.run([sys.executable, '-Werror', SCRIPT, '--prepare', self.config],
                              capture_output=True, text=True, timeout=10)

    def test_existing_clients_are_ready_before_broker_start(self):
        seed = (SCRIPT.parents[1] / 'modules/repo/wolf/seed.toml').read_text()
        clients = """[[paired_clients]]
client_cert = 'first'
app_state_folder = 'first-home'
[paired_clients.settings]
controllers_override = ['PS']
run_uid = 2000
motion_controller_override = 'NINTENDO'
[[paired_clients]]
client_cert = 'second'
app_state_folder = 'second-home'"""
        self.config.write_text(seed.replace('paired_clients = []', clients).rstrip())
        self.config.chmod(0o600)
        expected = tomllib.loads(self.config.read_text())
        for client in expected['paired_clients']:
            client.setdefault('settings', {})['controllers_override'] = ['XBOX'] * 16
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(tomllib.loads(self.config.read_text()), expected)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        before = self.config.stat().st_ino
        self.assertEqual(self.prepare().returncode, 0)
        self.assertEqual(self.config.stat().st_ino, before)

    def test_prepare_refuses_symlinks_and_bad_toml_without_exposing_data(self):
        other = self.config.with_name('other')
        original = "paired_clients = [{client_cert='other'}]"
        other.write_text(original)
        self.config.symlink_to(other)
        self.assertNotEqual(self.prepare().returncode, 0)
        self.assertTrue(self.config.is_symlink())
        self.assertEqual(other.read_text(), original)
        self.config.unlink()
        broken = "paired_clients = [{client_cert='sensitive-example'}"
        self.config.write_text(broken)
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('sensitive-example', result.stderr)
        self.assertEqual(self.config.read_text(), broken)


if __name__ == '__main__':
    unittest.main()
