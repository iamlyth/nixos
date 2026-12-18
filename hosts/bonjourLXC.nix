# hosts/bonjourLXC.nix
# Avahi mDNS reflector between VLAN 30 (Home Management) and VLAN 40 (Trusted).
# The gateway's mDNS proxy only spans the VLANs it routes, and the USW routes
# 40, so phones on 40 never see the printer/HomePods on 30. This guest holds
# one interface in each VLAN and reflects Bonjour between them.
#
# Proxmox supplies the root disk (CT 132) and both addresses (DHCP):
#   --net0 name=eth0,bridge=vmbr0,ip=dhcp,tag=30
#   --net1 name=eth1,bridge=vmbr0,ip=dhcp,tag=40
{ pkgs, ... }:
{
  imports = [
    ../templates/lxctemplate.nix
    ../modules/ghostty-terminfo.nix
  ];

  # Installed on 26.11.
  system.stateVersion = "26.11";

  proxmoxLXC.manageHostName = true;
  networking.hostName = "bonjour";

  # Avahi option names changed in this nixpkgs: settings mirrors
  # avahi-daemon.conf(5) (the old enableReflector / publish.enable are gone).
  # Publishing is off by default, so this only reflects.
  services.avahi = {
    enable = true;
    openFirewall = true;
    settings = {
      # Reflect only between the two VLAN interfaces, never a trunk or eth2+.
      server."allow-interfaces" = [
        "eth0"
        "eth1"
      ];
      reflector."enable-reflector" = true;
    };
  };

  # avahi-browse for verifying what each VLAN sees.
  environment.systemPackages = [ pkgs.avahi ];
}
