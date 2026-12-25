{ config, lib, pkgs, ... }:
let
  cfg = config.wolfmodule;
  docker = config.virtualisation.docker.package;
  # GHCR manifest digests: Wolf v2026.12 (1794ab4), Den stable (3bf48ad).
  wolf = "ghcr.io/games-on-whales/wolf@sha256:1e90e85a0527ea399e239efc9a1331d7fd702045c8540ec8cf0c816fdf090aa8";
  den = "ghcr.io/games-on-whales/wolf-den@sha256:c457b33e729a664009c30546d430693795ac8833aa81c13436feff4d64284a34";
  pulse = "ghcr.io/games-on-whales/pulseaudio@sha256:fc1ec7585150915290378533b7cad754e22311c4ef63f5b7b1b3f798b3285017";
  seed = ./wolf/seed.toml;
  profiles = (builtins.fromTOML (builtins.readFile seed)).profiles;
  apps = lib.concatMap (p: map (a: a.runner.image) p.apps) profiles;
  retrodeck = ./wolf/retrodeck.toml;
  retroImage = (builtins.fromTOML (builtins.readFile retrodeck)).runner.image;
  retroPython = pkgs.python3.withPackages (ps: [ ps.tomlkit ]);
  # Use this host's pinned Engine policy without keeping Moby sources at runtime.
  dockerSeccomp = pkgs.runCommandLocal "wolf-docker-default-seccomp.json" {} ''
    cp ${docker.moby-src}/vendor/github.com/moby/profiles/seccomp/default.json "$out"
  '';
  retroPins = "/run/wolf-retrodeck";
  retroCmd = [ "${retroPython}/bin/python3" ../../scripts/wolf-retrodeck.py ];
  retroApp = action: lib.escapeShellArgs (retroCmd ++ [ action "/var/lib/wolf/cfg/config.toml" ]
    ++ lib.optionals (action == "add") [ retrodeck cfg.desktopRetrodeck dockerSeccomp ]
    ++ lib.optionals (action == "add" && (cfg.shareRetrodeckProfile || cfg.shareRetrodeckSaves)) [
      (if cfg.shareRetrodeckProfile then "--share-profile" else "--share-saves") retroPins
    ]);
  unpin = lib.escapeShellArgs (retroCmd ++ [ "unpin" retroPins ]);
  tcp = "47984,47989,48010";
  udp = "47999,48100,48200";
  socket = "/run/wolf-api/wolf.sock";
  # Match the Fedora Steam image in seed.toml. The launcher copies this template
  # before appending the session resolution and startup command. An extra Sway
  # rule would not cancel the stock one that fullscreens untitled helpers.
  steamSway = pkgs.runCommand "wolf-steam-sway.conf" {
    src = pkgs.fetchurl {
      url = "https://raw.githubusercontent.com/games-on-whales/gow/edf2fd0634a7d65ec595c82fafdff4e7e4051997/images/base-app/build-fedora/configs/sway/config";
      hash = "sha256-BVFVPkNXbyIzMDHeq8CvKj1vYkppCS4VhVqYSfyhLVI=";
    };
  } ''
    substitute "$src" "$out" --replace-fail \
      'for_window [class="steam_app_.*"] fullscreen enabled' \
      'for_window [class="steam_app_.*" title="."] fullscreen enabled'
  '';
  swayArgs = lib.escapeShellArgs [ seed "/var/lib/wolf/cfg/config.toml" "/var/lib/wolf/steam-sway.conf" ];
  # Arguments of the script that lends the desktop Steam library read-only.
  shareArgs = lib.escapeShellArgs [ cfg.desktopSteam "/var/lib/wolf" seed "/var/lib/wolf/cfg/config.toml" socket ];
  # Listed clients are admitted ahead of nixos-fw; iptables stops at the
  # first matching rule, so the admits come before the drop. Every other
  # ordinary-network source is dropped and a rate-limited sample is logged
  # with its source address. The Tailscale network is not restricted: this
  # host already trusts it, and Tailscale's own chain accepts it first
  # regardless. The firewall flushes and re-runs this on every reload; stop
  # removes it.
  chain = "WOLF_STREAM";
  stream = proto: ports:
    lib.concatMapStringsSep "\n" (client:
      "iptables -w -A ${chain} -i ${lib.escapeShellArg cfg.interface} -s ${lib.escapeShellArg client} -p ${proto} -m multiport --dports ${ports} -j ACCEPT"
    ) cfg.clients + "\n" + ''
      ip46tables -w -A ${chain} ! -i lo -m limit --limit 6/min --limit-burst 8 -j LOG --log-level warning --log-prefix "wolf-stream-drop "
      ip46tables -w -A ${chain} ! -i lo -p ${proto} -m multiport --dports ${ports} -j DROP
    '';
  service = name: image: {
    wantedBy = [ "multi-user.target" ];
    wants = [ "network-online.target" ];
    requires = [ "docker.service" ];
    after = [ "docker.service" "network-online.target" "firewall.service" ];
    partOf = [ "docker.service" ];
    path = [ docker pkgs.iproute2 pkgs.curl ];
    preStart = lib.mkBefore ''
      docker image inspect ${image} >/dev/null 2>&1 || docker pull ${image}
    '';
    serviceConfig = {
      StateDirectory = name;
      StateDirectoryMode = "0700";
      RuntimeDirectory = name;
      RuntimeDirectoryMode = "0700";
      Restart = "always";
      RestartSec = 15;
      TimeoutStartSec = "30min";
      TimeoutStopSec = 50;
      # Never stop an unrelated container that happens to have the same name.
      ExecStop = pkgs.writeShellScript "stop-${name}" ''
        if test -s /run/${name}/cid; then
          ${docker}/bin/docker stop --time 30 "$(< /run/${name}/cid)"
        fi
      '';
    };
  };
in {
  options.wolfmodule = {
    enable = lib.mkEnableOption "isolated Wolf gaming sessions and local Wolf Den";
    clients = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      description = "Moonlight clients allowed on the LAN interface, as IPv4 addresses or ranges";
    };
    interface = lib.mkOption { type = lib.types.str; description = "LAN ingress interface"; };
    desktopSteam = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "/home/alice/.local/share/Steam/steamapps";
      description = "Desktop Steam library (its steamapps folder) lent to the streamed Steam read-only";
    };
    shareRetrodeckProfile = lib.mkEnableOption
      "desktop RetroDECK library, saves and derived preferences with independent TV input";
    shareRetrodeckSaves = lib.mkEnableOption
      "writable RetroDECK saves and xemu disk for sequential desktop and TV use";
    desktopRetrodeck = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "RetroDECK data root for the TV app, using the system Flatpak";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      { assertion = !cfg.shareRetrodeckProfile || (cfg.desktopRetrodeck != null && !cfg.shareRetrodeckSaves);
        message = "Choose one RetroDECK sharing mode; profile sharing already includes saves."; }
      { assertion = config.networking.firewall.enable && !config.networking.nftables.enable;
        message = "Wolf's source filters require the NixOS iptables firewall."; }
      { assertion = !config.services.sunshine.enable;
        message = "Resolve the Sunshine/Wolf port collision before enabling Wolf."; }
    ];
    virtualisation.docker.enable = true;
    environment.systemPackages = [ pkgs.moonlight-qt pkgs.libva-utils ];
    boot.kernelModules = [ "uinput" "uhid" ];
    services.udev.packages = [ (pkgs.runCommand "wolf-host-rules" {} ''
      mkdir -p $out/lib/udev/rules.d
      cp ${./wolf/71-wolf-desktop.rules} $out/lib/udev/rules.d/71-wolf-desktop.rules
      cp ${./wolf/85-wolf.rules} $out/lib/udev/rules.d/85-wolf.rules
    '') ];
    networking.firewall.extraCommands = ''
      ip46tables -w -N ${chain} 2>/dev/null || true
      ip46tables -w -F ${chain}
      ${stream "tcp" tcp}
      ${stream "udp" udp}
      ip46tables -w -C INPUT -j ${chain} 2>/dev/null || ip46tables -w -I INPUT 1 -j ${chain}
    '';
    networking.firewall.extraStopCommands = ''
      ip46tables -w -D INPUT -j ${chain} 2>/dev/null || true
      ip46tables -w -F ${chain} 2>/dev/null || true
      ip46tables -w -X ${chain} 2>/dev/null || true
    '';
    systemd.tmpfiles.rules = [
      "d /run/wolf-api 0700 root root -"
      "d /run/wolf-stream 0700 root root -"
      # Keep save mountpoints outside Wolf's auto-cleaned RuntimeDirectory.
      "d ${retroPins} 0700 root root -"
    ];

    systemd.services.wolf = lib.mkMerge [ (service "wolf" wolf) {
      description = "Wolf virtual gaming sessions";
      wants = [ "wolf-controllers.path" "wolf-controllers.service" ];
      path = [ pkgs.util-linux ];
      requires = [ "firewall.service" ];
      after = [ "systemd-udevd.service" ];
      preStart = ''
        # systemd-modules-load reads boot.kernelModules at boot only; load the
        # two nodes Wolf needs now so a first activation does not need a reboot.
        for module in uinput uhid; do ${pkgs.kmod}/bin/modprobe -q "$module" || true; done
        test -c /dev/uinput && test -c /dev/uhid || { echo 'Missing uinput or uhid' >&2; exit 1; }
        test -f /etc/udev/rules.d/71-wolf-desktop.rules
        test -f /etc/udev/rules.d/85-wolf.rules
        install -d -m 0700 /var/lib/wolf/cfg
        ${pkgs.bash}/bin/bash ${./wolf/init.sh} ${seed} /var/lib/wolf/cfg
        # Wolf snapshots settings at launch, even before postStart returns.
        # Prepare existing pairings offline, never against a surviving broker.
        running=$(docker ps -q --filter 'name=^/wolf$')
        test -z "$running" || { echo 'Wolf is still running; refusing to edit its config' >&2; exit 1; }
        ${retroPython}/bin/python3 -I -B ${../../scripts/wolf-controllers.py} --prepare /var/lib/wolf/cfg/config.toml
        ${pkgs.python3}/bin/python3 ${../../scripts/wolf-migrate-images.py} ${seed} /var/lib/wolf/cfg/config.toml
        # A stable Docker source survives store GC. Mode 0644 lets the launcher's
        # plain cp produce a writable private config even on the first session.
        install -m 0644 ${steamSway} /var/lib/wolf/steam-sway.conf
        ${pkgs.python3}/bin/python3 ${../../scripts/wolf-share-library.py} --sway ${swayArgs} \
          || echo 'wolf: could not configure the Steam Sway template' >&2
        # Lending is optional: a refusal must not keep Wolf from starting.
        ${lib.optionalString (cfg.desktopSteam != null) ''
          ${pkgs.python3}/bin/python3 ${../../scripts/wolf-share-library.py} ${shareArgs} \
            || echo 'wolf-share-library: nothing lent; see the message above' >&2
        ''}
        for image in ${lib.escapeShellArgs apps}; do
          docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
        done
        ${if cfg.desktopRetrodeck == null then ''
          # The previous boot may have lost power before ExecStopPost.
          ${retroApp "remove"} || echo 'wolf-retrodeck: check for a stale TV app' >&2
        '' else ''
          # Bound the optional download independently of the broker timeout.
          if test -d /var/lib/flatpak/app/net.retrodeck.retrodeck/current/active/files \
              && test -d /var/lib/flatpak/runtime \
              && install -m 0644 ${./wolf/retrodeck.sh} /var/lib/wolf/retrodeck.sh \
              && install -m 0644 ${./wolf/retrodeck-profile.py} /var/lib/wolf/retrodeck-profile.py \
              && (timeout 10s docker image inspect ${retroImage} >/dev/null 2>&1 \
                  || timeout -k 10s 5m docker pull ${retroImage}) \
              && ${unpin} \
              && ${retroApp "add"}; then
            echo 'wolf-retrodeck: ready for launch from TV'
          else
            ${retroApp "remove"} || true
            ${unpin} || echo 'wolf-retrodeck: check stale save mounts' >&2
            echo 'wolf-retrodeck: skipped; check the system Flatpak, image and library' >&2
          fi
        ''}
      '';
      # Withdraw the bind before a previous generation takes over. ExecStopPost
      # also runs after a failed start; never edit a still-running broker's file.
      postStop = ''
        if test -f /var/lib/wolf/cfg/config.toml && ! test -L /var/lib/wolf/cfg/config.toml \
            && running=$(docker ps -q --filter 'name=^/wolf$') && test -z "$running"; then
          ${lib.optionalString (cfg.desktopRetrodeck != null) ''
            ${retroApp "remove"} || echo 'wolf-retrodeck: check the managed app before rollback' >&2
            ${unpin} || echo 'wolf-retrodeck: check stale save mounts' >&2
          ''}
          ${pkgs.python3}/bin/python3 ${../../scripts/wolf-share-library.py} --remove-sway ${swayArgs}
        fi
      '';
      # Only the broker sees udev and the Docker socket. Wolf injects each
      # session's own display, audio sink and input devices into its runner.
      script = ''
        node=$(${pkgs.python3}/bin/python3 ${../../scripts/wolf-check.py} --service ${tcp} ${udp})
        echo "Wolf render and VA encoder: $node"
        exec docker run --rm --name wolf --cidfile=/run/wolf/cid --network host \
          -e WOLF_RENDER_NODE="$node" -e WOLF_ENCODER_NODE="$node" \
          -e LIBVA_DRIVER_NAME=radeonsi -e WOLF_STOP_CONTAINER_ON_EXIT=TRUE \
          -e WOLF_PULSE_IMAGE=${pulse} -e WOLF_SOCKET_PATH=${socket} \
          -v /var/lib/wolf:/etc/wolf -v /run/wolf-api:/run/wolf-api \
          -v /run/wolf-stream:/run/user/wolf -v /var/run/docker.sock:/var/run/docker.sock \
          -v /dev:/dev:rw -v /run/udev:/run/udev:ro \
          --device /dev/dri --device /dev/uinput --device /dev/uhid \
          --device-cgroup-rule 'c 13:* rmw' ${wolf}
      '';
      postStart = ''
        curl -fsS --max-time 3 --retry 40 --retry-all-errors --retry-delay 2 \
          --unix-socket ${socket} http://localhost/api/v1/profiles -o /dev/null
      '';
    } ];

    # Pairing and settings edits close config.toml after updating the broker.
    # Watch for changes, but let Wolf itself write the file through its API.
    systemd.paths.wolf-controllers = {
      description = "Watch for paired Wolf clients and controller settings changes";
      partOf = [ "wolf.service" ];
      pathConfig.PathChanged = "/var/lib/wolf/cfg/config.toml";
    };
    systemd.services.wolf-controllers = {
      description = "Present all Moonlight controllers as Xbox pads";
      partOf = [ "wolf.service" ];
      requisite = [ "wolf.service" ];
      after = [ "wolf.service" ];
      before = [ "wolf-den.service" ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${pkgs.python3}/bin/python3 -I -B ${../../scripts/wolf-controllers.py} ${socket}";
        Restart = "on-failure";
        RestartSec = 2;
        TimeoutStartSec = 30;
        RestrictAddressFamilies = [ "AF_UNIX" ];
        NoNewPrivileges = true;
      };
    };

    # Only the entries directly inside the library folder are watched, which
    # is where Steam keeps the install records.
    systemd.paths.wolf-share-refresh = lib.mkIf (cfg.desktopSteam != null) {
      description = "Refresh the streamed Steam's install records when the desktop library changes";
      wantedBy = [ "multi-user.target" ];
      pathConfig = {
        Unit = "wolf-share-refresh.service";
        PathChanged = [ cfg.desktopSteam ];
      };
    };
    systemd.services.wolf-share-refresh = lib.mkIf (cfg.desktopSteam != null) {
      description = "Refresh the streamed Steam's install records from the desktop library";
      partOf = [ "wolf.service" ];
      serviceConfig.Type = "oneshot";
      script = "${pkgs.python3}/bin/python3 ${../../scripts/wolf-share-library.py} --watch ${shareArgs}";
    };

    systemd.services.wolf-den = lib.mkMerge [ (service "wolf-den" den) {
      description = "Wolf Den (administration from the desktop and Tailscale)";
      wants = [ "wolf.service" ];
      after = [ "wolf.service" ];
      partOf = [ "wolf.service" ];
      preStart = ''
        install -d -m 0700 -o 1000 /var/lib/wolf-den/{data,aspnet}
        test -S ${socket}
      '';
      # Den binds 127.0.0.1:48080 and its bundled Moonlight Web 127.0.0.1:8088.
      serviceConfig.ExecStartPre = [
        "${pkgs.python3}/bin/python3 ${../../scripts/wolf-check.py} --den"
      ];
      # Listen on every interface. The firewall, not the bind address, keeps
      # Den from the ordinary network and from Wolf's game containers; it is
      # reachable from the desktop itself and from this host's trusted Tailscale
      # network and has no login of its own. Den's bundled Moonlight Web uses
      # 127.0.0.1:8088.
      script = ''
        exec docker run --rm --name wolf-den --cidfile=/run/wolf-den/cid --network host \
          -e ASPNETCORE_URLS=http://0.0.0.0:48080 \
          -e WOLF_SOCKET_PATH=${socket} -v /run/wolf-api:/run/wolf-api:ro \
          -e XDG_DATA_HOME=/app -v /var/lib/wolf-den/data:/app/wolf-den \
          -v /var/lib/wolf-den/aspnet:/home/ubuntu/.aspnet ${den}
      '';
      postStart = ''
        curl -fsS --max-time 5 --retry 25 --retry-all-errors --retry-delay 2 \
          http://127.0.0.1:48080/clients/pairing -o /dev/null
      '';
    } ];
  };
}
