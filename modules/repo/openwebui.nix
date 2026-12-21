# Open WebUI frontend for local or remote inference endpoints.
{ lib, config, ... }:
with lib; let
  cfg = config.openwebuimodule;
in {
  options.openwebuimodule = {
    enable = mkEnableOption "Open WebUI frontend for AI chat";

    port = mkOption {
      type = types.port;
      default = 8080;
      description = "Port to listen on.";
    };

    corsOrigin = mkOption {
      type = types.str;
      default = "*";
      example = "https://ai.example.com";
      description = "Value for CORS_ALLOW_ORIGIN.";
    };

    openaiBaseUrl = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "OpenAI-compatible endpoint URL (llama-server). When set, both Ollama and this endpoint appear in the dropdown.";
    };

    openaiBaseUrls = mkOption {
      type = types.listOf types.str;
      default = optional (cfg.openaiBaseUrl != null) cfg.openaiBaseUrl;
      description = "OpenAI-compatible base URLs, in connection order.";
    };

    ollamaEnabled = mkOption {
      type = types.bool;
      default = true;
      description = ''
        Enable the native Ollama backend. Set false only on hosts with no Ollama.
      '';
    };

    # --- OIDC / SSO via Authentik (or any OIDC provider) ---

    oidcEnable = mkOption {
      type = types.bool;
      default = false;
      description = "Enable OIDC SSO. Requires oidcClientId, oidcClientSecret, oidcProviderUrl.";
    };

    oidcClientId = mkOption {
      type = types.str;
      default = "";
      description = "OIDC client ID from the provider (e.g. Authentik).";
    };

    oidcClientSecret = mkOption {
      type = types.str;
      default = "";
      description = "OIDC client secret from the provider.";
    };

    oidcProviderUrl = mkOption {
      type = types.str;
      default = "";
      example = "https://auth.example.com/application/o/openwebui/.well-known/openid-configuration";
      description = "Full URL to the provider's OpenID configuration endpoint.";
    };

    oidcRedirectUri = mkOption {
      type = types.str;
      default = "";
      example = "https://ai.example.com/oauth/oidc/callback";
      description = "Redirect URI registered with the provider. When empty, Open WebUI derives it from the incoming request.";
    };

    oidcProviderName = mkOption {
      type = types.str;
      default = "Authentik";
      description = "Provider name shown on the login button.";
    };

    oidcScopes = mkOption {
      type = types.str;
      default = "openid email profile";
      description = "OAuth scopes to request.";
    };

    oidcEnableSignup = mkOption {
      type = types.bool;
      default = true;
      description = "Allow OIDC to create new accounts on first login.";
    };

    oidcMergeByEmail = mkOption {
      type = types.bool;
      default = true;
      description = "Merge OIDC accounts with existing local accounts by email.";
    };

    oidcAutoRedirect = mkOption {
      type = types.bool;
      default = false;
      description = ''
        Send users who are not signed in straight to the provider instead of
        showing the "Continue with SSO" screen. Open WebUI documents this as
        requiring exactly one provider, oidcDisableLoginForm = true and no LDAP.
      '';
    };

    oidcDisableLoginForm = mkOption {
      type = types.bool;
      default = false;
      description = "Hide the local username/password login form (SSO only).";
    };

    oidcDisablePasswordAuth = mkOption {
      type = types.bool;
      default = false;
      description = "Disable local password authentication entirely.";
    };

    webuiUrl = mkOption {
      type = types.str;
      default = "";
      example = "https://ai.example.com";
      description = "Public URL of the Open WebUI instance. Used for OAuth redirect after callback and must match the provider's registered redirect URI origin.";
    };
  };

  config = mkIf cfg.enable {
    services.open-webui = {
      enable = true;
      port = cfg.port;
      host = "0.0.0.0";
      environment = {
        CORS_ALLOW_ORIGIN = cfg.corsOrigin;
      } // (optionalAttrs (cfg.webuiUrl != "") {
        WEBUI_URL = cfg.webuiUrl;
      }) // (optionalAttrs (!cfg.ollamaEnabled) {
        ENABLE_OLLAMA_API = "False";
      }) // (optionalAttrs (cfg.openaiBaseUrls != []) {
        # Open WebUI's default persistent config applies: these values seed its config DB on first start only.
        OPENAI_API_BASE_URLS = concatStringsSep ";" cfg.openaiBaseUrls;
        # One placeholder per local llama.cpp endpoint; neither requires credentials.
        OPENAI_API_KEYS = concatStringsSep ";" (map (_: "llama-server") cfg.openaiBaseUrls);
      }) // (optionalAttrs cfg.oidcEnable {
        OAUTH_CLIENT_ID = cfg.oidcClientId;
        OAUTH_CLIENT_SECRET = cfg.oidcClientSecret;
        OPENID_PROVIDER_URL = cfg.oidcProviderUrl;
        OAUTH_PROVIDER_NAME = cfg.oidcProviderName;
        OAUTH_SCOPES = cfg.oidcScopes;
        ENABLE_OAUTH_SIGNUP = boolToString cfg.oidcEnableSignup;
        OAUTH_AUTO_REDIRECT = boolToString cfg.oidcAutoRedirect;
        OAUTH_MERGE_ACCOUNTS_BY_EMAIL = boolToString cfg.oidcMergeByEmail;
        ENABLE_LOGIN_FORM = boolToString (!cfg.oidcDisableLoginForm);
        ENABLE_PASSWORD_AUTH = boolToString (!cfg.oidcDisablePasswordAuth);
      }) // (optionalAttrs (cfg.oidcEnable && cfg.oidcRedirectUri != "") {
        OPENID_REDIRECT_URI = cfg.oidcRedirectUri;
      });
    };

    systemd.services.open-webui = mkMerge [
      {
        wantedBy = [ "multi-user.target" ];
      }
      (mkIf cfg.ollamaEnabled {
        after = [ "ollama.service" ];
        wants = [ "ollama.service" ];
      })
    ];

    networking.firewall.allowedTCPPorts = [ cfg.port ];
  };
}