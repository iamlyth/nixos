 { config, lib, pkgs, stablenix, modulesPath, ... }:
{
  imports =
    [
      ../modules/desktop.nix
      ../modules/ssh.nix
      (modulesPath + "/installer/scan/not-detected.nix")
    ];

  # HARDWARE CONFIG STARTS HERE

  boot.initrd.availableKernelModules = [ "xhci_pci" "nvme" "usbhid"];
  boot.initrd.kernelModules = [ ];
  boot.kernelModules = [ "kvm-amd" ];
  boot.extraModulePackages = [ ];
  boot.plymouth = {
    enable = true;
    theme = "rings";
    themePackages = with pkgs; [
      (adi1090x-plymouth-themes.override {
        selected_themes = [ "rings" ];
      })
    ];
  };

  boot.consoleLogLevel = 3;
  boot.kernelParams = [
    "quiet"
    "udev.log_level=3"
    "systemd.show_status=auto"
  ];

  fileSystems."/" =
    { device = "/dev/mapper/luks-a9794c59-2143-4ad5-b038-c2dba17706de";
      fsType = "ext4";
    };

  boot.initrd.luks.devices."luks-a9794c59-2143-4ad5-b038-c2dba17706de".device = "/dev/disk/by-uuid/a9794c59-2143-4ad5-b038-c2dba17706de";

  fileSystems."/boot" =
    { device = "/dev/disk/by-uuid/35C6-75D2";
      fsType = "vfat";
      options = [ "fmask=0077" "dmask=0077" ];
    };

  swapDevices =
    [ { device = "/dev/mapper/luks-29ba7f18-c61e-4139-b43f-a1943e4c3fa6"; }
    ];

  nixpkgs.hostPlatform = lib.mkDefault "x86_64-linux";
  hardware.cpu.amd.updateMicrocode = lib.mkDefault config.hardware.enableRedistributableFirmware;
  # HARDWARE CONFIG ENDS HERE

  nixpkgs.config.allowUnfree = true; #  allow proprietary packages
  nixpkgs.overlays = [
    # Overlay added 2026-12-14. Nixpkgs #361163 / GNOME Control Center #3281:
    # Settings hides Desktop Sharing when the system Remote Login unit is linked.
    (final: prev: {
      gnome-control-center = prev.gnome-control-center.overrideAttrs (old: {
        postPatch = (old.postPatch or "") + ''
          substituteInPlace panels/system/cc-system-panel.c \
            --replace-fail 'CcServiceState service_state;' \
              'CcServiceState service_state;
               GSettingsSchemaSource *schema_source = g_settings_schema_source_get_default ();
               g_autoptr(GSettingsSchema) sharing_schema = schema_source
                   ? g_settings_schema_source_lookup (schema_source, "org.gnome.desktop.remote-desktop.rdp", TRUE)
                   : NULL;' \
            --replace-fail '/* Hide the remote-desktop page if the g-r-d service is either "masked", "static", or "not-found". */' \
              '/* Show the page when Desktop Sharing or Remote Login is available. */' \
            --replace-fail 'service_state == CC_SERVICE_STATE_ENABLED || service_state == CC_SERVICE_STATE_DISABLED);' \
              'sharing_schema != NULL ||
                             service_state == CC_SERVICE_STATE_ENABLED || service_state == CC_SERVICE_STATE_DISABLED);'
        '';
      });
    })
  ];

  # # # SHELL
  programs.zsh.enable = true;
  users.defaultUserShell = pkgs.zsh;

  # # #OS TOOLS
  nix.settings.experimental-features = ["nix-command" "flakes"];
  nix.settings.trusted-users = [ "root" "lalobied" ];
  environment.systemPackages = with pkgs; 
  [
    git
    curl
    zip
    unzip
    wget
    nmap
    sbctl             #  for making secure boot keys
    nfs-utils       #  for mounting NFS drives
    cifs-utils
    eza              #  ls replacement
    fzf              #  needed for zsh auto suggestion
    ripgrep
    fastfetch

    # desktop applications
    firefox 
    gparted
    gnome-tweaks    #  for fixing my fonts
    evolution
  ];

  programs.geary.enable = false;
  # GNOME Online Accounts provides the Microsoft 365 OAuth token.
  # Evolution EWS supplies the mail, calendar, and contacts backend.
  services.gnome.evolution-data-server.plugins = [ pkgs.evolution-ews ];

  # DESKTOP OPTIONS
  desktop = {
    enable = true;
    vpn.enable = false;
    nvidia.enable = false;
    intel.enable = false;
    rdp.enable = false;
  };

  programs.dconf.profiles.user.databases = [
    {
      settings."org/gnome/desktop/remote-desktop/rdp".screen-share-mode = "extend";
      locks = [ "/org/gnome/desktop/remote-desktop/rdp/screen-share-mode" ];
    }
  ];

  sshmodule = {
    enable = true;
    port = [55];
  };

  # for DNS
  services.avahi = {
    enable = true;
    nssmdns4 = true;
    openFirewall = true;
  };

  services.printing = {
    enable = true;
    drivers = with pkgs; [
      cups-filters
      cups-browsed
    ];
  };

  # Flatpak
  services.flatpak.enable = true;

  # fwupd Firmware updater
  services.fwupd.enable = true;

  # Bootloader
  #boot.loader.systemd-boot.enable = lib.mkForce false;
  #boot.initrd.systemd.enable = true;
  #boot.lanzaboote = {
  #  enable = true;
  #  pkiBundle = "/var/lib/sbctl";
  #};
  boot.loader.systemd-boot.enable = true;
  boot.loader.efi.canTouchEfiVariables = true;

  networking = {
    networkmanager.enable = true;
    firewall = rec {
      enable = true;
      allowedTCPPorts = [ 3389 ]; # GNOME Desktop Sharing for the logged-in session.
      allowedTCPPortRanges = [ ];
      allowedUDPPortRanges = allowedTCPPortRanges;
      trustedInterfaces = [ ];
    };
    hostName = "xenonOS";
  };

  # enable sound
  services.pulseaudio.enable = false;
  security.rtkit.enable = true;
  services.pipewire = {
    enable = true;
    alsa.enable = true;
    alsa.support32Bit = true;
    pulse.enable = true;
  };

  # fix for nix-ld
  programs.nix-ld.enable = true;

  # Set your time zone.
  time.timeZone = "US/Michigan";

  # Define a user account. Don't forget to set a password with ‘passwd’.
  users.users.lalobied = {
    isNormalUser = true;
    home = "/home/lalobied";
  extraGroups = [ "networkmanager" "wheel" ]; #  Enable ‘sudo’ for the user.
  };

  system.stateVersion = "26.05";
}
