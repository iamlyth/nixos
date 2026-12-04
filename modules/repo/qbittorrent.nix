{ pkgs, lib, config, ... }:
with lib; let
  cfg = config.qbittorrentmodule;
  defaultPort = 8080;
  media = config.media;
in {
  options.qbittorrentmodule = {
    enable = mkOption {
      type = types.bool;
      default = false;
      example = true;
      description = ''
        Whether or not to enable the qBittorrent-nox service.
      '';
    };

    openFirewall = mkOption {
      type = types.bool;
      default = true;
      example = true;
      description = ''
        Whether to expose the firewall
      '';
    };

    stateDir = mkOption {
      type = types.path;
      default = "${media.stateDir}/qbittorrent";
      defaultText = literalExpression ''"''${media.stateDir}/qbittorrent"'';
      example = "/nixarr/.state/qbittorrent";
      description = ''
        The location of the state directory for the qBittorrent service.
      '';
    };

    vpn.enable = mkOption {
      type = types.bool;
      default = false;
      example = true;
      description = ''
        Route qBittorrent traffic through the VPN.
      '';
    };
  };

  config = mkIf cfg.enable (mkMerge [
    {
      services.qbittorrent = {
        enable = true;
        user = "qbittorrent";
        group = media.mediavalues.globals.libraryOwner.group;
        openFirewall = cfg.openFirewall;
        webuiPort = defaultPort;
        profileDir = cfg.stateDir;
        extraArgs = [ "--confirm-legal-notice" ];
      };

      # The NixOS qbittorrent module sets PrivateUsers=true, which maps the
      # service into a private user namespace where the media group GID
      # doesn't match the host/NFS GID — breaking writes to the NFS media
      # mount. Disable it so downloaded files can be written.
      systemd.services.qbittorrent.serviceConfig = {
        PrivateUsers = mkForce false;
      };
    }

    (mkIf cfg.vpn.enable {
      # Enable and specify VPN namespace to confine service in.
      systemd.services.qbittorrent = {
        vpnConfinement = {
          enable = true;
          vpnNamespace = "wg";
        };
        wants = [ "vpnNamespaces-wg.service" ];
        after = [ "vpnNamespaces-wg.service" ];
      };
    })
  ]);
}
