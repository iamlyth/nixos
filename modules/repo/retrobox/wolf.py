"""Register an independent TV client while the Wolf broker is stopped."""
import json
import os
import sys
import tempfile
import tomllib
from pathlib import Path

import tomlkit

MARK = "WOLF_MANAGED_RETROBOX=1"


def readonly(source, dest=None):
    return {"Type": "bind", "Source": source, "Target": dest or source,
            "ReadOnly": True, "BindOptions": {"NonRecursive": True}}


def application(image, launcher, closure, library, controls=None):
    # GoW manages a private persistent profile-data/tv/WolfRetrobox home.
    # Bind exactly the app closure, not the host store, home or desktop sockets.
    mounts = [readonly(library), readonly(launcher, "/opt/gow/launch-comp.sh")]
    mounts.extend(readonly(p) for p in closure)
    if controls:
        mounts.append({**readonly(controls), "ReadOnly": False})
    host = {"Mounts": mounts, "NetworkMode": "bridge", "IpcMode": "private",
            "Privileged": False, "SecurityOpt": ["no-new-privileges:true"],
            "CapAdd": ["MKNOD", "SYS_NICE", "NET_ADMIN", "NET_RAW"], "ShmSize": 1073741824}
    return {"title": "Retrobox", "icon_png_path": "", "start_virtual_compositor": True,
            "start_audio_server": True, "runner": {
                "type": "docker", "name": "WolfRetrobox", "image": image,
                "devices": [], "ports": [], "mounts": [],
                "env": [MARK, "GOW_REQUIRED_DEVICES=/dev/input/* /dev/dri/*"],
                "base_create_json": json.dumps({"HostConfig": host}, separators=(",", ":"))}}


def tv_apps(doc):
    tv, = [p for p in doc["profiles"] if p["id"] == "tv"]
    return tv["apps"]


def update(path, desired):
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular Wolf config")
    text = path.read_text().rstrip() + "\n"
    expected, doc = tomllib.loads(text), tomlkit.parse(text)
    apps = tv_apps(expected)
    matches = [n for n, a in enumerate(apps) if a.get("title") == "Retrobox"
               or a["runner"].get("name") == "WolfRetrobox"]
    if matches:
        i, = matches
        if MARK not in apps[i]["runner"].get("env", []):
            raise ValueError("refusing to overwrite an unmanaged Wolf app")
        if apps[i] == desired:
            return
        del tv_apps(doc)[i]
        del apps[i]
    elif desired is None:
        return
    if desired is not None:
        tv_apps(doc).append(desired)
        apps.append(desired)
    result = tomlkit.dumps(doc)
    if tomllib.loads(result) != expected:
        raise ValueError("unrelated Wolf config would change")
    info = path.stat()
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(result)
            tmp.flush()
            os.fchown(tmp.fileno(), info.st_uid, info.st_gid)
            os.fchmod(tmp.fileno(), info.st_mode & 0o777)
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


if __name__ == "__main__":
    config = Path(sys.argv[1])
    if sys.argv[2:] == ["remove"]:
        update(config, None)
    else:
        image, script, paths, library, *controls = sys.argv[2:]
        update(config, application(image, script, Path(paths).read_text().splitlines(), library, *controls))
