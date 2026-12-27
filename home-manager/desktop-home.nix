{
  config,
  osConfig,
  pkgs,
  lib,
  ...
}:
let
  wolf = osConfig.wolfmodule;
  shared = wolf.enable && wolf.shareRetrodeckProfile;
  retrodeck = pkgs.writeShellApplication {
    name = "retrodeck-local";
    runtimeInputs = [ pkgs.util-linux pkgs.flatpak pkgs.libnotify ];
    text = builtins.readFile ../modules/repo/wolf/retrodeck-desktop.sh;
  };
in
{
  imports = [
    ./repo/zsh.nix
    ./repo/nvim.nix
    ./repo/gnome.nix
    ./repo/lutris.nix
    ./repo/gruvbox.nix
    ./repo/pi.nix
    ./repo/python.nix
    ./repo/rust.nix
    ./repo/ghostty.nix
    ./repo/tmux.nix
  ];

  home.packages = [ pkgs.adwaita-fonts ] ++ lib.optional shared retrodeck;

  assertions = lib.optional shared {
    assertion = wolf.desktopRetrodeck == "${config.home.homeDirectory}/retrodeck";
    message = "The desktop and Wolf RetroDECK launchers must use the same ~/retrodeck library.";
  };

  # Shadow the exported Flatpak launchers for this user only. Both use the
  # same advisory lock as the TV; don't change the Flatpak deployment.
  home.file = lib.mkIf shared {
    ".local/share/applications/net.retrodeck.retrodeck.desktop".text = ''
      [Desktop Entry]
      Type=Application
      Name=RetroDECK
      Icon=net.retrodeck.retrodeck
      Exec=${lib.getExe retrodeck} %F
      Categories=Game;Emulator;
    '';
    ".local/share/applications/net.retrodeck.retrodeck.Configurator.desktop".text = ''
      [Desktop Entry]
      Type=Application
      Name=RetroDECK Configurator
      Icon=net.retrodeck.retrodeck.configurator
      Exec=${lib.getExe retrodeck} --configurator
      Categories=Game;Emulator;
    '';
  };

  nvimmodule = {
    enable = true;
  };
  zshmodule = {
    enable = true;
    lite = false;
  };
  lutrismodule = {
    enable = true;
  };
  gruvboxmodule = {
    enable = true;
  };
  pimodule = {
    enable = true;
    pi = {
      enable = true;
      # Start qwen4-programming or qwen4-assist before launching pi.
      provider = "llama-server";
      model = "Qwen4-35B-A3B";
    };
    firecrawl.enable = true; # /etc/nixos/.secrets/firecrawl-api-key
    pi2 = {
      enable = true;
      provider = "openai-codex";
      model = "gpt-5.6-sol";
      sshRunner.enable = true;
    };
  };
  pythonmodule = {
    enable = true;
    extras = false;
  };
  rustmodule = {
    enable = true;
  };
  ghosttymodule = {
    enable = true;
    font = "Adwaita Mono";
    fontSize = 11;
  };
  tmuxmodule = {
    enable = true;
  };
  # Allow apps inside desktop tmux panes to copy via OSC 52.
  programs.tmux.extraConfig = "set -s set-clipboard on";

  # Apply this through Flatpak itself rather than managing its mutable override
  # file as a read-only Home Manager symlink. RetroDECK otherwise drops the X11
  # socket permission after activation and must be repaired manually.
  home.activation.retrodeckFlatpakOverride = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    run ${lib.getExe pkgs.flatpak} override --user --socket=x11 net.retrodeck.retrodeck
  '';

  home.stateVersion = "25.11";
}
