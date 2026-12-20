# hosts/logOS.nix
# Prometheus + Grafana monitoring LXC (CT 118).
#
# Secrets come from secrets/logOS.yaml (sops + age, committed encrypted — see
# .sops.yaml). The age private key lives on the host at /var/lib/sops-nix/key.txt
# and never enters the repo. Edit the encrypted file with `sops secrets/logOS.yaml`.
{ config, lib, pkgs, ... }:
{
  imports = [
    ../templates/lxctemplate.nix
    ../modules/repo/monitoring.nix
    ../modules/ghostty-terminfo.nix
  ];

  # Hardware (Proxmox LXC disk, CT 118).
  boot.initrd.availableKernelModules = [ "nvme" "xhci_pci" ];
  boot.kernelModules = [ "kvm-amd" ];

  fileSystems."/" = {
    device = "/dev/mapper/pve-vm--118--disk--0";
    fsType = "ext4";
  };

  networking = {
    hostName = "log";
    interfaces.eth0.ipv4.addresses = [{
      address = "10.23.10.35";
      prefixLength = 24;
    }];
    defaultGateway = {
      address = "10.23.10.1";
      interface = "eth0";
    };
  };

  proxmoxLXC.manageHostName = true;

  sops = {
    defaultSopsFile = ../secrets/logOS.yaml;
    age.keyFile = "/var/lib/sops-nix/key.txt";
  };

  monitoringmodule = {
    enable = true;
    pveNode = "10.23.10.2"; # pve1
    pveTokenName = "prometheus-token";
    telegrafTargets = [ "10.23.10.2:9273" "10.23.10.3:9273" ]; # pve1, pve2 temperatures
    alertEmail = {
      enable = true;
      recipient = "admin@wavecave.dev";
    };
  };

  system.stateVersion = "26.05";
}
