# Proxmox supplies the root disk and eth0 address; inference stays on desktopOS.
{ lib, ... }:

let
  secrets = import ../secrets/openwebuisecrets.nix;
in
{
  imports = [
    ../templates/lxctemplate.nix
    ../modules/ghostty-terminfo.nix
    ../modules/repo/openwebui.nix
  ];

  proxmoxLXC.manageHostName = true;
  networking.hostName = "ai";
  system.stateVersion = "26.11";
  nixpkgs.config.allowUnfreePredicate = pkg: lib.getName pkg == "open-webui";

  openwebuimodule = {
    enable = true;
    port = 8080;
    ollamaEnabled = false;
    openaiBaseUrls = [
      "http://desktop.home:8001/v1" # Qwen4-35B-A3B
      "http://desktop.home:8002/v1" # Inkling-2-Mini
    ];

    # OIDC SSO via Authentik.
    # Redirect URI and WEBUI_URL are intentionally left empty — Open WebUI
    # derives them from the incoming request, so both ai.tatchi.org (internal)
    # and ai.wavecave.dev (external) work. Register both callback URIs in Authentik:
    #   https://ai.tatchi.org/oauth/oidc/callback
    #   https://ai.wavecave.dev/oauth/oidc/callback
    oidcEnable = true;
    oidcClientId = secrets.clientId;
    oidcClientSecret = secrets.clientSecret;
    oidcProviderUrl = "https://auth.wavecave.dev/application/o/openwebui-oidc/.well-known/openid-configuration";
    # Open WebUI sends the browser to this one address after signing in,
    # whichever domain the sign-in started on.
    webuiUrl = "https://ai.wavecave.dev";
    # Keep local login enabled for admin fallback; flip to true once SSO is confirmed.
    oidcDisableLoginForm = false;
    oidcDisablePasswordAuth = false;
  };
}
