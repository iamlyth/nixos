# Run from the flake root: nix eval --impure --json --file tests/retrobox_install.nix
let
  flake = builtins.getFlake ("git+file://" + toString ../.);
  desktop = flake.nixosConfigurations.desktopOS;
  laptop = flake.nixosConfigurations.laptopOS;
  laptopWithRetrobox = laptop.extendModules {
    modules = (if laptop.config.programs ? retrobox then [ ] else [ flake.nixosModules.retrobox ])
      ++ [ { programs.retrobox.enable = true; } ];
  };
  desktopOptOut = desktop.extendModules {
    modules = [ ({ lib, ... }: { programs.retrobox.remoteInstall.enable = lib.mkForce false; }) ];
  };
  runsInstaller = host: host.config.systemd.services ? retrobox-installer;
in
assert desktop.config.programs.retrobox.remoteInstall.enable;
assert builtins.all (s: builtins.elem s desktop.config.programs.retrobox.systems)
  [ "dreamcast" "naomi" "naomi2" "naomigd" "atomiswave"
    "snes" "megadrive" "mastersystem" "gamegear" "psp" ];
assert !(builtins.elem "xbox" desktop.config.programs.retrobox.systems);
assert flake.packages.x86_64-linux.retrobox.drvPath != "";
assert runsInstaller desktop;
assert !runsInstaller desktopOptOut;
assert !runsInstaller laptop;
assert !laptopWithRetrobox.config.programs.retrobox.remoteInstall.enable;
assert !runsInstaller laptopWithRetrobox;
{
  desktopOS = runsInstaller desktop;
  laptopOS = runsInstaller laptop;
  laptopWithModule = runsInstaller laptopWithRetrobox;
  explicitOptOut = runsInstaller desktopOptOut;
}
