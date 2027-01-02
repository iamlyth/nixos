"""Synchronize only sealed saves. Caller holds the per-game lock through play."""
import json
import os
import re
import tempfile
from pathlib import Path

import native


def _write(path, data):
    native.save_stat(path)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        new = Path(tmp) / "new"
        with new.open("xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(new, path)


def _identity(unit):
    return unit.identity if unit else None


def resolve(root, choice):
    native.prefix(root)
    path = root / "conflict.json"
    if choice not in ("local", "cloud") or not native.save_stat(path):
        raise ValueError("No matching conflict or invalid save choice")
    # Approve only the exact two versions seen by the previous launch.
    _write(root / "choice.json", json.dumps([json.loads(path.read_text()), choice]).encode())


def _regular(path):
    info = native.save_stat(path)
    if not info or not 0 < info.st_size <= native.LIMIT:
        raise ValueError("Invalid legacy save")
    return path.read_bytes()


class Sync:
    def __init__(self, root, rom, codec, client):
        self.root = root
        self.home = root.parents[2]
        self.system = root.parent.name
        self.rom = rom
        self.codec = codec
        self.client = client
        self.guard = client.guard
        if self.guard.path != rom:
            raise ValueError("Unexpected ROM path for save sync")
        self.receipt = root / "snapshot.json"
        self.state = b""

    def status(self, result):
        _write(self.home / ".snapshot-status", result.encode())

    def _record(self):
        self.guard.check()
        data = {"scope": self.client.scope, "head": self.base.id, "identity": _identity(self.base.unit),
                "state": self.state.hex()}
        _write(self.receipt, json.dumps(data).encode())

    def _collect(self):
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            native.restore(self.root, Path(tmp))
            unit, self.state = self.codec.collect(Path(tmp), self.state)
            self.guard.check()
            return unit

    def _install(self, unit):
        # Never use recovery storage for an unverified download. Recollect the
        # staged tree before rotating either local copy.
        current = self.root / "current.sav"
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            view = Path(tmp)
            before = native.restore(self.root, view)
            state = self.codec.restore(view, unit, self.state)
            check, state = self.codec.collect(view, state)
            if _identity(check) != unit.identity:
                raise ValueError("Restored save does not match the remote copy")
            previous = {}
            if before is not None:
                native.read_bundle(self.root, current, sizes=previous)
            with tempfile.TemporaryFile(dir=self.root) as out:
                native.pack(self.root, view, out, previous)
            self.guard.check()
            os.rename(view, self.root / "pending")
            native.seal(self.root, before)
            self.state = state

    def _raw(self, view, data):
        if not data or len(data) > native.LIMIT or data.startswith((b"PK\x03\x04", b"RBX1 ")):
            raise ValueError("Invalid raw SRAM")
        (view / (self.rom.stem + ".srm")).write_bytes(data)

    def _import_raw(self):
        # The old direct RetroArch layout stays intact as a fallback. Do not
        # import an unbound save, or a file from another ROM with the same stem.
        sram = self.home / "saves" / self.rom.parent.name / (self.rom.stem + ".srm")
        clock = sram.with_suffix(".rtc")
        has_clock = native.save_stat(clock)
        if not native.save_stat(sram) and not has_clock:
            return
        marker = sram.with_suffix(".srm.rommid")
        info = native.save_stat(marker)
        if (not info or info.st_size > 32
                or marker.read_bytes() not in (self.root.name.encode(), (self.root.name + "\n").encode())):
            raise ValueError("Unverified raw save binding")
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            view = Path(tmp)
            self._raw(view, _regular(sram))
            if has_clock:
                (view / clock.name).write_bytes(_regular(clock))
            self.codec.collect(view, b"")
            self.guard.check()
            os.rename(view, self.root / "pending")
            native.seal(self.root, None)

    def _legacy(self, raw):
        data = self.client.autosave() if raw else self.client.legacy()
        self.guard.check()
        if data is None:
            return None
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            view = Path(tmp) / "view"
            view.mkdir()
            if raw:
                self._raw(view, data)
            else:
                incoming = Path(tmp) / "old.sav"
                incoming.write_bytes(data)
                native.read_bundle(self.root, incoming, view)
            unit, _ = self.codec.collect(view, b"")
            self.guard.check()
            path = self.root / ("legacy-server.srm" if raw else "legacy-server.sav")
            if not native.save_stat(path):
                _write(path, data)
            if not native.save_stat(self.root / "current.sav"):
                os.rename(view, self.root / "pending")
                native.seal(self.root, None)
            return unit

    def _choose(self, local, remote):
        versions = [self.client.scope, self.base.id, _identity(local), _identity(remote)]
        path = self.root / "choice.json"
        if native.save_stat(path):
            previous, choice = json.loads(path.read_text())
            if previous == versions and choice in ("local", "cloud"):
                return choice
            path.unlink()
        # The normal previous.sav rotates on the next clean game exit, so it
        # cannot also serve as a rollback copy for a manual resolution.
        current = self.root / "current.sav"
        digest = native.read_bundle(self.root, current)
        backup = self.root / f"conflict-{digest.hex()}.sav"
        if not native.save_stat(backup):
            _write(backup, _regular(current))
        _write(self.root / "conflict.json", json.dumps(versions).encode())
        self.status("conflict")
        raise ValueError(f"Save conflict; both copies retained. Use --resolve-save {self.system} {self.root.name} local|cloud")

    def begin(self):
        self.status("error")
        self.guard.check()
        current = self.root / "current.sav"
        binding = self.root / "snapshot-scope"
        bound = native.save_stat(binding)
        if bound and binding.read_text() != self.client.scope:
            raise ValueError("Different RomM account, server or game file")
        last = None
        if native.save_stat(self.receipt):
            last = json.loads(_regular(self.receipt))
            if (not isinstance(last, dict) or last.get("scope") != self.client.scope
                    or type(last.get("head")) is not int or last["head"] < 0
                    or not isinstance(last.get("state"), str) or "identity" not in last
                    or (last["identity"] is not None and (not last["head"] or not isinstance(last["identity"], str)
                                                          or not re.fullmatch("[a-f0-9]{32}", last["identity"])))):
                raise ValueError("Invalid save receipt or different RomM account, server or game file")
            self.state = bytes.fromhex(last["state"])
        self.base = self.client.head()
        self.guard.check()
        remote = self.base.unit
        if last is None:
            if not bound:
                _write(binding, self.client.scope.encode())
            raw = "native" not in native.CATALOG[self.system]
            if raw and not native.save_stat(current):
                self._import_raw()
            # A states-only head is still the parent for the first save.
            if remote is None:
                remote = self._legacy(raw)
            if native.save_stat(current):
                native.read_bundle(self.root, current)
                backup = self.root / "before-snapshots.sav"
                if not native.save_stat(backup):
                    _write(backup, current.read_bytes())
        local = self._collect()
        if last and last["identity"] and (local is None and remote is None):
            raise ValueError("Previously synced save missing from both locations")
        if _identity(local) != _identity(remote):
            if local is None or (remote and last and local.identity == last["identity"]):
                choice = "cloud"
            elif (last and self.base.id == last["head"] and _identity(remote) == last["identity"]) or (
                    last is None and remote is None):
                choice = "local"
            else:
                choice = self._choose(local, remote)
            if choice == "cloud":
                if remote is None:
                    raise ValueError("Cannot replace local progress with a missing cloud save")
                self._install(remote)
                local = remote
        if local and local.identity != _identity(self.base.unit):
            self.base = self.client.push(self.base, local)
        self._record()
        for name in ("choice.json", "conflict.json"):
            (self.root / name).unlink(missing_ok=True)

    def finish(self):
        # The emulator exited normally and native.seal already committed the
        # local data. On any error the next launch reconciles against the old base.
        self.status("upload")
        local = self._collect()
        if _identity(local) != _identity(self.base.unit):
            if local is None:
                raise ValueError("Refusing to erase a remote save")
            self.base = self.client.push(self.base, local)
        self._record()
        self.status("ok" if local else "empty")
