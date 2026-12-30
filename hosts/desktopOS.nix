 { config, lib, pkgs, inputs, system, stablenix, modulesPath, ... }:
let
  gamingUser = config.users.users.lalobied;
in
{
  nixpkgs.overlays = [
    # CachyOS kernel packages for boot.kernelPackages. Structural rather
    # than temporary: stays as long as this host runs the CachyOS kernel.
    # Overlay added 2026-04-11.
    inputs.nix-cachyos-kernel.overlays.default
    # ollama-rocm pinned to older nixpkgs — Ollama forces thinking for /v1
    # tool requests and leaks Gemma 4's reasoning (tracker #10976, PR #16758
    # unmerged). Kept for occasional model exploration via `ollama run`.
    # Overlay added 2026-06-08. Checked 2026-07-30: still needed.
    (_: _: {
      ollama-rocm = (import inputs.nixpkgs-ollama {
        inherit system;
        config.allowUnfree = true;
      }).ollama-rocm;
    })
  ];

  imports = [
    ../modules/desktop.nix
    ../modules/gnome-portals.nix
    ../modules/ssh.nix
    ../modules/ai.nix
    ../modules/repo/wolf.nix
    ../modules/repo/retrobox.nix
    (modulesPath + "/installer/scan/not-detected.nix")
  ];

  # HARDWARE CONFIG STARTS HERE

  boot.initrd.availableKernelModules = [ "nvme" "xhci_pci" "thunderbolt" "usbhid" ];
  boot.initrd.kernelModules = [ ];
  boot.kernelPackages = pkgs.cachyosKernels.linuxPackages-cachyos-latest;
  boot.kernelModules = [ "kvm-amd" "sg" ];
  boot.extraModulePackages = [ ];
  boot.binfmt.emulatedSystems = [ "aarch64-linux" ];

  # Strix Halo unified memory tuning (per sypherin/strix-halo-setup).
  # Lets the iGPU address system RAM via GTT instead of a hard BIOS carve.
  # Requires BIOS VGM/UMA set to 1GB minimum (not a large dedicated carve).
  # NOTE: GTT is an address-space ceiling, NOT a memory reservation. The GPU
  # allocates from system RAM on demand; the OS uses the same RAM when the GPU
  # doesn't need it. Set close to (but not exceeding) total physical RAM.
  # 64GB RAM → 60GiB GTT (61440 MiB), leaving 4GB headroom.
  # Side effect: the GTT params cause a low-res framebuffer during early boot
  # (GRUB + kernel loading screen). This is cosmetic only — Gnome loads at
  # native resolution. The Framework Desktop has no traditional DRM connector
  # exposed before the full driver loads, so video= can't override it.
  boot.kernelParams = [
    "iommu=pt"
    "amdgpu.gttsize=61440"     # 60 GiB GTT address window
    "ttm.pages_limit=15728640"  # pinned-pages cap matching GTT (15728640 × 4KiB = 60GiB)
  ];

  fileSystems."/" =
    { device = "/dev/disk/by-uuid/a75c9312-aaf8-43d3-a7e7-f292a54e0e87";
      fsType = "ext4";
    };

  fileSystems."/boot" =
    { device = "/dev/disk/by-uuid/0A74-1EB6";
      fsType = "vfat";
      options = [ "fmask=0077" "dmask=0077" ];
    };

  swapDevices =
    [ { device = "/dev/disk/by-uuid/612a57b5-a292-4358-bef0-3b93bbe491a1"; }
    ];

  # Enables DHCP on each ethernet and wireless interface. In case of scripted networking
  # (the default) this is the recommended approach. When using systemd-networkd it's
  # still possible to use this option, but it's recommended to use it in conjunction
  # with explicit per-interface declarations with `networking.interfaces.<interface>.useDHCP`.
  # networking.useDHCP = lib.mkDefault true;
  # networking.interfaces.enp191s0.useDHCP = lib.mkDefault true;
  # networking.interfaces.wlp192s0.useDHCP = lib.mkDefault true;

  nixpkgs.hostPlatform = lib.mkDefault "x86_64-linux";
  hardware.cpu.amd.updateMicrocode = lib.mkDefault config.hardware.enableRedistributableFirmware;

  # HARDWARE CONFIG ENDS HERE

  nixpkgs.config.allowUnfree = true; #  allow proprietary packages

  # # # SHELL
  programs.zsh.enable = true;
  users.defaultUserShell = pkgs.zsh;

  # # # AI
  # Temporary Vulkan pin (NixOS/nixpkgs#607336); leave the host package set alone.
  llamaservermodule.package = inputs.nixpkgs-llama.legacyPackages.${system}.llama-cpp-vulkan;

  # Ollama auto-starts at boot (models always available).
  # llama-server starts manually — two models, each with programming/assist variants:
  #   sudo systemctl start qwen4-programming       # Qwen4-35B-A3B, 4 parallel slots (port 8001)
  #   sudo systemctl start qwen4-assist             # Qwen4-35B-A3B, 1 slot, full ctx  (port 8001)
  #   sudo systemctl start inkling2-programming     # Inkling-2-Mini, 5 parallel slots (port 8002)
  #   sudo systemctl start inkling2-assist          # Inkling-2-Mini, 1 slot, full ctx  (port 8002)
  #   sudo systemctl start qwen4-min                # Qwen4-35B-A3B, 1 slot, 128k ctx   (port 8001)
  #   sudo systemctl start inkling2-min             # Inkling-2-Mini, 1 slot, 128k ctx   (port 8002)
  # Starting any of the four full-context units (1M ctx) stops the others first.
  # qwen4-min and inkling2-min have no conflicts and can run at the same time.
  # Port 8001 is shared by the three Qwen4 units and 8002 by the three Inkling
  # units: stop the running unit on a port before starting another one on it.
  #
  # Qwen4-35B-A3B: MoE (3B active), MTP speculative decoding embedded in GGUF.
  #   Requires llama.cpp with qwen4_moe support (PR #33626, ≥ Dec 3 2026 build).
  #   If the model fails to load with "unknown model architecture: qwen4_moe",
  #   check the temporary nixpkgs-llama pin above before updating nixpkgs-unstable.
  #
  # Download Qwen4:
  #   hf download unsloth/Qwen4-35B-A3B-GGUF \
  #     --include "UD-Q4_K_M/*" \
  #     --local-dir ~/.models/qwen4-35b-a3b
  #
  # Download Inkling-2-Mini:
  #   hf download ggml-org/Inkling-2-Mini-GGUF \
  #     --include "Inkling-2-Mini-IQ4_NL.gguf" \
  #     --local-dir ~/.models/inkling-2-mini
  #
  # Open WebUI removed from desktop — a dedicated LXC will connect to these
  # endpoints remotely (http://desktop:8001/v1 and http://desktop:8002/v1).
  ai = {
    enable = true;
    acceleration = "rocm";
    ollama.enable = true;
    ollama.autoStart = true;
    models = [ "inkling-2-mini" ];
    idleTimeout = "5min";

    llamaServer = {
      enable = true;

      # Qwen4-35B-A3B — primary model, MTP speculative decoding (embedded).
      # Optimized to match Qwen3.6-35B-A3B speeds on Strix Halo:
      #   gpuLayers=99, flashAttention, q4_0 KV, warmup, mmap, MTP draft-mtp.
      qwen4ModelPath = "/home/lalobied/.models/qwen4-35b-a3b/UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf";
      qwen4Alias = "Qwen4-35B-A3B";
      qwen4Port = 8001;
      qwen4ContextSize = 1048576;  # 262144 per slot × 4 parallel slots (model max)
      qwen4Parallel = 4;

      # Inkling-2-Mini — looped layers, no speculative decoding.
      # Keeps 2048 ubatch (faster prefill on Strix Halo); ctx is the model max.
      inkling2ModelPath = "/home/lalobied/.models/inkling-2-mini/Inkling-2-Mini-IQ4_NL.gguf";
      inkling2Alias = "Inkling-2-Mini";
      inkling2Port = 8002;
      inkling2ContextSize = 1048576;  # ~209715 per slot × 5 parallel slots (model max)
      inkling2UbatchSize = 2048;  # larger micro-batch for faster prefill on Strix Halo
      inkling2Parallel = 5;

      # KV cache type: all six units (1M and 128k) use q4_0.
      kvCacheType = "q4_0";
      minKvCacheType = "q4_0";
      minContextSize = 131072;  # total ctx for qwen4-min / inkling2-min, 1 slot each

      # Other shared settings (apply to all units)
      enableSpeculative = true;  # Qwen4 MTP (Inkling units override to false)
      enableReasoning = true;    # Qwen4 hybrid thinking
    };
  };

  # # #OS TOOLS
  nix.settings.experimental-features = ["nix-command" "flakes"];
  # pi/pi2 may reach the daemon from their jail; keep the interactive user
  # untrusted so agent-controlled Nix evaluation cannot gain root-equivalent
  # daemon privileges.
  nix.settings.trusted-users = [ "root" ];
  environment.systemPackages = with pkgs; 
  [
    git
    curl
    zip
    unzip
    wget
    nmap
    sbctl           #  for making secure boot keys
    nfs-utils       #  for mounting NFS drives
    cifs-utils
    eza              #  ls replacement
    fzf              #  needed for zsh auto suggestion
    tochd            #  compressing PSX/PS2 games to a single file. No duplicate entries.
    rusty-psn        #  updating ps3 games
    traceroute
    fastfetch
    ripgrep

    ## TUI
    gurk-rs
    irssi

    # desktop applications
    librewolf
    vivaldi
    gparted
    darktable        #  photo editing  
    discord
    mumble                                     #  game chat
    (mumble.override { pulseSupport = true; }) #  to add audio to mumble
    zed-editor                                 #  for software development
    filezilla
    mangohud         #  not using this at the moment
    protonup-qt      #  for selecting proton version in steam
    gnome-tweaks     #  for fixing my fonts
    dnsutils         #  DNS diagnosing
    makemkv          #  shredding
    gnome-sound-recorder
    
    # develop applications
    libgcc          #  C/Cpp compilers
    bc
    gcc
    love
    (python3.withPackages (ps: [ ps.huggingface-hub ]))  # hf CLI for downloading GGUF models
  ];

  # DESKTOP OPTIONS
  desktop = {
    enable = true;
    vpn.enable = true;
    nvidia.enable = false;
    intel.enable = false;
    rdp.enable = true;
  };

  # SSH
  sshmodule = {
    enable = true;
    port = [55];
  };

  # Tailscale
  services.tailscale = {
    enable = true;
    useRoutingFeatures = "client";
  };

  # gaming
  programs.retrobox = {
    enable = true;
    remoteInstall.enable = true;
    wolf = {
      enable = true;
      libraryUser = gamingUser.name;
    };
  };
  wolfmodule = {
    enable = true;
    desktopSteam = "${gamingUser.home}/.local/share/Steam/steamapps";
    desktopRetrodeck = "${gamingUser.home}/retrodeck";
    shareRetrodeckProfile = true; # Quit RetroDECK on one side before playing on the other.
    clients = [
      "10.23.40.12" # Laptop Moonlight client
      # Temporary pairing diagnostics: narrow these two entries to the Apple TV
      # (10.23.30.10) afterwards, keeping the laptop above.
      "10.23.30.0/24"
      "10.23.10.18"
    ];
    interface = "enp191s0";
  };
  programs.steam = {
    enable = true;
    gamescopeSession.enable = true;
    remotePlay.openFirewall = true;
  };
  programs.gamemode.enable = true; #  request for os to optimize to gaming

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

  # InputPlumber — advanced input device manager (controllers, gyro, etc.)
  services.inputplumber.enable = true;

  # This line is needed until nixpkgs PR #522249 reaches your channel
  # Without it, InputPlumber can't find its config files and fails with
  # "Config base path not found"
  environment.pathsToLink = [ "/share/inputplumber" ];

  # Your user needs input + uinput permissions to create virtual controllers
  # (groups added to users.users.lalobied.extraGroups below)

  # Bootloader.
  boot.loader.systemd-boot.enable = lib.mkForce false;
  boot.lanzaboote = {
    enable = true;
    pkiBundle = "/var/lib/sbctl";
  };
  # boot.loader.systemd-boot.enable = true;
  # boot.loader.efi.canTouchEfiVariables = true;

  networking = {
    networkmanager.enable = true;
    firewall = rec {
      allowedTCPPortRanges = [ { from = 1714; to = 1764; } ];
      allowedUDPPortRanges = allowedTCPPortRanges;
      trustedInterfaces = ["tailscale0"];
    };
    hostName = "desktop"; #  Define your hostname.
    nameservers = ["10.23.10.10"];
    interfaces.enp191s0.useDHCP = true;
  };


    fileSystems."/run/media/gamestore" = {
    device = "//10.23.10.50/gamestore";
    fsType = "cifs";
    options = [
      "credentials=/etc/nixos/.secrets/smbcred"
      "x-systemd.automount"
      "noauto"
      "x-systemd.mount-timeout=15"
      "uid=1000"
      "gid=100"
      "rw"
      "file_mode=0757"
      "dir_mode=0757"
      "x-systemd.requires=network-online.target"
      "x-systemd.after=network-online.target"
      "_netdev"
      "multichannel"
      "noatime"
    ];
  };

  fileSystems."/home/lalobied/Cloud" = {
    device = "//10.23.10.50/Personal-Drive";
    fsType = "cifs";
    options = [
      "credentials=/etc/nixos/.secrets/smbcred"
      "x-systemd.automount"
      "noauto"
      "x-systemd.idle-timeout=600"
      "x-systemd.mount-timeout=15"
      "uid=1000"
      "gid=100"
      "rw"
      "file_mode=0757"
      "dir_mode=0757"
      "x-systemd.requires=network-online.target"
      "x-systemd.after=network-online.target"
      "_netdev"
      "multichannel"
      "noatime"
    ];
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

  # Set your time zone.
  time.timeZone = "US/Michigan";

  # Define a user account. Don't forget to set a password with ‘passwd’.
  users.users.lalobied = {
    isNormalUser = true;
    home = "/home/lalobied";
  extraGroups = [ "wheel" "input" "uinput" ]; #  Enable 'sudo' + InputPlumber virtual controller access
  };

  # Disable system from sleeping
  systemd.targets.sleep.enable = false;
  systemd.targets.suspend.enable = false;
  systemd.targets.hibernate.enable = false;
  systemd.targets.hybrid-sleep.enable = false;

  system.stateVersion = "25.11";
}
