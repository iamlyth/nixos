 { config, pkgs, lib, ...}:
let
  codexRelease = (lib.importJSON ./repo/pins.json).codex-cli.release;
  matlabRoot = "/opt/MATLAB/R2025a";
  # Simulink can open windows even in nodesktop mode. Give each MCP process
  # its own X display and session bus so it cannot activate windows in GNOME.
  matlabMcpLauncher = pkgs.writeShellScript "matlab-mcp-virtual-display" ''
    unset WAYLAND_DISPLAY WAYLAND_SOCKET XDG_RUNTIME_DIR XDG_ACTIVATION_TOKEN DESKTOP_STARTUP_ID
    export XDG_SESSION_TYPE=x11
    # Reserve stdout for MCP messages, including when D-Bus starts helpers.
    exec ${lib.getExe pkgs.xvfb-run} --auto-display \
      ${pkgs.dbus}/bin/dbus-run-session -- \
      ${pkgs.runtimeShell} -c 'exec "$@" >&3 3>&-' matlab-mcp "$@" 3>&1 1>&2
  '';
  matlabConfigPython = pkgs.python3.withPackages (ps: [ ps.tomlkit ]);
  matlabConfigScript = pkgs.writeText "register-matlab-mcp.py" ''
    import json
    import os
    from pathlib import Path
    import sys
    from tempfile import NamedTemporaryFile

    import tomlkit

    def update_file(path, original, updated):
        if original == updated:
            return
        path = path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
            tmp = Path(temp.name)
            try:
                temp.write(updated)
                temp.close()
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)

    home = Path.home()
    claude = home / ".claude.json"
    claude_original = claude.read_text() if claude.exists() else "{}"
    source = json.loads(claude_original)
    server = source.get("mcpServers", {}).get("matlab", {})
    if not server.get("command") or server.get("type", "stdio") != "stdio":
        print("MATLAB MCP: register the local stdio server in Claude before activating.", file=sys.stderr)
        sys.exit(0)

    # Recover the original command when migrating an already managed entry.
    command = server["command"]
    server_args = server.get("args", [])
    if Path(command).parent == Path("/nix/store") and Path(command).name.endswith("-matlab-mcp-virtual-display"):
        command, *server_args = server_args

    options = {
        "--matlab-root": sys.argv[1],
        "--matlab-display-mode": "nodesktop",
        "--matlab-session-mode": "new",
    }
    args = []
    launcher_args = iter(server_args)
    for arg in launcher_args:
        if arg in options:
            next(launcher_args, None)
        elif arg.split("=", 1)[0] not in options:
            args.append(arg)
    args.extend(f"{flag}={value}" for flag, value in options.items())
    entry = {"command": sys.argv[2], "args": [command, *args], "env": server.get("env", {})}
    claude_server = {**server, **entry}
    if claude_server != server:
        source["mcpServers"]["matlab"] = claude_server
        update_file(claude, claude_original, json.dumps(source, indent=2) + "\n")

    # Preserve Codex's per-tool approval preferences and other TOML settings.
    codex_path = Path(os.environ.get("CODEX_HOME", home / ".codex")) / "config.toml"
    codex_original = codex_path.read_text() if codex_path.exists() else ""
    codex_config = tomlkit.parse(codex_original)
    codex_server = codex_config.setdefault("mcp_servers", {}).setdefault("matlab", {})
    codex_server.update(entry)
    update_file(codex_path, codex_original, tomlkit.dumps(codex_config))

    pi_path = home / ".pi/agent2/mcp.json"
    pi_original = pi_path.read_text() if pi_path.exists() else "{}"
    pi_config = json.loads(pi_original)
    pi_config.setdefault("mcpServers", {}).setdefault("matlab", {}).update(entry)
    update_file(pi_path, pi_original, json.dumps(pi_config, indent=2) + "\n")
  '';
  # Keep the Nixpkgs CLI available until the updater records the first release.
  codex = if codexRelease == null then pkgs.codex else pkgs.stdenvNoCC.mkDerivation {
    pname = "codex";
    inherit (codexRelease) version;
    src = pkgs.fetchurl {
      inherit (codexRelease) url hash;
    };

    nativeBuildInputs = [ pkgs.patchelf ];
    dontBuild = true;
    # The package includes its own helpers and checksummed voice libraries.
    dontPatchELF = true;
    dontStrip = true;
    installPhase = ''
      runHook preInstall
      mkdir -p "$out"
      cp -a vendor/x86_64-unknown-linux-musl/. "$out/"
      voiceHost="$out/codex-resources/voice/bin/codex-voice-host"
      if [ -f "$voiceHost" ]; then
        patchelf --set-interpreter "${pkgs.stdenv.cc.bintools.dynamicLinker}" "$voiceHost"
      fi
      runHook postInstall
    '';
    doInstallCheck = true;
    nativeInstallCheckInputs = [ pkgs.versionCheckHook ];
    meta = {
      inherit (pkgs.codex.meta) description homepage license mainProgram;
      platforms = [ "x86_64-linux" ];
      sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
    };
  };
in
{
  imports = [
    ./repo/zsh.nix
    ./repo/nvim.nix
    ./repo/gnome.nix
    ./repo/gruvbox.nix
    ./repo/pi.nix
    ./repo/python.nix
    ./repo/ghostty.nix
    ./repo/tmux.nix
    ./repo/claude.nix
    ./repo/chatgpt.nix
  ];
  nvimmodule = {
    enable = true;
  };
  zshmodule = {
    enable = true;
    lite = false;
  };
  gruvboxmodule = {
    enable = false;
  };
  pythonmodule = {
    enable = true;
  };
  ghosttymodule = {
    enable = true;
  };
  tmuxmodule = {
    enable = true;
  };
  claudemodule = {
    enable = true;
  };
  chatgptmodule = {
    enable = true;
  };
  home.packages = [ codex ];
  # Reuse the server and toolkit paths from the local Claude registration.
  home.activation.matlabMcp = lib.hm.dag.entryAfter [ "claudeSettings" "writeBoundary" ] ''
    (
      if [ -n "''${DRY_RUN_CMD:-}" ]; then
        exit 0
      fi

      ${lib.getExe matlabConfigPython} ${matlabConfigScript} ${lib.escapeShellArg matlabRoot} ${matlabMcpLauncher}
    )
  '';
  pimodule = {
    enable = true;
    pi.enable = false;
    firecrawl.enable = false; # no Firecrawl secret on this host
    pi2 = {
      enable = true;
      provider = "openai-codex";
      model = "gpt-6-sol";
      sshRunner.enable = false;
      inherit matlabRoot;
    };
  };

  home.stateVersion = "26.05";
}
