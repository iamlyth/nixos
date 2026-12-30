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


def _ps2_pad(index):
    bindings = {
        "Cross": "FaceSouth", "Circle": "FaceEast", "Square": "FaceWest", "Triangle": "FaceNorth",
        "Select": "Back", "Start": "Start", "L1": "LeftShoulder", "R1": "RightShoulder",
        "L2": "+LeftTrigger", "R2": "+RightTrigger", "L3": "LeftStick", "R3": "RightStick",
        "LargeMotor": "LargeMotor", "SmallMotor": "SmallMotor",
    }
    for direction, sign, axis in (("Up", "-", "Y"), ("Down", "+", "Y"), ("Left", "-", "X"), ("Right", "+", "X")):
        bindings[direction] = "DPad" + direction
        for stick in ("Left", "Right"):
            bindings[stick[0] + direction] = sign + stick + axis
    return {"Type": "DualShock2", **{k: f"SDL-{index}/{v}" for k, v in bindings.items()}}


def _pcsx2(exe, rom, profile, work, save_dir, env, pads):
    firmware = profile.absolute() / "system/ps2"
    images = [p for p in firmware.glob("*.bin", case_sensitive=False) if p.is_file()]
    if len(images) != 1:
        raise ValueError(f"Provide exactly one PS2 BIOS .bin in {firmware}")

    # PCSX2 2.8.2 appends PCSX2 to -datapath (Pcsx2Config.cpp). Link only
    # the image: CDVD.cpp creates writable .nvm and .mec siblings at runtime.
    user = work / "PCSX2"
    bios = _local(user / "bios") / "ps2.bin"
    # A previously linked image may have been removed in favor of an override.
    # Only refresh a dangling link into this profile's own BIOS folder.
    if bios.is_symlink() and not bios.exists() and bios.readlink().parent == firmware:
        bios.unlink()
    _link(bios, images[0])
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
    if pads:
        first = pads[0][0]
        managed["InputSources"] = {"SDL": "true"}
        managed["Pad1"] = _ps2_pad(first)
        managed["Pad2"] = _ps2_pad(pads[1][0]) if len(pads) > 1 else {"Type": "None"}
        managed["Hotkeys"] = {"ShutdownVM": f"SDL-{first}/Back & SDL-{first}/RightStick"}
    if any(cfg.get(s, k, fallback=None) != v for s, items in managed.items() for k, v in items.items()):
        cfg.read_dict(managed)
        with ini.open("w") as out:
            cfg.write(out)
    return subprocess.run([*args, "-nogui", "-fullscreen", "--", rom],
                          check=False, cwd=work, env=env).returncode


def _dolphin_inputs(folder, wii, pads):
    # Unlike PCSX2, Dolphin numbers *each distinct SDL name* from zero.
    if not pads:
        return ""
    devices = []
    counts = {}
    for _, name in pads[:4]:
        if not name or not name.isprintable() or name != name.strip():
            raise ValueError("Gamepad name not representable in Dolphin INI")
        index = counts.get(name, 0)
        devices.append(f"SDL/{index}/{name}")
        counts[name] = index + 1
    controls = _local(folder / ("WiimoteNew.ini" if wii else "GCPadNew.ini"))
    hotkeys = _local(folder / "Hotkeys.ini")
    buttons = {"Buttons/A": "Button S", "Buttons/B": "Button E"}
    if wii:
        buttons.update({"Buttons/1": "Button W", "Buttons/2": "Button N", "Buttons/+": "Start",
                        "Buttons/-": "Back", "Buttons/Home": "Thumb L", "Nunchuk/Buttons/C": "Shoulder L",
                        "Nunchuk/Buttons/Z": "Trigger L", "Shake/X": "Shoulder R"})
    else:
        buttons.update({"Buttons/X": "Button W", "Buttons/Y": "Button N", "Buttons/Z": "Shoulder R",
                        "Buttons/Start": "Start", "Triggers/L": "Trigger L", "Triggers/R": "Trigger R",
                        "Triggers/L-Analog": "Trigger L", "Triggers/R-Analog": "Trigger R"})
    # Dolphin flips the SDL Y axes, so up is positive on both sticks.
    left, right = ("Nunchuk/Stick", "IR") if wii else ("Main Stick", "C-Stick")
    for key, compass, axis in (("Up", "N", "Y+"), ("Down", "S", "Y-"), ("Left", "W", "X-"), ("Right", "E", "X+")):
        buttons[f"D-Pad/{key}"] = "Pad " + compass
        buttons[f"{left}/{key}"] = "Left " + axis
        buttons[f"{right}/{key}"] = "Right " + axis
    section = "Wiimote" if wii else "GCPad"
    with controls.open("w") as out:
        for i, device in enumerate(devices, 1):
            out.write(f"[{section}{i}]\nDevice = {device}\n")
            if wii:
                out.write("Source = 1\nExtension = Nunchuk\n")
            for key, value in buttons.items():
                out.write(f"{key} = `{value}`\n")
    hotkeys.write_text(f"[Hotkeys]\nDevice = {devices[0]}\nGeneral/Exit = `Back` & `Thumb R`\n")
    return "".join(f"SIDevice{i} = {6 if not wii and i < len(devices) else 0}\n" for i in range(4))


def _dolphin(system, exe, rom, work, save_dir, env, pads):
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
        + card + _dolphin_inputs(ini.parent, system == "wii", pads)
    )
    return subprocess.run([exe, "--batch", "--user", user, "--exec", rom],
                          check=False, cwd=work, env=env).returncode


def run(system: str, exe: Path, rom: Path, profile: Path, work: Path, save_dir: Path, *, pads=()) -> int:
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
    # Dolphin rewrites its INIs, and PCSX2 mixes inputs with other settings.
    # Keep generated gamepad profiles off the keyboard defaults. Both modes
    # still point at the same game-specific save tree.
    if pads:
        work = _local(work / "pads")
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = dict(os.environ, HOME=str(work))
    for key, folder in (("CONFIG", ".config"), ("CACHE", ".cache"),
                        ("DATA", ".local/share"), ("STATE", ".local/state")):
        env[f"XDG_{key}_HOME"] = str(_local(work / folder))
    env.pop("DOLPHIN_EMU_USERPATH", None)
    exe, rom = exe.absolute(), rom.absolute()
    if system == "ps2":
        return _pcsx2(exe, rom, profile, work, save_dir, env, pads)
    return _dolphin(system, exe, rom, work, save_dir, env, pads)
