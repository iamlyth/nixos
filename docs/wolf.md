# Wolf on desktopOS

## Before touching the running desktop

Use a separate checkout/worktree so local edits cannot get swept into this test. Run as the GNOME user from the repo root. Don't reset a dirty or divergent checkout. Don't change `flake.lock`.

```sh
python3 scripts/wolf-check.py
ip route get 10.23.30.10
sudo nixos-rebuild list-generations
readlink -f /run/current-system
nix build --no-link --no-write-lock-file .#nixosConfigurations.desktopOS.config.system.build.toplevel
sudo nixos-rebuild dry-activate --flake .#desktopOS
```

Check the **running** kernel/Mesa, `amdgpu` node, free space on `/var/lib`, Steam roots, RetroDECK, Sunshine and active games. The script does not start or stop anything; checking library paths can awaken an automount. The route must use the configured wired NIC. Stop here if another service owns a port, the existing Docker setup would be changed, or unrelated units, drivers, networking, display manager, mounts or Home Manager would change unexpectedly. Never switch during a game. Record the current generation number and absolute `/run/current-system` target, and keep both (no garbage collection). Check the running system matches the current boot generation before proceeding.

This enables rootful Docker (bridge, forwarding and packet-filter changes), reloads firewall and udev rules, loads uinput/uhid, adds Moonlight Qt and VA tools, and starts containers. No login, GPU reset or reboot is intended. Docker downloads images on first start. A **test** still changes live services, creates data and can affect USB devices or networking; it does not change the boot default. Use the local terminal. Only after reviewing the dry activation, in the same shell:

```sh
known_good=$(readlink -f /run/current-system)
printf 'Rollback target: %s\n' "$known_good"
sudo nixos-rebuild test --flake .#desktopOS
systemctl status --no-pager wolf wolf-den
sudo journalctl -b -u wolf -u wolf-den --no-pager -n 80
sudo ss -lntup | grep -E ':(47984|47989|47999|48010|48100|48200|48080|8088)\b'
sudo iptables -S INPUT | head -5
sudo iptables -S WOLF_STREAM
curl -fsS http://127.0.0.1:48080/clients/pairing -o /dev/null
sudo curl -fsS --unix-socket /run/wolf-api/wolf.sock http://localhost/api/v1/profiles -o /dev/null
```

Loopback, the addresses listed in `wolfmodule.clients` when they arrive on `enp191s0`, and every device on the Tailscale network can reach Wolf TCP 47984/47989/48010 and UDP 47999/48100/48200.[1] Every other ordinary-network source is dropped: `WOLF_STREAM` admits the listed clients ahead of the rest of the firewall, then drops the rest and logs a rate-limited sample of the dropped packets with its source address (`journalctl -k | grep wolf-stream-drop`). Tailscale is not restricted because this host already trusts that network, and Tailscale's own chain accepts its traffic before `WOLF_STREAM` is consulted. No router, proxy or extra discovery changes. Den's own service refuses to start if 48080 or 8088 is already taken. A separate VLAN policy can still block a client; the drop log shows whether its packets arrive. Den listens on every interface, and the firewall keeps it from the ordinary network and from Wolf's game containers, so it answers from the desktop itself and from the Tailscale network only. From a different LAN device `curl --connect-timeout 3 http://10.23.40.10:48080/` must still fail.

## Pair and play

1. Open Wolf Den's pairing page on the desktop at http://127.0.0.1:48080/clients/pairing, or from a device on your Tailscale network at the desktop's Tailscale address on the same port (`tailscale ip -4` run on the desktop prints that address). Under Clients, choose Pairing Requests.[3] Den has no login: every process on the desktop and every device on your Tailscale network can administer Wolf, so do not publish it further.[2]
2. Add `10.23.40.10` manually in Apple TV Moonlight. Confirm the request is from `10.23.30.10` and enter the displayed PIN **only in Den**. Start **Wolf UI → TV → Steam**. Choose **Start Co-op** instead of **Start** for a shared game. Optionally set a lobby PIN. Use the separate Steam account; approve its QR sign-in in the Steam mobile app or type credentials inside the streamed client, never in chat.[5][6]
3. On GNOME open Moonlight Qt, add `127.0.0.1` and pair that client separately. Launch **Wolf UI** and select the existing Steam lobby below the profiles, then **Join**. Do not start a second Steam instance in the same profile. Use one controller per client and a local-multiplayer game. Test both player assignments. Return to Wolf UI with **Start + Up + RB** or **Ctrl+Alt+Shift+W**. Disconnecting is not the same as stopping the game; stop the lobby before maintenance.[4][7]

**Den compatibility:** Use Den for pairing and inspection first. Do not edit the live TV profile or import default applications until a disposable profile edit has survived a restart. Wolf v2026.12 expects `video_producer_buffer_caps` in API app objects; the pinned Den app form omits it and its binding removes a profile before re-adding it.[18][19][20] This is a source-level risk, not a reproduced runtime failure. Use the stopped-service TOML procedure below for app edits.

### One virtual controller type

Wolf presents every Moonlight pad as a separate **Xbox One** controller, including co-op, Steam and RetroDECK. This does not remap local GNOME devices or rewrite emulator bindings. Xbox emulation trades away features such as DualSense touch and gyro. It cannot undo button swaps or shortcuts handled by Moonlight before transmission.[44]

Before Wolf starts, the module sets `controllers_override` for all existing pairings. The list covers all 16 Moonlight slots without creating unused pads. After startup, `wolf-controllers.service` checks the result through Wolf's local API. A path unit triggers the same check on pairing and settings changes. Only differences are written. Wolf persists the overrides; disabling the helper alone won't clear them.[45][46]

**New pairings:** Wolf creates the client before the path unit can update it. Wait for `verified Xbox` after pairing before the first launch. If you launched immediately, quit the session and start a new one rather than resuming: Wolf copies client settings at launch. Already paired clients need no wait after a rebuild. Check each client separately, then check co-op. Expect `Creating Xbox joypad` for each connected pad:[44][47]

```sh
sudo journalctl -b -u wolf-controllers --no-pager -n 8
sudo journalctl -b -u wolf --no-pager | grep -E 'Creating .*joypad for controller' | tail -n 8
```

### Steam fullscreen behavior

Sway waits for a Steam window to have a title before forcing it fullscreen. This keeps untitled startup windows from taking over the screen. A game that never sets a window title can still request fullscreen itself.

Nix patches the pinned Fedora Sway template [21] at build time. On each Wolf start the module installs it at `/var/lib/wolf/steam-sway.conf` and adds a read-only bind at `/cfg/sway/config` to the managed Steam runner. This works with existing profiles and without library sharing. A custom template mount takes precedence. The launcher copies the template to the writable session home and appends its resolution and startup command [22]. When updating the Steam image, review this template pin too.

After starting **a fresh Steam session** (not just reconnecting), verify the loaded rule:

```sh
C=$(sudo docker ps -q --filter name=WolfSteam)
sudo docker exec -u retro "$C" sh -c 'swaymsg -s "$XDG_RUNTIME_DIR/sway.socket" -p -t get_config' | grep -F 'steam_app_'
# Expect: for_window [class="steam_app_.*" title="."] fullscreen enabled
```

Stop all lobbies before a rollback. A clean `systemctl stop wolf-den wolf` withdraws only the module’s template bind after the broker exits. Switching back to the previous generation then uses the stock template without editing the live TOML. The current generation adds its bind again at the next Wolf start. If Docker is unavailable at shutdown, check the service log and verify the bind is gone before rolling back.

## Trust boundary and data

Wolf, not GNOME, creates the display and PulseAudio sink. The broker has Docker socket, udev and device access. Treat it and Wolf UI's management socket as privileged, **not** a VM security boundary. The gaming runner has no Docker/API socket, host login directory, physical inputs, desktop sound socket, X11 socket or GNOME Wayland mount. It uses a private IPC namespace and shares GPU compute, memory and video hardware.[8][10] Steam uses Sway inside its own session and starts Big Picture. A game exit should return to the virtual session or terminate it. Never add a host desktop runner, external Pulse server, host runtime, X11, PipeWire or physical device mount in Den.[9][11]

- `/var/lib/wolf/cfg` contains writable config, cert and private key. The template is seeded once. Rebuilds preserve pairings and Den changes except for the managed controller type. Socket directories under `/run/wolf-api` and `/run/wolf-stream` are temporary.
- `/var/lib/wolf/profile-data/tv/WolfSteam` is the container home. This pinned launcher uses `profile-data/<profile id>/<runner name>`, **not** the docs' example spelling.[5][8] Steam lives under `.local/share/Steam`; login, manifests, prefixes, shader caches and saves are separate. Den's data and ASP.NET keys use `/var/lib/wolf-den`. Protect backups like credentials.[12] Den uses the local application data directory, explicitly set to `/app` for its database.[13]
- `scripts/wolf-share-library.py` adds individual read-only game binds at `steamapps/common/<folder>` and copies their `appmanifest_<appid>.acf` records into the runner's own `steamapps`. New game mounts take effect on Wolf start; restart only when nobody is streaming. Refresh can update records only for games already mounted. Shared games use the desktop files even if a local copy exists. Update them on the desktop, never during remote play: a read-only bind is not a snapshot. Games that write into their install directory need a different layout.
- **Steam Linux Runtime, Proton (including anti-cheat runtimes), Steamworks Shared, SteamVR and Steam Controller Configs stay private and writable.** Steam's `pressure-vessel` needs write access to the runtime's `files/.ref`. On upgrade Wolf removes the old generated tool mounts and stops copying tool manifests. Existing private installations and unrelated manifests stay in place. When no local files exist, a complete tool manifest identical to the previously shared desktop record moves into a `.wolf-withdrawn-*` backup directory under the runner's `steamapps`. Pending or different tool records are left alone. Steam may install missing tools on demand. If a private tool is incomplete, verify that tool in the streamed Steam client, not the shared game.
- Setting `wolfmodule.desktopSteam = null` stops the helper; it does **not** undo mounts already saved in writable TOML. A Nix generation rollback alone also does not restore that file.
- Steam Cloud only syncs the title's configured files when enabled for that account and game; check the title's Cloud status before exiting. Separate accounts do not inherit each other's saves. Back up non-Cloud saves, including native game folders or Proton `compatdata` paths, separately. Family sharing applies only to eligible titles; simultaneous independent runs generally need a copy per player. One shared lobby is one game process.[14]

### RetroDECK in TV

`wolfmodule.desktopRetrodeck` points at the local RetroDECK data directory. Before the test activation run `./scripts/wolf-check.py --retrodeck` as the desktop user. Check available space on `/var/lib`: the pinned GoW Fedora XFCE image is about 2.46 GiB compressed before layer sharing (allow more unpacked), plus room for two generations of the app's config and data during refresh. Check the preflight for nonstandard paths or missing directories before activating. The optional image pull has a five-minute limit. If it times out, Steam can start without RetroDECK. Check `journalctl -u wolf` and retry with `sudo systemctl restart wolf` when nobody is playing. Do not update the system Flatpak while a session is running.

This is a custom integration, not an upstream Wolf preset. The image supplies Flatpak, Sway and Xwayland; the read-only launcher replaces the XFCE launch function. It uses Wolf's Wayland socket, a private D-Bus session and Wolf audio. The runner has no network, no XFCE session and no host display, session bus, whole desktop Flatpak home or physical input mounts. The Docker setup needs nested user namespaces and allows `NET_ADMIN` for fake-udev controller events in the isolated network namespace. Do not solve launch errors by adding host sockets or privileged mode.[23][24][25]

- **`bwrap: Can't mount proc on /proc` followed by `ldconfig failed`:** Flatpak asks for a fresh procfs in a new PID namespace. Linux refuses it when Docker's locked `/proc` submounts would be hidden. Only the RetroDECK container omits Docker's masked and read-only **procfs** submounts. It keeps the Engine's `/sys` masks, including per-CPU thermal paths, and its own PID namespace. Never bind the host's `/proc` or use host PID mode.[30][31][32][33]
- **Tradeoff:** private PIDs do not make every kernel setting private. GoW's root initialization and Wolf's root input helpers can see more kernel information and may be able to write host-wide controls, including `/proc/sysrq-trigger`. Only use trusted images and content. The runner drops `SYS_ADMIN`. Before accessing the profile, the launcher checks that GoW has switched to a non-root user with no effective capabilities, `no-new-privileges` set and no write access to SysRq. This check does not protect the root helpers.[35][36]
- **`bwrap: pivot_root: Operation not permitted`:** the runner uses the pinned Engine's default-deny seccomp profile with extra rules for Bubblewrap's mount operations (`mount`, `mount_setattr`, `umount2`, `pivot_root`), `clone` with new user and mount namespaces, and `unshare` of a user namespace. Wolf passes the profile inline to the Docker API; neither `seccomp=unconfined` nor daemon-wide changes are needed.[28][29][34]
- The system Flatpak app deployment and system runtimes/extensions are mounted read-only, not installed again. They follow desktop Flatpak updates (targeted version 0.10.10b, KDE 6.11). The runner image is pinned independently in `modules/repo/wolf/retrodeck.toml`; review the entrypoint and Flatpak support before changing its digest.
- **One maintained profile.** `desktopOS` enables `wolfmodule.shareRetrodeckProfile` instead of the narrower `shareRetrodeckSaves`. First finish setup and any component/firmware updates on the desktop. The TV should go straight to ES-DE **without a wizard**. If it asks for first-time setup, quit and check paths, not Reset. The old `/var/lib/wolf/profile-data/tv/WolfRetroDECK` stays untouched, including its private saves. Wolf UI uses a different runner name, `WolfRetroDECKShared`, for the derived profile. No automatic merge. Back up both profiles before testing; keep the desktop `bios/xbox_hdd.qcow2` and `saves/xbox/xemu/xbox-eeprom.bin` together. Xbox snapshots can roll back in-game progress.[40][41]
- **Live in both directions:** `saves`, `states`, `storage`, `ES-DE/gamelists` (including scraped metadata, favorites, history and alternative emulator choices), `ES-DE/collections`, and, if present at Wolf startup, `bios/xbox_hdd.qcow2`. Deleting or resetting these on the TV affects the desktop. ROMs, BIOS except that disk, artwork, themes, custom systems, existing shaders, mods and texture packs are lent read-only. Scrape, install and update on the desktop. xemu resolves a unique nested firmware file if the default path is missing; it never downloads a dump.[37][38][39]
- **RPCS3 disc folders:** If `~/retrodeck/ps3 games` exists when Wolf starts, the shared profile mounts it read-only at the same path. This lets shortcuts in `roms/ps3` use the desktop RPCS3 game list without copying discs. Register games on the desktop first. The folder must be a real directory, not a symlink.
- **Desktop → TV on every launch:** the unprivileged runner reads only this app's `config` and `data` from read-only sources, not the whole `.var/app` or home. Treat the TV profile as trusted: RetroDECK settings can include account data. The source mounts aren't exported to Flatpak. `retrodeck-profile.py` builds a private replacement before swapping it in, redirects absolute app links and keeps original library paths inside the sandbox using a temporary parent plus individual pinned mounts. No ROM or BIOS copy. Logs, cache, audio, displays and input devices are not shared. General TV-only changes in the derived app tree are disposable: change the theme, shaders, graphics and defaults on the desktop. No write-back of these settings.[42][43]
- **TV controls:** the first launch inherits the desktop bindings. At the next launch, compare the last TV mappings to their original desktop seed and carry only changes onto the new desktop settings. This covers dedicated files such as Dolphin pads/Hotkeys, ES-DE input, RPCS3 input profiles, PPSSPP controls and RetroArch remaps, plus recognized input sections/keys in mixed files such as PCSX2, DuckStation, xemu and RetroArch. New or unsupported formats may revert. Device names can differ: select the actual virtual pad in the TV emulator if needed. There is no universal gamepad exit chord. A Moonlight preference is client-local; a control preference stored **in a game save** follows the save. To reset all TV-only mappings, stop the lobby and move the `WolfRetroDECKShared` folder aside with Wolf stopped. Never delete live mountpoints under `/run/wolf-retrodeck`.
- **One session at a time.** Use the GNOME RetroDECK / Configurator shortcuts or `retrodeck-local` / `retrodeck-local --configurator`. Both launchers take the same nonblocking lock on the saves directory as the TV. Raw `flatpak run`, Steam shortcuts and other wrappers bypass this advisory lock. Quit one side completely before opening the other; disconnecting Moonlight can leave the lobby running. If you replace a pinned directory or the Xbox disk (e.g. restore a backup), restart Wolf while idle. To go back to the earlier TV profile, turn off `shareRetrodeckProfile`, restore `shareRetrodeckSaves` only if needed, and rebuild. This does not undo shared writes.
- **Test before switching:** from local Moonlight (`127.0.0.1`) → TV → RetroDECK, compare a known metadata filter, preferred PSX emulator, theme and favorite. Save in game, quit fully, verify the save and favorite on the desktop. Change one TV binding, quit, change a desktop graphics setting, relaunch on the TV and check both. Confirm the desktop mapping did not change. On Apple TV use **Start Co-op**; the second client must **Join**, not launch again. Check both controllers and audio as below.
- `sudo journalctl -b -u wolf --no-pager | grep wolf-retrodeck` checks registration, not launch. While running, use `sudo docker ps --filter name=WolfRetroDECK`, `sudo docker logs -f <runner-name>` and `sudo docker inspect --format '{{json .Mounts}}' <runner-name>`. For short-lived failures start `sudo journalctl -fu wolf` before launching. Check particularly for missing runtime, `bwrap`, Xwayland and device errors. No change to Moonlight pairing or Den is needed.
- Nix owns only the marked TV entry. Do not customize it in Den. A clean Wolf stop removes it without deleting profile data; starting re-adds it unless disabled (`desktopRetrodeck = null`) or prerequisites fail. A disabled startup also removes a marked entry left by a crash. An unmarked conflicting entry is not replaced. Tests: `uv run --no-project --with tomlkit python -B -m unittest discover -s tests`.

#### Temporary configuration layout

Open **TV → RetroDECK** in Wolf. Once ES-DE appears, run this from the repo on the desktop:

```bash
./scripts/wolf-retrodeck-setup.sh
```

The script uses `sudo` for Docker and runs Sway commands as `retro` in the active session. It gives the emulator its own tab and brings new Configurator dialogs forward. Click a window to focus it. **Ctrl+Shift+Space** toggles floating; **Alt+left-drag** moves a floating window and **Alt+right-drag** resizes it.

Save your mappings in the emulator. Fully quitting RetroDECK clears the temporary layout; simply disconnecting Moonlight may leave the session running. No rebuild is needed.

## Acceptance checks before switching

```sh
sudo journalctl -fu wolf -u wolf-den
# In a second terminal during a real stream:
sudo docker ps --format '{{.Names}} {{.Image}}'
sudo docker exec wolf sh -c 'echo "$WOLF_RENDER_NODE $WOLF_ENCODER_NODE $PULSE_SERVER"'
sudo journalctl -b -u wolf --no-pager | grep -Ei 'render|encoder|vaapi|vah26|software|pulse'
python3 scripts/wolf-check.py --inputs
```

Use `vainfo --display drm --device <reported-node>` for capabilities, not proof of usage. Check for `Using h264 encoder: va` or HEVC/AV1 VA selection and nonzero VCN encode activity during motion. The seed omits software encoders. Use `sudo docker inspect --format '{{json .Mounts}} {{json .HostConfig.Devices}}' <runner-name>` for the live `WolfSteam_…` container. Expect the private home, read-only game folders, fake udev, Wolf's display/audio sockets and GPU/session devices. SteamLinuxRuntime and Proton must not appear as separate read-only binds. Verify no desktop sound reaches a silent stream and streamed sound does not play on GNOME unless intentionally playing through local Moonlight. Test closing Steam normally, disconnecting, reconnecting and (with no unsaved progress) terminating just the disposable game runner. A personal desktop frame is a failure.

With an Apple TV pad active and **local Moonlight closed**, run the input check as the unprivileged desktop user. Check GNOME cursor/typing and local Steam controller settings while using remote input. Verify the physical pad still works locally. The upstream rule alone allows group `input`; the early desktop rule strips ACL access, sets seat9 and locks permissions to root before later rules. Host enumeration is not proof of read access. Also check for a second remapped device from the root InputPlumber service. Test a different local Steam title and the TV game simultaneously, then test the shared lobby. Local physical pads remain visible to local Steam; close its controller test or competing game when deliberately forwarding that pad via Moonlight.[15][16][17]

With no running games, verify persistence *after pairing*, then reopen Den and both clients without re-pairing:

```sh
sudo sha256sum /var/lib/wolf/cfg/{config.toml,cert.pem}
sudo systemctl restart wolf.service
systemctl is-active wolf wolf-den
sudo sha256sum /var/lib/wolf/cfg/{config.toml,cert.pem}
```

If all checks pass, persist with `sudo nixos-rebuild switch --flake .#desktopOS`. Keep this revision in the checkout used for future rebuilds. Do not switch from a different branch accidentally.

## Rollback and updates

- From the same test shell: `sudo systemctl stop wolf-den wolf` then `sudo "$known_good/bin/switch-to-configuration" test`. Do not reboot. After a permanent switch, if the immediately previous generation was the recorded good one use `sudo nixos-rebuild switch --rollback`; otherwise select the recorded generation with `sudo nix-env -p /nix/var/nix/profiles/system --switch-generation NUMBER` then `sudo /nix/var/nix/profiles/system/bin/switch-to-configuration switch`. Recheck GNOME, networking and services. This preserves images and writable state; it does not undo data migrations. Never prune Docker or remove game directories for a rollback.
- Before maintenance, end all lobbies and stop both services. Back up `/var/lib/wolf` and `/var/lib/wolf-den` to private storage with sufficient space. For example, `sudo cp -a --reflink=auto /var/lib/wolf /var/lib/wolf-den /path/to/empty-private-backup/` with an existing destination. Check the pinned Wolf release schema, udev rules and Den/UI API compatibility before changing digests. Resolve each reviewed tag via `sudo docker buildx imagetools inspect ghcr.io/games-on-whales/wolf:stable` (likewise `wolf-den:stable`, `wolf-ui:main`, `steam:fedora`, `pulseaudio:fedora`) and use its manifest digest. Change only `modules/repo/wolf.nix` and `modules/repo/wolf/seed.toml`, then rebuild/test as above. On the next Wolf start `scripts/wolf-migrate-images.py` repins just the seeded Wolf UI and Steam entries in `config.toml` (same profile, title and image repository), keeping a `config.toml.prev`; identity, paired clients and Den edits stay untouched. Never copy the seed over runtime state or hand-edit the live file. Restore matching state from backup if rolling back a schema migration.

## Sources

[1] https://games-on-whales.github.io/wolf/stable/user/quickstart.html
[2] https://github.com/games-on-whales/wolf-den
[3] https://github.com/games-on-whales/wolf-den/blob/3bf48add9a14779414367615b0140a8c6704a2cb/WolfLeash/Components/Layout/MainLayout.razor
[4] https://games-on-whales.github.io/wolf/stable/user/wolf-ui.html
[5] https://github.com/games-on-whales/wolf-ui/blob/c54256fc40abd51a97a4da4c9790ba6979a60a7d/src/Scenes/Main/Body/Apps/App.cs
[6] https://github.com/games-on-whales/wolf-ui/blob/c54256fc40abd51a97a4da4c9790ba6979a60a7d/src/Scenes/Main/Body/Apps/App.tscn
[7] https://github.com/games-on-whales/wolf-ui/blob/c54256fc40abd51a97a4da4c9790ba6979a60a7d/src/Scenes/Main/Body/Lobby/Lobby.tscn
[8] https://games-on-whales.github.io/wolf/stable/user/configuration.html
[9] https://github.com/games-on-whales/wolf/blob/v2026.12/src/moonlight-server/state/default/config.v7.toml
[10] https://github.com/games-on-whales/wolf/blob/v2026.12/src/moonlight-server/sessions/common.cpp
[11] https://github.com/games-on-whales/gow/blob/edf2fd0634a7d65ec595c82fafdff4e7e4051997/apps/steam/build-fedora/scripts/startup.sh
[12] https://github.com/games-on-whales/gow/blob/edf2fd0634a7d65ec595c82fafdff4e7e4051997/apps/steam/build-fedora/scripts/system-services.sh
[13] https://github.com/games-on-whales/wolf-den/blob/3bf48add9a14779414367615b0140a8c6704a2cb/WolfLeash/Database/WolfLeashDbContext.cs
[14] https://partner.steamgames.com/doc/features/cloud
[15] https://games-on-whales.github.io/wolf/stable/user/troubleshooting.html
[16] https://github.com/games-on-whales/wolf/blob/v2026.12/85-wolf.rules
[17] https://github.com/ShadowBlip/InputPlumber/blob/v0.86.0/src/input/manager.rs
[18] https://github.com/games-on-whales/wolf/blob/1794ab4444981d4e03f71ab729f3a1d2cafcdf4b/src/moonlight-server/events/reflectors.hpp
[19] https://github.com/games-on-whales/wolf-den/blob/3bf48add9a14779414367615b0140a8c6704a2cb/WolfLeash/Components/Pages/Apps/SubComponent/AppForm.razor
[20] https://github.com/games-on-whales/GamesOnWhales.Wolf.Net.Bindings/blob/e1695aa0ecbf07bd8634dc4541e0967ab608c8f9/GamesOnWhales.Wolf.Net.Bindings/WolfApi.ProfileHelpers.cs
[21] https://github.com/games-on-whales/gow/blob/edf2fd0634a7d65ec595c82fafdff4e7e4051997/images/base-app/build-fedora/configs/sway/config#L106-L113
[22] https://github.com/games-on-whales/gow/blob/edf2fd0634a7d65ec595c82fafdff4e7e4051997/images/base-app/build-fedora/scripts/launch-comp.sh#L29-L42
[23] https://github.com/games-on-whales/gow/blob/edf2fd0634a7d65ec595c82fafdff4e7e4051997/apps/xfce/build-fedora/Dockerfile
[24] https://github.com/games-on-whales/gow/blob/edf2fd0634a7d65ec595c82fafdff4e7e4051997/apps/xfce/build-fedora/scripts/startup.sh
[25] https://docs.flatpak.org/en/latest/flatpak-command-reference.html#flatpak-run
[26] https://github.com/RetroDECK/RetroDECK/blob/0.10.10b/functions/other_functions.sh#L659-L825
[27] https://github.com/RetroDECK/components/blob/fcd0d72995d7aa2e741e2753ac6914025b2ff1ac/retroarch/component_prepare.sh#L44-L65
[28] https://github.com/moby/moby/blob/docker-v29.10.1/vendor/github.com/moby/profiles/seccomp/default.json
[29] https://github.com/moby/moby/blob/docker-v29.10.1/daemon/seccomp_linux.go#L46-L55
[30] https://github.com/flatpak/flatpak/blob/1.18.6/common/flatpak-run.c#L2968-L2989
[31] https://github.com/torvalds/linux/blob/v7.3/fs/namespace.c#L6581-L6669
[32] https://github.com/moby/moby/blob/docker-v29.10.1/daemon/create_unix.go#L25-L32
[33] https://github.com/moby/moby/blob/docker-v29.10.1/daemon/pkg/oci/defaults.go#L191-L218
[34] https://github.com/containers/bubblewrap/blob/v0.13.1/bubblewrap.c#L3057-L3067
[35] https://github.com/gregkh/linux/blob/v7.3.5/Documentation/admin-guide/sysrq.rst#L44-L46
[36] https://github.com/games-on-whales/wolf/blob/1794ab4444981d4e03f71ab729f3a1d2cafcdf4b/src/moonlight-server/runners/docker.cpp#L261-L292
[37] https://github.com/RetroDECK/components/blob/fcd0d72995d7aa2e741e2753ac6914025b2ff1ac/es-de/component_prepare.sh#L16-L23
[38] https://github.com/RetroDECK/components/blob/fcd0d72995d7aa2e741e2753ac6914025b2ff1ac/xemu/component_prepare.sh#L23-L33
[39] https://xemu.app/docs/required-files/
[40] https://xemu.app/docs/faq/
[41] https://xemu.app/docs/snapshots/
[42] https://github.com/RetroDECK/components/blob/fcd0d72995d7aa2e741e2753ac6914025b2ff1ac/es-de/component_prepare.sh
[43] https://gitlab.com/es-de/emulationstation-de/-/blob/master/es-app/src/GamelistFileParser.cpp#L185-206
[44] https://github.com/games-on-whales/wolf/blob/1794ab4444981d4e03f71ab729f3a1d2cafcdf4b/src/moonlight-server/control/input_handler.cpp#L57-L182
[45] https://github.com/games-on-whales/wolf/blob/1794ab4444981d4e03f71ab729f3a1d2cafcdf4b/src/moonlight-server/api/endpoints.cpp#L550-L587
[46] https://github.com/moonlight-stream/moonlight-common-c/blob/b9260364ceec3cdf41cd617aab11a7a0bdbdbc6c/src/InputStream.c#L15
[47] https://github.com/games-on-whales/wolf/blob/1794ab4444981d4e03f71ab729f3a1d2cafcdf4b/src/moonlight-server/state/sessions.hpp#L72-L105
