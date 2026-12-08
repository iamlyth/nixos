# hosts/authOS.nix
# Authentik IdP/SSO VM — internal servers VLAN only.
# NPM (DMZ) reaches this host via a scoped inter-VLAN firewall rule
# for forward-auth; Authentik itself is never directly internet-facing.
#
# Secrets are loaded from ../secrets/authentiksecrets.nix (gitignored —
# not in the public repo). Copy secrets/authentiksecrets.example.nix to
# secrets/authentiksecrets.nix and fill in real values before building.
{ config, lib, pkgs, modulesPath, ... }:

let
  secrets = import ../secrets/authentiksecrets.nix;
in
{
  imports = [
    ../templates/vmtemplate.nix
    ../modules/repo/authentik.nix
    ../modules/ghostty-terminfo.nix
  ];

  # GRUB on /dev/sda (virtio-scsi disk, not virtio-blk).
  boot.loader.grub.device = lib.mkForce "/dev/sda";

  # IMPORT OF hardware-configuration.nix
  boot.initrd.availableKernelModules = [ "ata_piix" "uhci_hcd" "virtio_pci" "virtio_scsi" "sd_mod" "sr_mod" ];
  boot.initrd.kernelModules = [ ];
  boot.kernelModules = [ ];
  boot.extraModulePackages = [ ];

  fileSystems."/" =
    { device = "/dev/disk/by-uuid/7c815440-5c9a-489e-96f5-6b9aba5dca47";
      fsType = "ext4";
    };

  swapDevices =
    [ { device = "/dev/disk/by-uuid/4af05885-8197-4e9e-85fb-fe6b78f8eb85"; }
    ];

  nixpkgs.hostPlatform = lib.mkDefault "x86_64-linux";
  # END OF IMPORT OF hardware-configuration.nix

  networking = {
    hostName = "auth";
    interfaces.ens18.ipv4.addresses = [{
      address = "10.23.10.13";
      prefixLength = 24;
    }];
    defaultGateway = {
      address = "10.23.10.1";
      interface = "ens18";
    };
  };

  # Docker access for the admin user.
  users.users.lalobied.extraGroups = [ "docker" ];

  authentikmodule = {
    enable = true;
    secretKey = secrets.secretKey;
    postgresPassword = secrets.postgresPassword;

    emailHost = secrets.emailHost;
    emailPort = 465;
    emailUsername = secrets.emailUsername;
    emailPassword = secrets.emailPassword;
    emailFrom = secrets.emailFrom;
    emailUseSSL = true;
    emailUseTLS = false;
  };

  # Built from nixos-26.05 — pin the actual install version.
  system.stateVersion = "26.05";
}
