{ config, lib, pkgs, ... }:
let
  cfg = config.programs.retrobox;
  systems = builtins.fromJSON (builtins.readFile ./retrobox/systems.json);
  selected = map (s: systems.${s}) cfg.systems;
  cores = lib.unique (lib.catAttrs "core" selected ++ lib.concatLists (lib.catAttrs "arcade" selected));
  # These are separate libretro projects. Reuse nixpkgs' unvendoring of zlib/minizip.
  cps = {
    fbalpha2012_cps1 = {
      rev = "5542c1848ef81e92db311193b01dc349bc29d7cc";
      hash = "sha256-kBT7Plpb1Dt7XzdP6aTDfIhlV9UweTXK1Zjj/6vl7gg=";
    };
    fbalpha2012_cps2 = {
      rev = "e3f3ae46f120228b74d41e2b2862f1fbf1d7eb5b";
      hash = "sha256-UUFnvbzCT9tqnD9AjB4eqczu9jMy8S6Nc18hYGx0BsE=";
    };
  };
  corePackage = core:
    if builtins.hasAttr core cps then
      pkgs.libretro.fbalpha2012.overrideAttrs (_: {
        pname = "libretro-${core}";
        version = "0-unstable-2026-07-28";
        src = pkgs.fetchFromGitHub ({ owner = "libretro"; repo = core; } // cps.${core});
        sourceRoot = "source";
        env.NIX_LDFLAGS = "-lz";

        installPhase = ''
          runHook preInstall
          install -Dt "$out/lib/retroarch/cores" ${core}_libretro.so
          runHook postInstall
        '';
      })
    else pkgs.libretro.${if core == "mupen64plus_next" then "mupen64plus" else lib.replaceStrings [ "_" ] [ "-" ] core};
  native = lib.unique (lib.catAttrs "native" selected);
  savePython = pkgs.python3.withPackages (_: [ (pkgs.callPackage ./retrobox/sigil.nix { }) ]);
  nativeLauncher = pkgs.writeShellScript "retrobox-native" ''
    exec ${savePython}/bin/python3 -I -B ${./retrobox}/native.py "$@"
  '';
  # Run the PSX firmware preflight for -L launches without altering the game arguments.
  retroarch = pkgs.writeShellScript "retrobox-retroarch" ''
    if [[ "$1" == -L && "$2" == */pcsx_rearmed_libretro.so ]]; then
      ${pkgs.python3}/bin/python3 -I -B ${./retrobox}/firmware.py psx || exit "$?"
    fi
    exec ${pkgs.retroarch}/bin/retroarch "$@"
  '';
  library = "/var/lib/retrobox/roms";
  hasArcade = lib.any (s: s ? arcade) selected;
  controls = "/var/lib/retrobox/controls";
  frontend = pkgs.callPackage ./retrobox/es-de.nix { };
  bundle = pkgs.runCommand "retrobox-emulators" { } ''
    mkdir -p "$out/bin" "$out/cores"
    ln -s ${frontend}/bin/es-de "$out/bin/es-de"
    ln -s ${retroarch} "$out/bin/retroarch"
    ln -s ${pkgs.retroarch-joypad-autoconfig}/share/libretro/autoconfig "$out/autoconfig"
    ln -s ${pkgs.libretro-core-info}/share/retroarch/cores "$out/info"
    ${lib.concatMapStringsSep "\n" (core:
      let drv = corePackage core;
      in ''
        test -f ${drv}${drv.libretroCore}/${core}_libretro.so
        ln -s ${drv}${drv.libretroCore}/${core}_libretro.so "$out/cores/"
      '') cores}
    ln -s ${nativeLauncher} "$out/bin/retrobox-native"
    ${lib.optionalString (lib.any (name: lib.elem name native) [ "pcsx2-qt" "dolphin-emu" ]) ''
      mkdir -p "$out/lib"
      ln -s ${pkgs.sdl3.lib}/lib/libSDL3.so.0 "$out/lib/libSDL3.so.0"
      test -f "$out/lib/libSDL3.so.0"
    ''}
    ${lib.optionalString (lib.elem "pcsx2-qt" native) ''
      ln -s ${pkgs.pcsx2}/bin/pcsx2-qt "$out/bin/pcsx2-qt"
    ''}
    ${lib.optionalString (lib.elem "dolphin-emu" native) ''
      ln -s ${pkgs.dolphin-emu}/bin/dolphin-emu "$out/bin/dolphin-emu"
      test -x ${pkgs.dolphin-emu}/bin/dolphin-tool
    ''}
    ${lib.optionalString (lib.elem "xemu" native) ''
      ln -s ${pkgs.xemu}/bin/xemu "$out/bin/xemu"
    ''}
    ${lib.optionalString (lib.elem "ppsspp" cores) ''
      cp -r ${pkgs.libretro.ppsspp.src}/assets "$out/ppsspp-assets"
      test -f "$out/ppsspp-assets/compat.ini"
    ''}
    for exe in "$out"/bin/*; do test -x "$exe"; done
  '';
  settings = pkgs.writeText "retrobox.json" (builtins.toJSON {
    inherit bundle;
    inherit (cfg) systems server collectionId;
    host = config.networking.hostName;
    library = if cfg.wolf.enable then library else null;
    controls = if cfg.wolf.enable && hasArcade then controls else null;
  });
  app = pkgs.writeShellScriptBin "retrobox" ''
    export PATH=${lib.makeBinPath [ bundle pkgs.coreutils pkgs.bash ]}:$PATH
    exec ${pkgs.python3}/bin/python3 -I -B ${./retrobox}/runtime.py ${settings} "$@"
  '';
  installer = "${pkgs.python3}/bin/python3 -I -B -u ${./retrobox}/remote.py";
  installSettings = pkgs.writeText "retrobox-install.json" (builtins.toJSON {
    inherit library;
    inherit (cfg) systems collectionId;
  });
  desktop = pkgs.makeDesktopItem {
    name = "retrobox";
    desktopName = "Retrobox";
    exec = "${app}/bin/retrobox";
    icon = "applications-games";
    categories = [ "Game" "Emulator" ];
  };

  # Only the new TV app gets a network namespace with outbound connectivity.
  image = "ghcr.io/games-on-whales/xfce@sha256:27f7e64cbf7fda846d207a7e196bd1a223c5bc7e9e8a5e053638528c1577be16";
  launcher = pkgs.replaceVars ./retrobox/wolf.sh {
    package = app;
    ca = pkgs.cacert;
    mesa = pkgs.mesa;
  };
  closure = pkgs.closureInfo { rootPaths = [ app pkgs.cacert pkgs.mesa ]; };
  python = pkgs.python3.withPackages (ps: [ ps.tomlkit ]);
  register = "${python}/bin/python3 -I -B ${./retrobox/wolf.py} /var/lib/wolf/cfg/config.toml";
in {
  options.programs.retrobox = {
    enable = lib.mkEnableOption "Retrobox, a standalone RomM ES-DE client";
    server = lib.mkOption {
      type = lib.types.str;
      default = "";
      description = "Initial RomM URL without credentials. Leave empty to pair in ES-DE.";
    };
    collectionId = lib.mkOption {
      type = lib.types.nullOr lib.types.ints.positive;
      default = null;
      description = "Optional regular RomM collection ID to list. Downloads remain on demand.";
    };
    systems = lib.mkOption {
      type = lib.types.listOf (lib.types.enum (builtins.attrNames systems));
      default = [
        "gb" "gbc" "gba" "nes" "snes" "psx" "n64" "ps2" "psp" "gc" "wii"
        "mastersystem" "megadrive" "gamegear" "dreamcast"
      ]
        ++ builtins.attrNames (lib.filterAttrs (_: s: s ? arcade) systems);
      description = "Selected Retrobox systems. Xbox is opt-in. Arcade, SNES and Genesis Plus GX need unfree permission.";
    };
    package = lib.mkOption {
      type = lib.types.package;
      readOnly = true;
      default = app;
      description = "Configured Retrobox launcher for standalone testing.";
    };
    remoteInstall.enable = lib.mkEnableOption "RomM remote installs into the shared desktop/Wolf library";
    wolf.enable = lib.mkEnableOption "a separate TV client on the existing Wolf broker";
    wolf.libraryUser = lib.mkOption {
      type = lib.types.str;
      default = "";
      description = "Desktop account managing the ROMs shared read-only with the TV runner.";
    };
  };

  config = lib.mkIf cfg.enable (lib.mkMerge [
    {
      assertions = [
        { assertion = cfg.systems != [ ] && cfg.systems == lib.unique cfg.systems;
          message = "Retrobox needs at least one system and no duplicates."; }
        { assertion = cfg.server == "" || builtins.match "https?://[^@?#[:space:]]+" cfg.server != null;
          message = "Use a RomM http(s) URL without credentials or query parameters."; }
      ];
      environment.systemPackages = [ app desktop ];
    }
    (lib.mkIf cfg.remoteInstall.enable {
      assertions = [
        { assertion = cfg.wolf.enable;
          message = "Remote installs require the shared Retrobox library (programs.retrobox.wolf.enable)."; }
      ];
      systemd.services.retrobox-installer = {
        description = "Retrobox RomM remote installer";
        wantedBy = [ "multi-user.target" ];
        after = [ "network.target" "systemd-tmpfiles-setup.service" ];
        serviceConfig = {
          User = cfg.wolf.libraryUser;
          ExecStart = "${installer} ${installSettings}";
          ExecStopPost = "-${installer} --withdraw";
          TimeoutStopSec = "10s";
          Restart = "on-failure";
          RestartSec = "30s";
          NoNewPrivileges = true;
          ProtectSystem = "strict";
          ProtectHome = "read-only";
          ReadWritePaths = [ library ];
          UMask = "0022";
          PrivateDevices = true;
          PrivateTmp = true;
          RestrictAddressFamilies = [ "AF_UNIX" "AF_INET" "AF_INET6" ];
          CapabilityBoundingSet = "";
        };
      };
    })
    (lib.mkIf cfg.wolf.enable {
      assertions = [
        { assertion = config.wolfmodule.enable or false;
          message = "Retrobox TV needs the existing wolfmodule broker."; }
        { assertion = config.users.users.${cfg.wolf.libraryUser}.isNormalUser or false;
          message = "Set programs.retrobox.wolf.libraryUser to the local desktop account."; }
      ];
      systemd.tmpfiles.rules = [
        "d /var/lib/retrobox 0755 root root -"
        "d ${library} 0755 ${cfg.wolf.libraryUser} users -"
      ] ++ lib.optional hasArcade "d ${controls} 0700 ${cfg.wolf.libraryUser} users -";
      systemd.services.wolf = {
        preStart = lib.mkAfter ''
          # Optional Retrobox TV hook
          if running=$(docker ps -q --filter 'name=^/wolf$') && test -z "$running"; then
            if ! ${register} remove; then
              echo 'Retrobox TV: existing configuration left alone; skipping registration' >&2
            elif timeout 10s docker image inspect ${image} >/dev/null 2>&1 || timeout -k 10s 5m docker pull ${image}; then
              ${register} ${image} ${launcher} ${closure}/store-paths ${library} ${lib.optionalString hasArcade controls} || echo 'Retrobox TV: registration failed' >&2
            else
              echo 'Retrobox TV: image unavailable; skipping this app' >&2
            fi
          fi
        '';
        postStop = lib.mkAfter ''
          if test -f /var/lib/wolf/cfg/config.toml && running=$(docker ps -q --filter 'name=^/wolf$') && test -z "$running"; then
            ${register} remove || echo 'Retrobox TV: check for a stale app before rollback' >&2
          fi
        '';
      };
    })
  ]);
}