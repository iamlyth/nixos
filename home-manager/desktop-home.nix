{
  config,
  pkgs,
  lib,
  ...
}:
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

  home.packages = [ pkgs.adwaita-fonts ];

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

  # Apply this through Flatpak itself rather than managing its mutable override
  # file as a read-only Home Manager symlink. RetroDECK otherwise drops the X11
  # socket permission after activation and must be repaired manually.
  home.activation.retrodeckFlatpakOverride = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    run ${lib.getExe pkgs.flatpak} override --user --socket=x11 net.retrodeck.retrodeck
  '';

  home.stateVersion = "25.11";
}
