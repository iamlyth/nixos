# templates/lxctemplate.nix
{ modulesPath, config, lib, options, pkgs, ... }:
{
  imports = [
    ../modules/ssh.nix
    (modulesPath + "/virtualisation/proxmox-lxc.nix")
  ];

  boot.isContainer = true;

  nixpkgs.hostPlatform = lib.mkDefault "x86_64-linux";

  systemd.suppressedSystemUnits = [
    "dev-mqueue.mount"
    "sys-kernel-debug.mount"
    "sys-fs-fuse-connections.mount"
  ];

  programs.zsh.enable = true;
  users.defaultUserShell = pkgs.zsh;

  nix.settings.experimental-features = [ "nix-command" "flakes" ];
  nix.settings.trusted-users = [ "lalobied" ];

  networking.nameservers = lib.mkDefault [ "10.23.10.10" ];

  environment.systemPackages = with pkgs; [
    git
    vim
    cifs-utils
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

  # No shared stateVersion: each host file pins the version it was installed with.
  assertions = [
    {
      assertion = options.system.stateVersion.highestPrio != (lib.mkOptionDefault { }).priority;
      message = "lxctemplate: set system.stateVersion in this host's own file";
    }
  ];

  # Back up existing dotfiles instead of failing when home-manager
  # would clobber them (e.g. .zshrc on fresh containers).
  home-manager.backupFileExtension = "backup";
}
