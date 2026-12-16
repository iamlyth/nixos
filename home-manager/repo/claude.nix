{ pkgs, lib, config, ... }:
with lib; let
  cfg = config.claudemodule;
  # Manually pinned sources, shared with pi.nix via pins.json.
  # Update with scripts/update-deps.sh, not by hand.
  pins = importJSON ./pins.json;
  claudePluginsOfficial = pkgs.fetchFromGitHub {
    inherit (pins."claude-plugins-official") owner repo rev hash;
  };
  claudeSkills = pkgs.fetchFromGitHub {
    inherit (pins."claude-skills") owner repo rev hash;
  };
  # Share the npm release pinned for Pi. The v2 archive ships the built
  # Claude plugin and uses Node's built-in SQLite.
  contextMode = (importJSON ./pi-extensions-deps/package-lock.json).packages."node_modules/context-mode";
  contextModePkg = pkgs.stdenvNoCC.mkDerivation {
    pname = "context-mode";
    inherit (contextMode) version;
    src = pkgs.fetchurl {
      url = contextMode.resolved;
      hash = contextMode.integrity;
    };
    nativeBuildInputs = [ pkgs.jq ];
    installPhase = ''
      runHook preInstall
      mkdir -p "$out/.claude-plugin" "$out/hooks"
      cp LICENSE README.md package.json cli.mjs hook.mjs server.mjs run.mjs search.mjs "$out/"
      cp -r fixtures skills "$out/"
      # Settings register the hooks directly, so keep one registration.
      jq --arg node "${lib.getExe pkgs.nodejs}" \
        'del(.hooks) | .mcpServers["context-mode"].command = $node' \
        .claude-plugin/plugin.json > "$out/.claude-plugin/plugin.json"
      jq --arg node "${lib.getExe pkgs.nodejs}" --arg root "$out" \
        '.hooks[][].hooks[].command |= (sub("^node "; $node + " ") | split("''${CLAUDE_PLUGIN_ROOT}") | join($root))' \
        hooks/claude-code.json > "$out/hooks/claude-code.json"
      runHook postInstall
    '';
  };
  contextModeServer = {
    command = lib.getExe pkgs.nodejs;
    args = [ "${contextModePkg}/server.mjs" "--agent" "claude-code" ];
  };
in {
  options.claudemodule = {
    enable = mkOption {
      type = types.bool;
      default = false;
      example = true;
      description = ''
        Whether or not to enable claude.
      '';
    };
  };
  config = mkIf cfg.enable {
    programs.claude-code.enable = true;
    home.packages = [ pkgs.nodejs pkgs.bun ];

    # settings.json must be a real writable file (not a nix symlink) so Claude Code
    # can persist plugin registrations. home.activation copies from the nix store.
    # The mcpServers key uses the "plugin_<name>_<server>" format that Claude Code's
    # plugin system generates — required for the MCP server to be started.
    home.activation.claudeSettings = lib.hm.dag.entryAfter [ "writeBoundary" ] (
      let
        settingsBase = pkgs.writeText "claude-settings-base.json" (builtins.toJSON {
          skipAutoPermissionPrompt = true;
          teammateMode = "tmux";
          env = {
            CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS = "1";
          };
          enabledPlugins = { "context-mode" = true; };
          mcpServers."plugin_context-mode_context-mode" = contextModeServer;
        });
        settings = pkgs.runCommand "claude-settings.json" { } ''
          ${lib.getExe pkgs.jq} -s '.[0] * .[1]' \
            ${settingsBase} ${contextModePkg}/hooks/claude-code.json > "$out"
        '';
      in
      ''
        mkdir -p "$HOME/.claude/plugins"
        $DRY_RUN_CMD cp -f ${settings} "$HOME/.claude/settings.json"
        $DRY_RUN_CMD chmod 644 "$HOME/.claude/settings.json"

        # Register context-mode in installed_plugins.json (merge, don't overwrite)
        if [ -z "''${DRY_RUN_CMD:-}" ]; then
          PLUGINS_FILE="$HOME/.claude/plugins/installed_plugins.json"
          if [ ! -f "$PLUGINS_FILE" ]; then
            echo '{"version":2,"plugins":{}}' > "$PLUGINS_FILE"
          fi
          ${pkgs.jq}/bin/jq \
            '."plugins"["context-mode"] = [{"scope":"user","installPath":"${contextModePkg}","version":"${contextModePkg.version}","installedAt":"2026-05-19T14:20:47.000Z","lastUpdated":"2026-05-19T14:20:47.000Z"}]' \
            "$PLUGINS_FILE" > "$PLUGINS_FILE.tmp" && mv "$PLUGINS_FILE.tmp" "$PLUGINS_FILE"

          # Claude Code reads user mcpServers from ~/.claude.json (via P8()), NOT settings.json.
          # Hooks use a different path (wz9 -> B2 -> settings.json), which is why hooks work
          # but MCP doesn't. Merge our server into ~/.claude.json without overwriting other keys.
          CLAUDE_JSON="$HOME/.claude.json"
          if [ ! -f "$CLAUDE_JSON" ]; then
            echo '{}' > "$CLAUDE_JSON"
          fi
          ${pkgs.jq}/bin/jq \
            '.mcpServers["plugin_context-mode_context-mode"] = ${builtins.toJSON contextModeServer}' \
            "$CLAUDE_JSON" > "$CLAUDE_JSON.tmp" && mv "$CLAUDE_JSON.tmp" "$CLAUDE_JSON"
        fi
      ''
    );
    home.file.".claude/plugins/context-mode" = {
      source = "${contextModePkg}";
      recursive = true;
    };
    home.file.".claude/skills/skill-creator" = {
      source = "${claudePluginsOfficial}/plugins/skill-creator/skills/skill-creator";
      recursive = true;
    };
    home.file.".claude/skills/docx" = {
      source = "${claudeSkills}/skills/docx";
      recursive = true;
    };
    home.file.".claude/skills/pdf" = {
      source = "${claudeSkills}/skills/pdf";
      recursive = true;
    };
    home.file.".claude/skills/xlsx" = {
      source = "${claudeSkills}/skills/xlsx";
      recursive = true;
    };
    home.file.".claude/skills/pptx" = {
      source = "${claudeSkills}/skills/pptx";
      recursive = true;
    };
    home.file.".claude/skills/ctx-doctor" = {
      source = "${contextModePkg}/skills/ctx-doctor";
      recursive = true;
    };
    home.file.".claude/skills/ctx-stats" = {
      source = "${contextModePkg}/skills/ctx-stats";
      recursive = true;
    };
    home.file.".claude/skills/ctx-upgrade" = {
      source = "${contextModePkg}/skills/ctx-upgrade";
      recursive = true;
    };
  };
}
