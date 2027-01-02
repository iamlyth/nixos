"""Manage only Retrobox-owned files. An ES-DE profile is one RomM device."""
import fcntl
import json
import os
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

CATALOG = json.loads(Path(__file__).with_name("systems.json").read_text())


def snapshot_systems(systems):
    # Only arcade needs legacy sync for core-specific scores and resume states.
    return [name for name in systems if "arcade" not in CATALOG[name]]


def prepare(home, roms, server, bundle, systems, tv):
    if not systems or set(systems) - CATALOG.keys():
        raise ValueError("Unknown or empty Retrobox system selection")
    if any(ch in str(home) for ch in '\n\r"'):
        raise ValueError("Home not representable in retroarch.cfg")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    settings = home / "ES-DE/settings/es_settings.xml"
    settings.parent.mkdir(parents=True, exist_ok=True)
    if not settings.exists():
        with settings.open("xb") as out:
            for key, value in (("ROMDirectory", str(roms)), ("RomMServerURL", server)):
                out.write(ET.tostring(ET.Element("string", name=key, value=value)) + b"\n")
    custom = home / "ES-DE/custom_systems"
    custom.mkdir(parents=True, exist_ok=True)
    root = ET.Element("systemList")
    for name in systems:
        if not tv:
            (roms / name).mkdir(parents=True, exist_ok=True)
        entry = CATALOG[name]
        system = ET.SubElement(root, "system")
        ET.SubElement(system, "name").text = name
        ET.SubElement(system, "fullname").text = entry["title"]
        ET.SubElement(system, "path").text = "%ROMPATH%/" + name
        ET.SubElement(system, "extension").text = " ".join(
            f".{ext} .{ext.upper()}" for ext in entry["extensions"]
        )
        if "arcade" in entry:
            for core in entry["arcade"]:
                cmd = f"{bundle}/bin/retrobox-native {name} %RETROBOXID% %ROM% {core}"
                ET.SubElement(system, "command", label=core).text = cmd
            ET.SubElement(system, "platform").text = "arcade"
            theme = "neogeo" if name.startswith("neogeo") else "arcade"
            ET.SubElement(system, "theme").text = name if "flycast" in entry["arcade"] else theme
            continue
        label = entry.get("core") or entry["native"]
        command = f"{bundle}/bin/retrobox-native {name} %RETROBOXID% %ROM%"
        ET.SubElement(system, "command", label=label).text = command
        ET.SubElement(system, "platform").text = name
        ET.SubElement(system, "theme").text = name
    (custom / "es_systems.xml").write_bytes(b"<loadExclusive/>\n" + ET.tostring(root))
    for folder in ("saves", "states", "system", ".config/retroarch"):
        (home / folder).mkdir(parents=True, exist_ok=True)
    # Keep the PSX card per game; a second shared card would not travel with it.
    options = home / ".config/retroarch/retrobox-core-options.cfg"
    options.write_text(
        'pcsx_rearmed_memcard1 = "libretro"\n'
        'pcsx_rearmed_memcard2 = "none"\n'
        'mupen64plus-pak1 = "memory"\n'
        'reicast_per_content_vmus = "All VMUs"\n'
    )
    (home / ".config/retroarch/retroarch.cfg").write_text(
        f'core_options_path = "{options}"\n'
        'global_core_options = "true"\n'
        'game_specific_options = "false"\n'
        f'savefile_directory = "{home}/saves"\n'
        f'savestate_directory = "{home}/states"\n'
        f'system_directory = "{home}/system"\n'
        f'joypad_autoconfig_dir = "{bundle}/autoconfig"\n'
        f'libretro_info_path = "{bundle}/info"\n'
        'input_joypad_driver = "sdl2"\n'
        'audio_driver = "pulse"\n'
        'video_driver = "glcore"\n'
        'desktop_menu_enable = "false"\n'
        'gamemode_enable = "false"\n'
        'save_file_compression = "false"\n'
        'sort_savefiles_by_content_enable = "true"\n'
        'sort_savefiles_enable = "false"\n'
        'config_save_on_exit = "false"\n'
        'savestate_auto_load = "false"\n'
        'savestate_auto_save = "false"\n'
        'video_fullscreen = "true"\n'
        'quit_press_twice = "false"\n'
        'input_quit_gamepad_combo = "4"\n'
    )


def environment(home, current, tv):
    env = current.copy()
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_DATA_HOME=str(home / ".local/share"), XDG_CACHE_HOME=str(home / ".cache"),
               XDG_STATE_HOME=str(home / ".local/state"), RETROBOX_CLIENT="Wolf" if tv else "Desktop")
    return env


def lock(home):
    handle = (home / ".session").open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.set_inheritable(handle.fileno(), True)
    except OSError:
        handle.close()
        raise
    return handle


def main():
    config = json.loads(Path(sys.argv[1]).read_text())
    args = sys.argv[2:]
    tv = args[:1] == ["--wolf"]
    if tv:
        args = args[1:]
    if args:
        recover_save = len(args) == 3 and args[0] == "--recover-save"
        resolve_save = (len(args) == 4 and args[0] == "--resolve-save" and args[3] in ("local", "cloud")
                        and args[1] in snapshot_systems(config["systems"]))
        if (not (recover_save or resolve_save) or args[1] not in config["systems"]
                or not args[2].isascii() or not args[2].isdigit()):
            sys.exit("Usage: retrobox [--wolf] [--recover-save SYSTEM ROM_ID | --resolve-save SYSTEM ROM_ID local|cloud]")
    root = Path.home() if tv else Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    home = root / "retrobox"
    library = Path(config["library"]) if config["library"] else home / "ROMs"
    # A shared library is owned by the desktop. Never create files beneath its TV mount.
    if tv and not (config["library"] and library.is_dir()):
        sys.exit("Retrobox: shared ROM library unavailable")
    os.umask(0o022 if config["library"] and not tv else 0o077)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    try:
        session = lock(home)
    except BlockingIOError:
        sys.exit("Retrobox is already running in this profile")
    with session:
        if args:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from native import recover
            try:
                game = home / "native" / args[1] / args[2]
                if args[0] == "--resolve-save":
                    from portable import resolve
                    resolve(game, args[3])
                    print("Saved choice for this conflict. Restart Retrobox and launch the game to apply it.")
                    return
                recover(game)
            except (ValueError, OSError) as error:
                sys.exit(f"Retrobox: {error}")
            print("Recovered locally. Check the save before syncing with RomM.")
            return
        prepare(home, library, config["server"], config["bundle"], config["systems"], tv)
        env = environment(home, os.environ, tv)
        env["RETROBOX_BUNDLE"] = config["bundle"]
        env.pop("RETROBOX_CONTROLS", None)
        if config.get("controls"):
            env["RETROBOX_CONTROLS"] = config["controls"]
        native = [s for s in config["systems"] if "native" in CATALOG[s]]
        env["RETROBOX_NATIVE"] = ":" + ":".join(native) + ":"
        env["RETROBOX_SNAPSHOTS"] = ":" + ":".join(snapshot_systems(config["systems"])) + ":"
        env["RETROBOX_DEVICE"] = "Retrobox / " + config["host"] + (" / Wolf" if tv else "")
        env.pop("RETROBOX_READ_ONLY", None)
        env.pop("RETROBOX_COLLECTION_ID", None)
        if tv:
            env["RETROBOX_READ_ONLY"] = "1"
        if config["collectionId"] is not None:
            env["RETROBOX_COLLECTION_ID"] = str(config["collectionId"])
        if not tv and "XAUTHORITY" not in env and (Path.home() / ".Xauthority").is_file():
            env["XAUTHORITY"] = str(Path.home() / ".Xauthority")
        os.chdir(home)
        exe = config["bundle"] + "/bin/es-de"
        os.execve(exe, [exe, "--home", str(home)], env)


if __name__ == "__main__":
    main()