# templates/vmtemplate.nix
# Minimal NixOS Proxmox VM template — the VM equivalent of lxctemplate.nix.
# Used by service VMs that need a real kernel (Docker, etc.) rather than
# the shared-kernel LXC layout.
{ modulesPath, config, lib, pkgs, ... }:
{
  imports = [
    ../modules/ssh.nix
    (modulesPath + "/profiles/qemu-guest.nix")
  ];

  nixpkgs.hostPlatform = lib.mkDefault "x86_64-linux";

  # Proxmox VMs boot via BIOS + GRUB on the first virtio disk.
  boot.loader.grub.device = lib.mkDefault "/dev/vda";

  programs.zsh.enable = true;
  users.defaultUserShell = pkgs.zsh;

  nix.settings.experimental-features = [ "nix-command" "flakes" ];
  nix.settings.trusted-users = [ "lalobied" ];

  networking.nameservers = lib.mkDefault [ "10.23.10.10" ];

  environment.systemPackages = with pkgs; [
    git
    vim
  ];

  sshmodule = {
    enable = true;
    port = [ 55 ];
  };

  time.timeZone = "US/Michigan";

  users.users.lalobied = {
    isNormalUser = true;
    home = "/Users/lalobied";
    extraGroups = [ "wheel" ];
  };

  # mkDefault so hosts can pin their actual install version.
  system.stateVersion = lib.mkDefault "25.11";

  # Back up existing dotfiles instead of failing when home-manager
  # would clobber them (e.g. .zshrc on fresh containers).
  home-manager.backupFileExtension = "backup";
}
