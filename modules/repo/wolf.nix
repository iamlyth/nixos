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
  tcp = "47984,47989,48010";
  udp = "47999,48100,48200";
  socket = "/run/wolf-api/wolf.sock";
  # Two chains. The early one sits in the mangle table, which is evaluated
  # before every filter chain: Tailscale's ts-input accepts all tailnet traffic
  # and re-inserts itself first in filter INPUT whenever it restarts, so the
  # order of filter chains cannot be relied on. The filter chain then admits
  # the TV ahead of nixos-fw and drops the rest as a second line. The firewall
  # flushes and re-runs both on every reload; stop removes them.
  chain = "WOLF_STREAM";
  early = "WOLF_EARLY";
  stream = proto: ports: ''
    ip46tables -w -A ${chain} ! -i lo -p ${proto} -m multiport --dports ${ports} -j DROP
    iptables -w -A ${chain} -i ${lib.escapeShellArg cfg.interface} -s ${lib.escapeShellArg cfg.client} -p ${proto} -m multiport --dports ${ports} -j ACCEPT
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
    client = lib.mkOption { type = lib.types.str; description = "Allowed Moonlight client IPv4 address"; };
    interface = lib.mkOption { type = lib.types.str; description = "LAN ingress interface"; };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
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
      ip46tables -w -t mangle -N ${early} 2>/dev/null || true
      ip46tables -w -t mangle -F ${early}
      ip46tables -w -t mangle -A ${early} -i lo -j RETURN
      iptables -w -t mangle -A ${early} -i ${lib.escapeShellArg cfg.interface} -s ${lib.escapeShellArg cfg.client} -j RETURN
      ip46tables -w -t mangle -A ${early} -p tcp -m multiport --dports ${tcp} -j DROP
      ip46tables -w -t mangle -A ${early} -p udp -m multiport --dports ${udp} -j DROP
      ip46tables -w -t mangle -C INPUT -j ${early} 2>/dev/null || ip46tables -w -t mangle -I INPUT 1 -j ${early}

      ip46tables -w -N ${chain} 2>/dev/null || true
      ip46tables -w -F ${chain}
      ${stream "tcp" tcp}
      ${stream "udp" udp}
      ip46tables -w -C INPUT -j ${chain} 2>/dev/null || ip46tables -w -I INPUT 1 -j ${chain}
    '';
    networking.firewall.extraStopCommands = ''
      ip46tables -w -t mangle -D INPUT -j ${early} 2>/dev/null || true
      ip46tables -w -t mangle -F ${early} 2>/dev/null || true
      ip46tables -w -t mangle -X ${early} 2>/dev/null || true
      ip46tables -w -D INPUT -j ${chain} 2>/dev/null || true
      ip46tables -w -F ${chain} 2>/dev/null || true
      ip46tables -w -X ${chain} 2>/dev/null || true
    '';
    systemd.tmpfiles.rules = [
      "d /run/wolf-api 0700 root root -"
      "d /run/wolf-stream 0700 root root -"
    ];

    systemd.services.wolf = lib.mkMerge [ (service "wolf" wolf) {
      description = "Wolf virtual gaming sessions";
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
        ${pkgs.python3}/bin/python3 ${../../scripts/wolf-migrate-images.py} ${seed} /var/lib/wolf/cfg/config.toml
        for image in ${lib.escapeShellArgs apps}; do
          docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
        done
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

    systemd.services.wolf-den = lib.mkMerge [ (service "wolf-den" den) {
      description = "Wolf Den (local administration only)";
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
      # Bind Kestrel to host loopback, not a Docker-published port accessible
      # from the Steam bridge. Den's bundled Moonlight Web uses 127.0.0.1:8088.
      script = ''
        exec docker run --rm --name wolf-den --cidfile=/run/wolf-den/cid --network host \
          -e ASPNETCORE_URLS=http://127.0.0.1:48080 -e 'WOLF_AllowedHosts=127.0.0.1;localhost' \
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
