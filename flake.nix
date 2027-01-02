{
  description = "NixOS configurations for workstations, servers, and homelab services";

  # Binary cache for the Pi flake — prebuilt linux_rpi4 kernels live here.
  # Massive build-time saver vs. compiling on x86_64 via binfmt.
  nixConfig = {
    extra-substituters = [
      "https://nixos-raspberrypi.cachix.org"
    ];
    extra-trusted-public-keys = [
      "nixos-raspberrypi.cachix.org-1:4iMO9LXa8BqhU+Rpg6LQKiGa2lsNh/j2oiYLNOQ5sPI="
    ];
  };

  # Inputs
  inputs = {
    nixpkgs.url = "github:nixos/nixpkgs/nixos-26.11";
    nixpkgs-unstable.url = "github:nixos/nixpkgs/nixpkgs-unstable";
    nixos-wsl.url = "github:nix-community/NixOS-WSL/main";
    vpn-confinement.url = "github:Maroka-chan/VPN-Confinement";
    nixos-hardware.url = "github:NixOS/nixos-hardware/master";
    lanzaboote.url = "github:nix-community/lanzaboote/v1.1.0";
    nix-cachyos-kernel.url = "github:xddxdd/nix-cachyos-kernel/release";
    # Old ollama rev for temporary rollback while gemma4/pi /v1 issue
    # is sorted upstream. Added 2026-06-08.
    # Checked 2026-07-30: still needed. The real tracker is
    # ollama/ollama#10976 (thinking forced on for /v1 tool requests);
    # fix PR ollama/ollama#16758 remains open and unmerged, and v0.32.5
    # (2026-07-27) shipped without it.
    nixpkgs-ollama.url = "github:nixos/nixpkgs/4100e830e085863741bc69b156ec4ccd53ab5be0";
    # desktopOS only: llama.cpp 1.1.1 predates the sandboxed shaderc download.
    # Remove with the host override once nixpkgs-unstable carries NixOS/nixpkgs#605331.
    nixpkgs-llama.url = "github:nixos/nixpkgs/1e69be93f90631933f1b6cb823bc985c152d2575";
    # Encrypted secrets (sops + age). Wired into logOS only for now.
    sops-nix = {
      url = "github:Mic92/sops-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    pi-nix.url = "github:lukasl-dev/pi.nix";
    jaildotnix.url = "sourcehut:~alexdavid/jail.nix";
    jetpack.url = "github:anduril/jetpack-nixos/master";
    jetpack.inputs.nixpkgs.follows = "nixpkgs";
    # nvmd's flake — actively-maintained Pi support that ships its own
    # working raspberry-pi-4.{base,bluetooth} modules built on top of
    # the vendor (RPi-Trading) kernel + DTBs. Replaces our previous
    # nixos-hardware + raspberry-pi-nix experiments.
    nixos-raspberrypi.url = "github:nvmd/nixos-raspberrypi/main";
    nixos-generators = {
      url = "github:nix-community/nixos-generators";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    nixvim = {
      url = "github:nix-community/nixvim/nixos-26.11";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    nixvim-unstable = {
      url = "github:nix-community/nixvim/main";
      inputs.nixpkgs.follows = "nixpkgs-unstable";
    };
    home-manager = {
      url = "github:nix-community/home-manager/release-26.11";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    home-manager-unstable = {
      url = "github:nix-community/home-manager/master";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      nixos-hardware,
      nixos-generators,
      nixos-raspberrypi,
      ...
    }@inputs:
    let
      system = "x86_64-linux";
      mkSystem = import ./lib/mkSystem.nix { inherit inputs system; };
      # Stable package set, passed via specialArgs to unstable hosts that
      # still need an occasional stable package (e.g. VLC with BD+ support).
      stablenix = import nixpkgs { inherit system; };

      # Helper for Pi configurations. Uses nixos-raspberrypi.lib.nixosSystem
      # (a drop-in replacement for nixpkgs.lib.nixosSystem) which wires up
      # the vendor kernel + firmware + cachix-trusted overlays for us.
      # Wires home-manager in by hand because we're bypassing mkSystem.
      mkPiSystem =
        piModules: hostModule:
        nixos-raspberrypi.lib.nixosSystem {
          # Pin to our nixpkgs (26.11) instead of the 25.11 bundled with
          # nixos-raspberrypi, so home-manager-26.11 stays compatible.
          nixpkgs = nixpkgs;
          specialArgs = {
            inherit inputs;
            system = "aarch64-linux";
          };
          modules = [
            inputs.home-manager.nixosModules.home-manager
            {
              home-manager.useGlobalPkgs = true;
              home-manager.useUserPackages = true;
              home-manager.users.lalobied = {
                imports = [ ./home-manager/server-home.nix ];
                home.stateVersion = "26.05";
              };
              home-manager.extraSpecialArgs = { inherit inputs; };
            }
            ({ ... }: { imports = piModules; })
            hostModule
          ];
        };
    in
    {
      nixosModules.retrobox = import ./modules/repo/retrobox.nix;

      nixosConfigurations = {
        mediaOS = mkSystem {
          hostModule = ./hosts/mediaOS.nix;
          homeProfile = ./home-manager/server-home.nix;
          homeStateVersion = "25.05";
          extraModules = [ inputs.vpn-confinement.nixosModules.default ];
        };

        desktopOS = mkSystem {
          unstable = true;
          hostModule = ./hosts/desktopOS.nix;
          homeProfile = ./home-manager/desktop-home.nix;
          homeExtraModules = [ inputs.nixvim-unstable.homeModules.nixvim ];
          specialArgs = { inherit stablenix; };
          extraModules = [
            nixos-hardware.nixosModules.framework-desktop-amd-ai-max-300-series
            inputs.lanzaboote.nixosModules.lanzaboote
          ];
        };

        laptopOS = mkSystem {
          unstable = true;
          hostModule = ./hosts/laptopOS.nix;
          homeProfile = ./home-manager/laptop-home.nix;
          homeExtraModules = [ inputs.nixvim-unstable.homeModules.nixvim ];
          specialArgs = { inherit stablenix; };
          extraModules = [
            nixos-hardware.nixosModules.framework-12-13th-gen-intel
            inputs.lanzaboote.nixosModules.lanzaboote
          ];
        };

        xenonOS = mkSystem {
          unstable = false;
          hostModule = ./hosts/xenonOS.nix;
          homeProfile = ./home-manager/xenon-home.nix;
          homeExtraModules = [ inputs.nixvim.homeModules.nixvim ];
          specialArgs = { };
          extraModules = [
            inputs.lanzaboote.nixosModules.lanzaboote
          ];
        };

        tatchiOS = mkSystem {
          hostModule = ./hosts/tatchiOS.nix;
          homeProfile = ./home-manager/server-home.nix;
          homeStateVersion = "25.11";
          extraModules = [ inputs.jetpack.nixosModules.default ];
        };

        wsl = mkSystem {
          hostModule = ./hosts/wsl.nix;
          homeProfile = ./home-manager/portable-home.nix;
          homeExtraModules = [ inputs.nixvim.homeModules.nixvim ];
          extraModules = [ inputs.nixos-wsl.nixosModules.wsl ];
        };

        paperLXC = mkSystem {
          hostModule = ./hosts/paperLXC.nix;
          homeProfile = ./home-manager/server-home.nix;
          homeStateVersion = "25.11";
        };

        photoLXC = mkSystem {
          hostModule = ./hosts/photoLXC.nix;
          homeProfile = ./home-manager/server-home.nix;
          homeStateVersion = "25.11";
        };

        radiusLXC = mkSystem {
          hostModule = ./hosts/radiusLXC.nix;
          homeProfile = ./home-manager/server-home.nix;
          homeStateVersion = "25.11";
        };

        logOS = mkSystem {
          hostModule = ./hosts/logOS.nix;
          homeProfile = ./home-manager/server-home.nix;
          homeStateVersion = "25.11";
          extraModules = [ inputs.sops-nix.nixosModules.sops ];
        };

        aiLXC = mkSystem {
          hostModule = ./hosts/aiLXC.nix;
          homeProfile = ./home-manager/server-home.nix;
          homeStateVersion = "26.11";
        };

        streamLXC = mkSystem {
          hostModule = ./hosts/streamLXC.nix;
          homeProfile = ./home-manager/server-home.nix;
          homeStateVersion = "25.11";
        };

        authOS = mkSystem {
          hostModule = ./hosts/authOS.nix;
          homeProfile = ./home-manager/server-home.nix;
          homeStateVersion = "25.11";
        };

        bonjourLXC = mkSystem {
          hostModule = ./hosts/bonjourLXC.nix;
          homeProfile = ./home-manager/server-home.nix;
          homeStateVersion = "26.11";
        };

        # The bare Pi base. Also the source for packages.aarch64-linux.piImage,
        # so it pulls in nixos-raspberrypi's sd-image module.
        pitemplate = mkPiSystem [
          nixos-raspberrypi.nixosModules.raspberry-pi-4.base
          nixos-raspberrypi.nixosModules.sd-image
        ] ./templates/pitemplate.nix;

        # Jukebox host: same Pi base, plus the working raspberry-pi-4
        # bluetooth module (krnbt=on against the vendor kernel) so the
        # onboard BCM4345 actually comes up. librespot + audio extras
        # come from hosts/pijukeboxOS.nix's imports.
        pijukeboxOS = mkPiSystem [
          nixos-raspberrypi.nixosModules.raspberry-pi-4.base
          nixos-raspberrypi.nixosModules.raspberry-pi-4.bluetooth
        ] ./hosts/pijukeboxOS.nix;
      };

      packages.${system} =
        let
          nvim = inputs.nixvim.legacyPackages.${system}.makeNixvim (import ./config/nvim.nix);
        in
        {
          # Proxmox LXC template Build with
          # nix build .#packages.x86_64-linux.lxctemplate
          lxctemplate = nixos-generators.nixosGenerate {
            inherit system;
            modules = [
              inputs.home-manager.nixosModules.home-manager
              {
                home-manager.useGlobalPkgs = true;
                home-manager.useUserPackages = true;
              }
              # Bootstrap image only; each host sets its own version in its host file.
              { system.stateVersion = "26.11"; }
              ./templates/lxctemplate.nix
            ];
            format = "proxmox-lxc";
          };

          # Standalone trial, using the module defaults without activating a host.
          retrobox = (inputs.nixpkgs-unstable.lib.nixosSystem {
            inherit system;
            modules = [
              self.nixosModules.retrobox
              {
                programs.retrobox.enable = true;
                nixpkgs.config.allowUnfreePredicate = pkg: inputs.nixpkgs-unstable.lib.elem
                  (inputs.nixpkgs-unstable.lib.getName pkg) [
                    "libretro-snes9x" "libretro-genesis-plus-gx"
                    "libretro-mame2003-plus" "libretro-mame2003" "libretro-fbneo"
                    "libretro-fbalpha2012_cps1" "libretro-fbalpha2012_cps2"
                  ];
              }
            ];
          }).config.programs.retrobox.package;

          # Standalone nvim, built from the same config home-manager uses.
          # `nix run .#nvim` or `nix build .#nvim`.
          inherit nvim;
        };

      # Bootable SD card image for a Raspberry Pi 4. nixos-raspberrypi's
      # sd-image module produces this from the pitemplate config.
      # `nix build .#piImage`
      packages.aarch64-linux.piImage = self.nixosConfigurations.pitemplate.config.system.build.sdImage;
    };
}
