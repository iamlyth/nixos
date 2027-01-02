# Retrobox — standalone RomM client for NixOS

Experimental, opt-in, x86_64-linux. This builds [ES-DE with RomM and Sigil](https://gitlab.com/edoren/emulationstation-de/-/tree/1434d5785182cfe3a658131f9b460ff9f9f15cd6) from source, plus RetroArch, the selected libretro cores and optional standalone emulators. It does not launch or migrate RetroDECK. The flake exports `nixosModules.retrobox`. `desktopOS` imports and enables the module; other hosts opt in separately.

## Try it without switching NixOS generations

On a graphical x86_64 NixOS desktop with flakes enabled:

```sh
XDG_DATA_HOME="$HOME/.local/share/retrobox-trial" nix run --refresh github:iamlyth/nixos/retrobox#retrobox
```

This builds ES-DE from source the first time. It does not enable a service, change the Wolf broker or import RetroDECK. The trial stores its own files in `~/.local/share/retrobox-trial/retrobox`. Use the same command to resume it. For a permanent desktop + TV installation use the module below and pair fresh profiles. The trial is a real RomM client: once paired it can write cloud saves. Start with a disposable game, not an irreplaceable save.

## Enable on one computer

Copy `modules/repo/retrobox.nix` and its sibling `modules/repo/retrobox/` together. The defaults require permission for `libretro-snes9x`, `libretro-genesis-plus-gx` and the unfree MAME and FinalBurn packages in the host's Nixpkgs policy. To skip them, uncomment the `systems` line below. For a host file under `hosts/`, the minimal example is:

```nix
{
  imports = [ ../modules/repo/retrobox.nix ];
  programs.retrobox = {
    enable = true;
    # Optional first-run URL; leave unset to enter it at pairing.
    # server = "https://romm.example.org";
    # Set the numeric ID of a regular RomM collection to narrow the remote list.
    # collectionId = 42;
    # systems = [ "gb" "gbc" "gba" "nes" "psx" "n64" "ps2" "gc" "wii" ];  # example without unfree cores
  };
}
```

Alternatively import `inputs.<your-input>.nixosModules.retrobox` from the parent flake. In a Git-backed flake, track the module **and its sibling directory**. Use the same nixpkgs revision and system selection on all clients. The tested unstable revision is `dc6ea0273c338051f4e9a3cbfc6f6525e1a04aa0`. Build the launcher alone before a switch: `nix build .#nixosConfigurations.<host>.config.programs.retrobox.package`. This does not activate a system. The app is `retrobox` or **Retrobox** in the application menu.

1. On an empty library choose **ROMM**. Otherwise use **ROMM INTEGRATION → LOGIN SETTINGS**. Set the server URL and choose **START PAIR**. Use the same RomM account but pair each computer and the Wolf profile separately. Keep credentials out of Nix. A configured URL seeds new profiles; it does not replace existing tokens.
2. Refresh the library. A regular collection ID restricts remote listing; it does not delete local files, continuously mirror a collection, or retroactively unpair installed games. Set it before the first sync. Downloads are on demand on the laptop and desktop. GB, GBC, GBA, NES, SNES, Genesis / Mega Drive, Master System and Game Gear also accept `.zip` and `.ZIP` as single-file games. Keep **one playable cartridge per ZIP**. RetroArch reads it directly and names the save after the ZIP, not the file inside. Leave the archive intact in RomM. Multi-ROM packs, other archive formats and multi-file RomM entries are not supported.
3. Keep the exact same RomM ROM record and revision. Keep the downloaded filename; the displayed title comes from RomM, with disambiguation for duplicates. Initial local matching is by filename, not hash. Two installed games in the same save directory with the same filename stem (e.g. `Game.n64` and `Game.z64`) are blocked before launch or save sync. Keep only one image or give each a distinct name in RomM before downloading. Do not point this at an existing renamed game directory. No RetroDECK saves, settings, or themes are imported.
4. Except for [arcade](#arcade-high-scores-and-game-controls), use an **in-game save**, not an emulator state. Retrobox checks the private default channel before play. Exit normally and wait for **IN-GAME SAVE SYNC COMPLETE** before starting on another device. If upload fails, reopen the game on this device first. There is no global lock or background uploader when Retrobox is closed. See [save migration](#save-migration-and-cross-device-play).

If you paired with a build that hid ZIPs, relaunch with the same profile and refresh the RomM library. You don’t need to pair again or rescan the server. Keep the ZIP’s filename stable; don’t install a loose ROM with the same stem next to it.

## PSX and N64

These are included by default. An explicit `systems` list replaces the default; add `"psx"` and `"n64"` to that list. For **only** these two set `programs.retrobox.systems = [ "psx" "n64" ];`.

- **PlayStation:** use `pcsx_rearmed` in RomM and one self-contained `.chd` per game. The first memory card is a per-game `.srm`; slot 2 is off. No automatic conversion of DuckStation saves or importing shared cards. Exclude multi-disc games: an individual disc CHD may be listed but there is no disc-set grouping or shared card across discs. No BIN/CUE, M3U or PBP support in this profile. HLE worked for the test disc. For games needing a real BIOS, see [firmware retrieval](#firmware-and-private-data). See [PCSX ReARMed firmware](https://docs.libretro.com/library/pcsx_rearmed/#bios).
- **Nintendo 64:** use `mupen64plus_next` in RomM, not `parallel_n64`. Set player 1 to Memory Pak for games using it. The core stores cartridge saves and Controller Paks together in the same game-specific `.srm`. Do not substitute separate `.eep`, `.mpk` or `.fla` files. SRAM and a player-one Controller Pak write were tested independently; EEPROM and FlashRAM were preserved as bytes, not separately exercised by a game.
- The isolated profile regenerates its core options at startup and ignores per-game overrides to keep the save layout stable. The optional Qt desktop menu is disabled; ES-DE and RetroArch's in-game menu remain available. Audio, firmware-dependent titles and physical controllers still need a real device test.

## Tested EmulatorJS format combinations

| System | Core slug | File | Test save bytes |
| --- | --- | --- | ---: |
| Game Boy | `gambatte` | `.gb` | 8192 |
| Game Boy Color | `gambatte` | `.gbc` | 8192 |
| Game Boy Advance | `mgba` | `.gba` | 32768 |
| NES | `fceumm` | `.nes` | 8192 |
| PlayStation | `pcsx_rearmed` | `.chd` (single disc) | 131072 |
| Nintendo 64 | `mupen64plus_next` | `.z64`, `.n64`, `.v64` | 296960 |
| SNES | `snes9x` | `.sfc`, `.smc` | 8192 |

The table describes **emulator file tests**, not a guarantee that the browser understands every new snapshot. [RomM 5.5.1's web player](https://github.com/rommapp/romm/blob/9a6c9dbb6a37b1a9329ff1a91b12ca7ea38ca79d/frontend/src/components/Player/EmulatorJSPlayer.vue#L763-L769) downloads the stored bytes without requesting [emulator conversion](https://github.com/rommapp/romm/blob/9a6c9dbb6a37b1a9329ff1a91b12ca7ea38ca79d/backend/endpoints/saves.py#L1097-L1106). Use the matching core. Never load a private Retrobox bundle, a clock ZIP, a split N64 save or a save state as raw SRAM. If another client uploaded a split save, resume in Retrobox and make a new in-game save before using the browser. Opening and quitting without changing progress won't replace the other client's snapshot. Genesis Plus GX (Genesis, Master System and Game Gear) is not recommended in the browser: its post-boot injection probe truncated 8192 bytes to 2. Keep clock-dependent games out of the initial pilot.

## Arcade: high scores and game controls

The MAME and FinalBurn defaults follow [RomM 5.5.1's EmulatorJS list](https://github.com/rommapp/romm/blob/5.5.1/backend/utils/emulatorjs_cores.py#L5-L22). The first core in each row is the default. Change it for an individual game with **Edit This Game’s Metadata → Alternative Emulator** in ES-DE. Pick the same core in each client; the ES-DE choice itself is local. If you use an explicit `systems` list, add the platform keys you need. The MAME and FinalBurn packages require the host's unfree policy to allow them.

| RomM platform / system key | RetroArch core choices |
| --- | --- |
| `arcade` | `mame2003_plus`, `mame2003`, `fbneo`, `fbalpha2012_cps1`, `fbalpha2012_cps2` |
| `mame` | `mame2003_plus`, `mame2003` |
| `fba` | `fbneo`, `fbalpha2012_cps1`, `fbalpha2012_cps2` |
| `fbneo`, `neogeoaes`, `neogeomvs` | `fbneo` |
| `naomi`, `naomigd`, `naomi2`, `atomiswave` | `flycast` |

Keep the **original short set name** and its intact `.zip`, one ZIP per RomM entry. Arcade ZIPs hold multiple board chips. Remote installs allow up to 1,024 entries and 512 MiB compressed or expanded, with CRC checks. Use a compatible, preferably full non-merged set. Parents and samples are not resolved automatically. Only Flycast supports the board BIOS and paired GD-ROM workflow below. The cores are packaged, not the game data. A core being listed doesn't mean a particular revision boots or supports states.

- **Play:** Retrobox requests a local checkpoint every 60 seconds via RetroArch's private stdin (reserve slot 0). It also enables automatic state saving on exit and loading on launch **only for arcade**. Don't change slots while relying on checkpoints. Exit normally and let ES-DE finish syncing before changing clients.
- **Keep scores:** A clean exit stores the resume state and data written to the core's save directory in the `retrobox-v1` RomM save. Each core gets its own folder per RomM game. Switch back to the original core to continue. The driver name and ZIP digest must match. The previous local bundle is retained. These are rolling saves, **not a permanent leaderboard**. Back up important `current.sav` files before changing ROMs or upgrading cores. No import of existing RetroDECK progress.
- **After a crash:** See [Interrupted sessions](#interrupted-sessions) below. Checkpoints are not uploaded in the middle of a game. If RetroArch crashes but the launcher completes its checks, explicit recovery can promote a complete, newer slot-0 checkpoint. If a load isn't confirmed, RetroArch reports a state error, or the launcher itself is killed before it can finish checking, Retrobox keeps `current.sav` and blocks automatic promotion of the unverified session, even with `--recover-save`. Back up the whole game folder before inspecting `pending` or reverting to the last clean save.
- **Controls:** Click **L3 + R3** → **Quick Menu → Controls → Port 1 Controls**, adjust the mapping, then **Manage Remap Files → Save Game Remap File**. Use a game remap, not a core remap. Desktop and Wolf exchange the logical remap on exit through `/var/lib/retrobox/controls`, keyed by platform, RomM ID and core. The dedicated bind is writable; ROMs remain read-only for Wolf. The TV session UID must match the desktop library owner ([Wolf default](https://github.com/games-on-whales/wolf/blob/v2026.12/src/moonlight-server/state/serialised_config.hpp#L17-L23) is 1000). Laptop and standalone profiles keep local remaps. Bind physical controllers separately. No remaps or pairing information are part of the save.
- **Browser:** RomM can store [state files](https://github.com/rommapp/romm/blob/5.5.1/backend/endpoints/states.py#L116-L149), but [the web player passes their bytes straight to EmulatorJS](https://github.com/rommapp/romm/blob/5.5.1/frontend/src/views/Player/emulatorJSRuntime.ts#L279-L281). [RetroArch frames its core state](https://github.com/libretro/RetroArch/blob/v1.22.2/tasks/task_save.c#L397-L448) and Retrobox packages that with other files. Neither unwrapping it nor using the same core name guarantees a compatible native/WebAssembly build. The browser's saves and states are left alone. Use another Retrobox client or stream Wolf for continuity.

### Flycast: Dreamcast and arcade

Retrobox uses the [RetroArch Flycast core](https://docs.libretro.com/library/flycast/), not a standalone app. All of these platforms are enabled by default. Keep the original filenames; the arcade driver uses the **case-sensitive** ZIP stem.

- **Dreamcast** (`dc` in RomM, `dreamcast` in Retrobox): one `.chd` or `.cdi` per entry. Use in-game saves. GDI track sets and disc switching aren't supported.
- **NAOMI, NAOMI 2 and Atomiswave cartridges:** one intact shortname `.zip` per game. The arcade resume, high-score and per-game remap rules above apply. Flycast's `reicast` save folder travels with the state. A NAOMI 2 state alone can be 108 MiB: allow time for upload and check any proxy upload limits.
- **NAOMI GD-ROM** (`naomi`, `naomigd`, `naomi2`): group a shortname ZIP and one matching CHD **in a single RomM game folder**, with the CHD beside the ZIP or nested under it. Example: `Ikaruga/ikaruga.zip` and `Ikaruga/ikaruga/gdl-0010.chd`. Use **Install on Device → desktop** for these sets, not the ES-DE downloader. Two independent RomM records won't be combined. The [board definition](https://github.com/flyinghead/flycast/blob/b515623c6a88a10b76417891119cbe5c02faee23/core/hw/naomi/naomi_roms.cpp) determines the required disc ID. A CHD on its own is not an arcade launch target.

The installer publishes the pair together as `ikaruga.zip/ikaruga.zip` and `ikaruga.zip/ikaruga/gdl-0010.chd` under the platform directory. ES-DE lists the outer folder as one game and links it by its `.retrobox-<RomM-ID>` marker. The resume check covers the ZIP and the CHD. Don't rename or split the folder.

## PCSX2 and Dolphin: desktop and Wolf

The trial and module now include `ps2`, `gc` and `wii`. Reuse your trial directory, refresh the RomM library and try a single GameCube disc first (no BIOS required). For PS2, [upload your BIOS to RomM once](#firmware-and-private-data) or supply a single local `.bin` under `system/ps2/`. The image formats are listed below. Do not unzip cartridge games or change their RomM records for this.

Connect all players **before launching the game**. For Wolf co-op, join the same lobby in ES-DE first. Each launch uses the gamepads SDL sees in that session, in enumeration order. The [Wolf broker](wolf.md#one-virtual-controller-type) presents separate virtual Xbox pads; a local launch sees local controllers instead. No Steam Input template, GNOME device passthrough, or RetroDECK input profile is required. The TV runner refuses a padless disc launch. Return to ES-DE and relaunch after changing players; hot-joining a running game isn't guaranteed.

- **Exit to ES-DE:** save in-game first, then on player one hold **Back/Select** and click **R3** (right stick). This avoids [Moonlight tvOS potentially turning Select + Start into Guide](https://github.com/moonlight-stream/moonlight-ios/blob/e4ba712ac79d5821d16c907625ce9e8f5fd89bcc/Limelight/Input/ControllerSupport.m#L251-L282). Wait for sync before quitting the stream. This shortcut is for PCSX2 and Dolphin only; RetroArch still uses Start + Select.
- **PS2:** two DualShock 2 ports. Bottom/right/left/top → Cross/Circle/Square/Triangle. Bumpers → L1/R1, triggers → L2/R2. Standard sticks, stick clicks, D-pad, Select and Start. No pressure-sensitive face buttons or multitap.
- **GameCube:** up to four pads. Bottom/right/left/top → A/B/X/Y. Right bumper → Z, triggers → analog L/R and their clicks, right stick → C-stick.
- **Wii:** up to four emulated Wii Remotes with Nunchuks. Bottom/right/left/top → A/B/1/2. Left stick → Nunchuk, right stick → pointer, left bumper/trigger → C/Z, right bumper → shake, Back/Start → −/+, left stick click → Home. This is a starting layout, not a substitute for every motion, sideways or extension-specific control scheme.

Positions refer to **what SDL receives**, not printed labels. Moonlight can swap buttons before Wolf receives them. Retrobox regenerates the pad bindings in the game's private `local/pads/` directory and keeps desktop keyboard mode separate. Both use the same in-game save. Emulator bindings, ES-DE navigation and Moonlight preferences aren't uploaded; control options stored by a game in its own save can travel with it. The standalone trial does not install a Wolf tile.

## Console save sync

Enable the same systems on each NixOS client. `systems` **replaces** the default. SNES, Genesis / Mega Drive, Master System, Game Gear and PSP are enabled by default. For the defaults plus experimental Xbox:

```nix
programs.retrobox.systems = [
  "gb" "gbc" "gba" "nes" "psx" "n64"
  "dreamcast" "ps2" "gc" "xbox" "wii" "psp"
  "arcade" "mame" "fba" "fbneo" "neogeoaes" "neogeomvs"
  "naomi" "naomigd" "naomi2" "atomiswave"
  "snes" "megadrive" "gamegear" "mastersystem"
];
```

Use one linked, single-file RomM entry per game for the systems in the table. **Pair each device separately to the same RomM account** and keep the same server, ROM ID, filename, region and revision. Only the desktop manages the shared ROM files for Wolf. Local games with no RomM ID are refused by the native launcher. The title displayed by ES-DE is independent of the file. Existing Retrobox saves are handled automatically. No import of unrelated cards, RetroDECK saves or emulator profiles.

| System key | Emulator | Accepted images | Portable content per RomM game |
| --- | --- | --- | --- |
| `dreamcast` | Flycast | CHD, CDI | [Per-game VMUs](https://github.com/flyinghead/flycast/blob/b515623c6a88a10b76417891119cbe5c02faee23/shell/libretro/oslib.cpp#L40-L68), not the system flash |
| `ps2` | PCSX2 | ISO, CHD | A standard per-game `.ps2` memory card, not the private directory |
| `gc` | Dolphin | ISO, GCM, RVZ, CISO | Slot A GCI folder, no shared card |
| `xbox` | xemu (experimental) | Xbox disc ISO | Per-title game files only, not the HDD delta; see below |
| `wii` | Dolphin | ISO, RVZ, WBFS, CISO | Disc title's `data/` only, not the NAND, SD or system titles |
| `psp` | PPSSPP | ISO, CSO | [Memory stick](https://github.com/hrydgard/ppsspp/blob/ee224a78aaec4f103eb1fc0cc41f6273b3336f10/libretro/libretro.cpp#L1270-L1315) `PSP/SAVEDATA` only; the matching assets ship in the Nix package |
| `megadrive` | Genesis Plus GX | MD, GEN, BIN | Per-game battery save |
| `mastersystem` | Genesis Plus GX | SMS | Per-game battery save |
| `gamegear` | Genesis Plus GX | GG | Per-game battery save |

The last three need `libretro-genesis-plus-gx` allowed by the host. A game must actually write persistent data. Games requiring multiple discs, saves shared between titles, console-bound data, clocks and non-arcade save states are not covered.

**PSP on Wayland:** Retrobox uses XWayland for PSP games on both desktop and Wolf. The bundled PPSSPP core needs GLX to initialize OpenGL. Wolf already enables XWayland. Other cores keep RetroArch's automatic context selection.

### Save migration and cross-device play

**Do not delete or rename saves.** Quit old desktop and Wolf sessions, update both clients, and start with the profile that has the progress you want. Use the same RomM account and ROM file on each device. Back up that game's whole local directory before a first test. Migration is per game on launch, not a bulk change at rebuild time.

- **Console games:** The launcher reads and writes [RomM 5.5.1 snapshots](https://github.com/rommapp/romm/blob/5.5.1/backend/endpoints/snapshots.py) on the owner's private, non-hardcore `default` channel, not ES-DE's old sync queue. It uses [Sigil 2.3.0](https://github.com/rommapp/argosy-sigil/tree/d42e091d65ded2c88bb6616806464d164093b9eb/docs) to identify and convert saves, or the standard battery bytes for NES/SNES. It does not upload `RBX1` to this channel. For example, PCSX2 uses `Mcd001.ps2` locally and a per-game `.ps2` file on the wire. PPSSPP uses the game's matching `SAVEDATA` folders, not the whole memory stick. For [N64](https://github.com/rommapp/argosy-sigil/blob/d42e091d65ded2c88bb6616806464d164093b9eb/docs/platforms/n64.md#sync), Retrobox accepts Sigil regions and matching Mupen64Plus-Next images. It publishes the full 296,960-byte native `.srm` (including controller paks) for both Sigil and EmulatorJS. Game Boy and Game Boy Color accept Sigil clock archives but publish plain RAM; Gambatte's separate clock stays local. A clock embedded in mGBA's buffer travels with the native image. Keep the same region, revision and game ID. Unknown, damaged, mixed-game, incompatible or ambiguous layouts can stop play rather than guess.
- **First launch:** Retrobox keeps the original marked raw file and `.srm.rommid` in `saves/` as a backup, or keeps the existing local bundle. New progress lives under `native/<system>/<RomM-ID>/`. It saves an initial `before-snapshots.sav` if there is existing local data. If the default channel has no **in-game save**, even if it already has emulator states, the launcher checks for the old matching core's `autosave` or the last `retrobox-v1` save for that system. Any existing state slots stay on the channel. It verifies downloads and preserves an imported legacy copy as `legacy-server.srm` or `legacy-server.sav`. It publishes a converted save only if there is progress. It never asks RomM to delete old slots. Do not alternate with older Retrobox releases: they write to the old path.
- **After migration:** `snapshot.json` records the last confirmed snapshot, game identity and Sigil state. The profile binds the game to the server, user and ROM file. The launcher reads the ROM to verify the file on each launch, so large disc images may take longer to start. Cartridge ZIPs can include non-playable notes. For Sega ZIPs the cloud uses the cartridge name without RomM version tags, while local SRAM keeps the ZIP name. Put the playable cartridge first for [Argosy](https://github.com/rommapp/argosy-launcher/blob/v3.16.2/app/src/main/kotlin/com/nendo/argosy/data/emulator/ArchiveRomNaming.kt); it can pick a README ahead of the game. A clean local copy can pull newer progress; an unsent save is retried against its known parent. The launcher rechecks the channel, includes the expected parent, leaves unrelated state slots to inherit and verifies the new snapshot by reading it back. A server, authorization or conversion error blocks launch or leaves the just-finished save on this device. A cloud removal is not a request to discard local progress. No console save-state transfer or cross-device clock accuracy is promised.
- **Conflict:** If the copies disagree without a safe common base, the launcher stops before play, keeping both. Close Retrobox, back up the game directory and compare the copies. A separate `conflict-<digest>.sav` preserves the local version beyond the next save rotation. For the profile with `conflict.json`, use `retrobox --resolve-save SYSTEM ROM_ID cloud` to take RomM's copy, or `retrobox --resolve-save SYSTEM ROM_ID local` to append this device's progress. For Wolf, run inside that profile with `--wolf` before `--resolve-save`. The choice applies on the next launch only if both versions still match; it is not a force-overwrite. Never bypass a binding error by editing a marker or deleting receipts.
- **Argosy:** The target is [Argosy's default channel](https://github.com/rommapp/argosy-launcher/blob/v3.16.2/app/src/main/kotlin/com/nendo/argosy/data/sync/snapshot/SnapshotChannels.kt) with an emulator that can read the game's Sigil unit. This is not a claim of a tested Android device or support for every Android emulator. Check a disposable save in both directions before trusting a new client. Use a normal in-game save, not suspend, rewind or a save state.
- **Arcade only:** ES-DE still negotiates the `retrobox-v1` slot with the `retrobox-<system>-v1` provider. Those core-specific scores and resume states require another Retrobox client. Do not open the bundle as an ordinary memory card.

### Firmware and private data

Upload your own BIOS files (raw unless noted below) once in RomM under the appropriate platform. Retrobox uses the **current profile’s ES-DE pairing** (`platforms.read`, `firmware.read`) on the first game launch that needs them. It checks the size and RomM checksum before publishing each file locally. Existing files win. There is no firmware upload, automatic replacement, background mirroring, or cross-client file sharing. No BIOS is distributed here.

Paths below are relative to the **Retrobox profile**, not the ROM library. Desktop, trial, and Wolf each fetch their own private copy. Keep BIOS files and their directories inside the profile: symlinks are rejected, even for systems with an optional BIOS. Never put firmware, account tokens or disks in the Nix store.

- **PS2:** upload a raw 4–8 MiB `.bin` under PlayStation 2. Retrobox prefers RomM-verified dumps, then common US retail revisions, then filename and ID. It skips unrelated images without the PS2 ROM directory markers and caches one image as `system/ps2/romm.bin`; PCSX2 keeps writable sidecars separate. A single local `.bin` (any case) overrides retrieval; multiple local images are an error. To choose a different BIOS, quit Retrobox and move the cached file **outside** that folder before installing one override or relaunching to download again.
- **PSX:** PCSX ReARMed looks in `system/`. The first available 512 KiB BIOS in this order is fetched: `scph5501.bin`, `scph5500.bin`, `scph5502.bin`, `psxonpsp660.bin`, `scph101.bin`, `scph7001.bin`, `scph1001.bin` (case-insensitive on RomM).
- **Dreamcast:** `dc_boot.bin` or `boot.bin` → `system/dc/dc_boot.bin`. No writable flash is fetched. PSX and Dreamcast can fall back to built-in emulation when firmware is unavailable. GameCube and Wii discs do not need a BIOS.
- **Flycast arcade:** upload intact [BIOS archives](https://docs.libretro.com/library/flycast/#bios) as **firmware**, not games. Use `naomi.zip` for NAOMI and NAOMI GD-ROM, `naomi2.zip` for NAOMI 2, `awbios.zip` for Atomiswave. Each profile checks `system/dc/` first, then the matching RomM platform, shared NAOMI and Dreamcast, in that order. No arcade HLE fallback. For [boards with their own BIOS](https://github.com/flyinghead/flycast/blob/b515623c6a88a10b76417891119cbe5c02faee23/core/hw/naomi/naomi_roms.cpp), upload `hod2bios.zip` (`hotd2`, `hotd2e`, `hotd2o`, `hotd2p`) or `airlbios.zip` (`alpilot`, `alpilotj`) to RomM. Retrobox fetches the selected archive **instead of** `naomi.zip` and verifies ZIP members before caching.
- **Xbox:** only `Complex.bin` (or `Complex_4627.bin`) and `mcpx_1.0.bin` are fetched. Disks and console identity are **not** firmware downloads.

A failed download never replaces a local file. Native games check firmware before opening their save session, so cancelling a download does not leave a `pending/` save. If a required file cannot be retrieved, check `ES-DE/logs/es_log.txt` for `Retrobox:`. A 401/403 means check the account permissions and pairing. Pair directly with the RomM API origin; firmware downloads do not follow sign-in redirects. A cache hit skips firmware requests, not the usual game and save checks.

**Xbox is experimental and opt-in.** In `system/xbox/` supply a pristine stock-layout `xbox_hdd.raw` with FATX E: and empty user/game data, not a used personal disk or QCOW image. Provision matching local `eeprom.bin` if required for console-bound saves. xemu uses a per-game working copy. Allow space and time for additional disposable disk clones during sync. The local E: delta remains bound to the exact template and capped at 32 MiB. Only the identified title's `UDATA` and `TDATA` files travel in a new snapshot; no HDD, delta, BIOS, MCPX or EEPROM. Old Xbox bundles can contain other E: metadata. Saves requiring console-specific conversion are not supported.

### Interrupted sessions

The private folder is `native/<system>/<RomM-ID>/` under the profile. `current.sav` is the sealed local copy, `previous.sav` the prior rotation, `local/` the emulator setup and `pending/` the active save tree. Only arcade uploads that bundle directly. The bundle carries the system, ID, relative names, lengths and SHA-256 checksum. The limits are 256 MiB and 4,096 files. Invalid, oversized or interrupted saves block play. A clean exit cannot replace a populated save with an empty tree, zero-length replacement or shortened fixed-size card. An Xbox disk reset to its pristine template is kept for inspection.

If the game or stream dies, stop both the emulator and ES-DE, **back up that whole game folder**, and inspect `pending/`. If it contains the progress you want, run `retrobox --recover-save <system> <RomM-ID>` locally (inside the TV runner, `retrobox --wolf --recover-save <system> <RomM-ID>`). This rebuilds the local bundle only. Reopen ES-DE to negotiate with RomM. If you deliberately prefer the last clean copy, move `pending/` outside that folder **after backing it up**. A leftover `local/xbox.raw` needs manual inspection; the automatic recovery command will not import or delete it. Never copy an entire paired profile to another device.

## Wolf is another client, not the desktop's save directory

Only on the existing Wolf broker host, with this repository's `wolfmodule` enabled, add `programs.retrobox.wolf.enable = true;` and set `programs.retrobox.wolf.libraryUser` to the local account that downloads ROMs. Choose this arrangement **before first launch**; existing profiles keep their original ROM directory. The desktop populates `/var/lib/retrobox/roms`; the TV runner reads that same directory read-only. The laptop downloads its own copies. The TV needs outbound connectivity and DNS for RomM, so the new runner uses a Docker bridge, unlike the existing offline RetroDECK runner. Only the new runner gets the Retrobox launcher and its Nix closure. No existing TV app or personal desktop session is used as a fallback.

Desktop and laptop profiles: `$XDG_DATA_HOME/retrobox` (normally `~/.local/share/retrobox`). Wolf: `~/retrobox` within the separate persistent `WolfRetrobox` runner home. Each owns its pairing, gamelists and its own `native/<system>/<RomM-ID>/` and legacy `saves/`. Start on desktop, then pair the TV against the same account. Refresh the TV library after installing games on desktop. A profile lock rejects a second session against the same local profile.

Enabling or removing the TV hook changes `wolf.service`; switch generations only when nobody is streaming. To withdraw the app, disable the option in a later generation while the broker can stop normally. The removal hook matches only its own marker. It does not delete the profiles or ROMs.

### Install from a phone or laptop

`programs.retrobox.remoteInstall.enable` defaults to `false`. Only `desktopOS` opts in.
It requires the shared library above. Importing and enabling Retrobox on a laptop
neither starts a worker nor makes it an install target. The Wolf app still has a
read-only ROM mount and its own saves; there is no inbound service port.

1. Pair the **installed desktop** Retrobox once and quit desktop ES-DE. If already
   paired, keep that device. The `retrobox-installer.service` system unit runs as
   `wolf.libraryUser` and reads the pairing under `~/.local/share/retrobox` at runtime.
   It needs `devices.read`, `devices.write` and `roms.read`, not a new token in Nix.
2. With the desktop powered on, open the game in RomM as the same user, choose
   **Install on Device**, then the existing desktop device (normally `Retrobox / <hostname>`,
   not `/ Wolf`). Refresh the picker after the next poll, normally within 30 seconds.
   The worker defers installs while desktop ES-DE is open to avoid competing writers.
   You can keep playing in Wolf. No collection is mirrored automatically.
3. Once RomM reports completion, in Wolf use **Start → Utilities → Rescan ROM Directory**.
   This scans local files before syncing RomM. A full remote refresh alone is not a disk rescan.

The [RomM install queue](https://docs.romm.app/latest/developers/device-sync-protocol#installs-on-devices)
only supplies requests. Retrobox checks the selected systems and regular collection,
accepts one flat supported file or a [NAOMI ZIP + CHD pair](#flycast-dreamcast-and-arcade)
(up to 32 GiB total), and never replaces a local game.
Use a lower- or uppercase extension (`.iso` or `.ISO`, not `.Iso`). Ambiguous filenames
are rejected to keep saves attached to the right game. Cartridge ZIPs stay intact;
use one playable ROM, at most 64 entries and at most 64 MiB compressed or expanded.
For SNES use `.sfc` or `.smc` inside the ZIP; for Genesis use `.md`, `.gen` or `.bin`;
for Master System use `.sms` and for Game Gear use `.gg`. Keep PSP games as `.iso` or `.cso`.
Each file streams into an unnamed temporary file on the library filesystem
(Linux `O_TMPFILE` support required). Only after both GD-ROM files verify does the
worker link them in a private directory and publish it with `RENAME_NOREPLACE`.
A cancelled request is checked before publication; cancelling after publication is not
an uninstall. An interrupted transfer can start over on the next claim. Failed jobs can
be queued again. Use `journalctl -u retrobox-installer -b -n 30` to check pairing and
outcomes; never post `es_settings.xml`. A normal service stop tries to withdraw the
capability; a disconnected server may retain an offline entry.

## Verification boundary

- `nix eval --impure --json --file tests/retrobox_install.nix` checks that only desktopOS
  opts in, including when the laptop imports and enables Retrobox. The remote installer tests
  use a local HTTP queue and temporary files, not an authenticated RomM account.
- PCSX2 2.8.2 `-testconfig` loaded the generated two-pad, single-pad and desktop keyboard configurations; no PS2 gameplay was attempted. In an isolated Xvfb/Openbox session, Dolphin 2609b ran a minimal original DOL with two same-name virtual SDL3 pads, polled each pad independently and exited with status 0 on player one's Back + R3, not player two's or Back alone. This does not verify physical devices, Wii games, or Moonlight on Apple TV.

- Built the default launcher plus two-system (PSX/N64) and seven-system desktop launchers and the seven-system TV launcher against pinned nixpkgs in a disposable store. ES-DE 3.5.0 (r52) opened original PSX and N64 test programs in both standalone and `--wolf` modes under Xvfb. Each loaded a browser-written save, changed the expected byte, wrote to its own profile and returned to ES-DE. TV test used a read-only library, not a live stream.
- Original test programs incremented a counter in patterned save data. Nix RetroArch 1.22.2 → Chromium EmulatorJS 4.2.3 → Nix RetroArch produced 3 → 4 → 5 on all seven systems; all other bytes were identical. This exercised the [browser load/restart sequence](https://github.com/rommapp/romm/blob/316370a6903b519da36b6969edd6c7ab1bce568a/frontend/src/app/_rom/_ejs/emulatorJSRuntime.ts#L256-L279), **not** a signed-in server. Core filters are based on [RomM's negotiation API](https://github.com/rommapp/romm/blob/316370a6903b519da36b6969edd6c7ab1bce568a/backend/endpoints/sync/__init__.py#L265-L299).
- Tested single-cartridge ZIPs (SFC, SMC, MD, GEN, BIN, SMS, GG) and PSP ISO/CSO with original test programs under Xvfb. The pinned RetroArch cores wrote saves in a desktop profile and continued them in a separate Wolf profile after a local copy of the `.srm` or `current.sav`. This checks save compatibility, not a live RomM transfer or Moonlight session.
- Built the expanded desktop and TV packages with all 16 systems, the defaults, and a 12-system configuration without unfree packages. An original Genesis SRAM probe ran through the packaged ES-DE and RetroArch on the desktop and again under `--wolf` with read-only ROMs. A direct transfer of `current.sav` between isolated profiles preserved all 8,192 SRAM bytes except for the one deliberate counter increment. This bypassed the network; it is **not** evidence of Genesis browser support. The provider was tested with the pinned ES-DE filesystem and hashing code. RomM's comparison routines were checked offline, not against a live database.
- Snapshot checks use real Sigil conversions and a local HTTP fixture, not a live RomM database. A generated PS2 card in a legacy bundle reached the fixture as a per-game `.ps2`; a second Sigil folder-card save was restored into a separate Wolf-shaped profile. The PCSX2 process and firmware were stubbed. Original test games using the pinned RetroArch cores passed desktop → fixture → Wolf on Mega Drive, Master System, Game Gear, SNES and PSP (ISO and CSO) under Xvfb. No personal saves, live Moonlight or Android device were used.
- `tests/retrobox_contract.py` is a **separate integration harness**, not part of unit discovery. It uses an in-memory HTTP test double on isolated loopback, not a RomM database. It drives the packaged ES-DE and RetroArch with Xvfb/XTest; `ok` checks multipart upload, launch and exit, then another device’s download and upload. `raw-ok` checks the same path for NES with an old marked `.srm`. Negative modes: `unpaired`, `no-device`, `invalid-id`, `collision`, `raw-reused`, `malformed`, `bad-ack`, `wrong-ack`, `raw-zip`, `corrupt`, `stale`, `conflict`. Run only in a fresh disposable network/mount namespace with `RETROBOX_TEST_SANDBOX=1`, empty `/build`, private `/tmp`, working software GL, and no host display or credentials. Use `python3 tests/retrobox_contract.py --make-cart /path/to/probe.md` to create the original test cartridge; bind it read-only at the documented location in the script. Use the all-systems builds for both clients (the default launcher also works for the raw desktop case); `DESKTOP_BUNDLE` is the `bundle` in the launcher’s generated JSON. Never point this harness at your real library.
- The native provider and bundle tests cover two local clients, wrong-game rejection, truncated and unsafe downloads, interruption, unchanged files, backups and isolated emulator directories. The Xbox tests use synthetic disks. PCSX2 configuration generation and the DolphinTool header CLI were checked with the packaged binaries. No commercial discs, console firmware, real Xbox HDD or live server were used. The four sixth-generation game paths, Wii and PSP still need real-game handoff tests.
- From the extracted ZIP: `python3 -B -Werror -m unittest discover -s tests -v` (Python 3.13+). No BIOS or server required for the included adapter tests.
- The C++ guard test uses the pinned ES-DE source's `external/rapidjson/include` headers. From the repo root: `d=$(mktemp -d) && c++ -std=c++17 -Imodules/repo/retrobox -isystem "$ES_DE_SRC/external/rapidjson/include" tests/retrobox_guards.cpp -o "$d/check" && (cd "$d" && ./check)`.
- From the parent repository: `uv run --no-project --with tomlkit python -B -Werror -m unittest discover -s tests -v`. Tests use a copy of the Wolf seed, never a live config. Install the pinned `argosy-sigil` Python binding in the test environment to run the conversion and launcher integration cases (otherwise skipped); see `modules/repo/retrobox/sigil.nix`.
- **Before trusting real saves:** verify the server supports the snapshot/channel APIs, paired device scopes and large uploads. Save in one game on desktop, exit normally, wait for confirmation, then load and advance it in Wolf and check desktop again. Repeat with the handheld once available. Verify what the game actually loads, not just the file name or popup.