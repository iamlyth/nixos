"""Run one disc with an emulator home separate from its portable in-game saves."""
import configparser
import json
import os
import subprocess
from pathlib import Path


def _local(path):
    # work has already been resolved. Only our explicit leaf links are shared.
    if path.resolve() != path:
        raise ValueError(f"Unexpected redirect in emulator profile: {path}")
    return path


def _link(path, target):
    # Never replace an existing save, nor silently use another ROM's directory.
    _local(path.parent).mkdir(parents=True, exist_ok=True)
    if path.is_symlink() and path.readlink() == target:
        return
    path.symlink_to(target)


def _pcsx2(exe, rom, profile, work, save_dir, env):
    firmware = profile.absolute() / "system/ps2"
    images = [p for p in firmware.glob("*.bin", case_sensitive=False) if p.is_file()]
    if len(images) != 1:
        raise ValueError(f"Provide exactly one PS2 BIOS .bin in {firmware}")

    # PCSX2 2.8.2 appends PCSX2 to -datapath (Pcsx2Config.cpp). Link only
    # the image: CDVD.cpp creates writable .nvm and .mec siblings at runtime.
    user = work / "PCSX2"
    _link(user / "bios/ps2.bin", images[0])
    _link(user / "memcards", save_dir)
    args = [exe, "-datapath", work]
    ini = _local(user / "inis/PCSX2.ini")
    if not ini.exists():
        # QtHost.cpp exits before the wizard. Let PCSX2 generate real controller,
        # hotkey and hardware defaults; a hand-written minimal INI skips them.
        status = subprocess.run([*args, "-testconfig"], check=False, cwd=work, env=env).returncode
        if status:
            return status

    cfg = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    cfg.optionxform = lambda optionstr: optionstr
    cfg.read(ini, encoding="utf-8-sig")
    if cfg.get("UI", "SettingsVersion", fallback=None) != "1":
        raise ValueError(f"Missing or incompatible PCSX2 config: {ini}")
    managed = {
        "UI": {"SetupWizardIncomplete": "false", "ConfirmShutdown": "false"},
        "Folders": {"Bios": "bios", "MemoryCards": "memcards"},
        "MemoryCards": {"Slot1_Enable": "true", "Slot1_Filename": "Mcd001.ps2", "Slot2_Enable": "false"},
        "EmuCore": {"SaveStateOnShutdown": "false", "HostFs": "false"},
    }
    if any(cfg.get(s, k, fallback=None) != v for s, items in managed.items() for k, v in items.items()):
        cfg.read_dict(managed)
        with ini.open("w") as out:
            cfg.write(out)
    return subprocess.run([*args, "-nogui", "-fullscreen", "--", rom],
                          check=False, cwd=work, env=env).returncode


def _dolphin(system, exe, rom, work, save_dir, env):
    user = work / "Dolphin"
    if system == "wii":
        # DolphinTool/HeaderCommand.cpp reads the game's actual partition ticket,
        # even in RVZ. Only link the data directory (Common/NandPaths.cpp), not
        # sibling content/title.tmd, system titles, keys, or the rest of NAND.
        tool = exe.resolve().with_name("dolphin-tool")
        header = subprocess.run([tool, "header", "--json", "--input", rom],
                                check=False, cwd=work, env=env, stdout=subprocess.PIPE)
        if header.returncode:
            return header.returncode
        title = json.loads(header.stdout).get("title_id")
        if not isinstance(title, int) or title >> 32 not in (0x00010000, 0x00010004):
            raise ValueError("Expected a Wii disc title ID")
        tid = f"{title:016x}"
        _link(user / "Wii/title" / tid[:8] / tid[8:] / "data", save_dir)
        card = "SlotA = 255\n"
    else:
        card = f"SlotA = 8\nGCIFolderAPathOverride = {save_dir}\n"

    # Dolphin 2609b: EXI_DeviceMemoryCard.cpp uses this override verbatim,
    # unlike GCIFolderAPath which rewrites/appends a region. --config truncates
    # values at '='; use the private user INI instead.
    ini = _local(user / "Config/Dolphin.ini")
    ini.parent.mkdir(parents=True, exist_ok=True)
    ini.write_text(
        "[Analytics]\nPermissionAsked = True\nEnabled = False\n"
        "[Display]\nFullscreen = True\n"
        "[Interface]\nConfirmStop = False\n"
        "[BluetoothPassthrough]\nEnabled = False\n"
        "[Core]\nWiiSDCard = False\nSlotB = 255\n"
        + card
    )
    return subprocess.run([exe, "--batch", "--user", user, "--exec", rom],
                          check=False, cwd=work, env=env).returncode


def run(system: str, exe: Path, rom: Path, profile: Path, work: Path, save_dir: Path) -> int:
    if system not in ("ps2", "gc", "wii"):
        raise ValueError(f"Unsupported disc system: {system}")
    if not rom.is_file():
        raise ValueError(f"Disc image must be a regular file: {rom}")
    if work.is_symlink() or save_dir.is_symlink():
        raise ValueError("Emulator work and save directories cannot be symlinks")
    work = work.resolve()
    save_dir = save_dir.resolve(strict=True)
    if not save_dir.is_dir() or work.is_relative_to(save_dir) or save_dir.is_relative_to(work):
        raise ValueError("Expected separate work and save directories")
    if str(save_dir).rstrip() != str(save_dir) or any(c in str(save_dir) for c in "\r\n"):
        raise ValueError("Save path not representable in emulator INI")
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = dict(os.environ, HOME=str(work))
    for key, folder in (("CONFIG", ".config"), ("CACHE", ".cache"),
                        ("DATA", ".local/share"), ("STATE", ".local/state")):
        env[f"XDG_{key}_HOME"] = str(_local(work / folder))
    env.pop("DOLPHIN_EMU_USERPATH", None)
    exe, rom = exe.absolute(), rom.absolute()
    if system == "ps2":
        return _pcsx2(exe, rom, profile, work, save_dir, env)
    return _dolphin(system, exe, rom, work, save_dir, env)
