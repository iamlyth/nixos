#!/usr/bin/env python3
"""Keep all Moonlight controller slots on Wolf's virtual Xbox One pad."""
import http.client
import json
import os
import socket
import stat
import sys
import tempfile
import tomllib
from pathlib import Path

# Moonlight uses a 16-bit active gamepad mask. Empty slots create no devices.
XBOX = ['XBOX'] * 16


def prepare(config):
    """Set existing clients' overrides while Wolf is stopped, before it accepts streams."""
    import tomlkit

    def open_config(path, flags):
        return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

    with open(config, encoding='utf-8', opener=open_config) as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            sys.exit('wolf-controllers: expected a regular config file')
        text = source.read()
    # Wolf's toml++ omits the final LF, which tomlkit needs when appending a table.
    if not text.endswith('\n'):
        text += '\n'
    expected = tomllib.loads(text)
    clients = expected.get('paired_clients', [])
    pending = [i for i, client in enumerate(clients)
               if client.get('settings', {}).get('controllers_override') != XBOX]
    if not pending:
        return

    document = tomlkit.parse(text)
    for i in pending:
        clients[i].setdefault('settings', {})['controllers_override'] = XBOX
        client = document['paired_clients'][i]
        if 'settings' not in client:
            client['settings'] = {}
        client['settings']['controllers_override'] = XBOX
    updated = tomlkit.dumps(document)
    if tomllib.loads(updated) != expected:
        sys.exit('wolf-controllers: refusing changes outside controller overrides')

    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=config.parent, delete=False) as tmp:
        try:
            tmp.write(updated)
            tmp.flush()
            os.fchown(tmp.fileno(), info.st_uid, info.st_gid)
            os.fchmod(tmp.fileno(), stat.S_IMODE(info.st_mode))
            os.fsync(tmp.fileno())
            os.replace(tmp.name, config)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


class Wolf(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost')
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(self.path)

    def api(self, payload=None):
        try:
            if payload is None:
                self.request('GET', '/api/v1/clients')
            else:
                self.request('POST', '/api/v1/clients/settings', json.dumps(payload),
                             {'Content-Type': 'application/json'})
            with self.getresponse() as response:
                if response.status != 200:
                    sys.exit(f'wolf-controllers: HTTP {response.status}')
                data = json.load(response)
                if data['success'] is not True:
                    sys.exit('wolf-controllers: request rejected')
                return data
        finally:
            self.close()

    def controllers(self):
        return {client['client_id']: client['settings']['controllers_override']
                for client in self.api()['clients']}


def sync(wolf):
    clients = wolf.controllers()
    pending = [key for key, slots in clients.items() if slots != XBOX]
    for key in pending:
        wolf.api({'client_id': key, 'settings': {'controllers_override': XBOX}})
    if pending:
        current = wolf.controllers()
        if not clients.keys() <= current.keys() or any(slots != XBOX for slots in current.values()):
            sys.exit('wolf-controllers: Xbox override verification failed')
        clients = current
    print(f'wolf-controllers: verified Xbox for {len(clients)} client(s), updated {len(pending)}')


if __name__ == '__main__':
    try:
        match sys.argv[1:]:
            case ['--prepare', path]:
                prepare(Path(path))
            case [path] if path != '--prepare':
                sync(Wolf(path))
            case _:
                sys.exit('usage: wolf-controllers.py <wolf socket> | --prepare <config.toml>')
    except Exception as err:
        # Parser errors can include client certificates or other private settings.
        sys.exit(f'wolf-controllers: client settings unavailable ({type(err).__name__})')
