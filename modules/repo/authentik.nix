# modules/repo/authentik.nix
# Authentik IdP/SSO via official Docker Compose on NixOS.
#
# Uses the official Authentik docker-compose.yml with its own PostgreSQL
# and Redis in the compose stack. The compose file is committed alongside
# this module; the .env file (with secrets) is generated at runtime.
#
# Branded email templates live in authentik-email-templates/ next to this
# module and are copied into place at service start.
#
# The image tag is pinned via the `version` option — bump it to upgrade,
# following Authentik's sequential minor-version upgrade path.
#
# Secrets (secretKey, postgresPassword) are NOT hardcoded — the host
# file passes them via module options. Keep them out of the public repo.
{ pkgs, lib, config, ... }:

with lib;
let
  cfg = config.authentikmodule;
  composeFile = pkgs.writeText "authentik-compose.yml" (builtins.readFile ./authentik-compose.yml);
in
{
  options.authentikmodule = {
    enable = mkEnableOption "Authentik IdP via Docker Compose";

    version = mkOption {
      type = types.str;
      default = "2026.8.7";
      description = ''
        Authentik Docker image tag (ghcr.io/goauthentik/server).
        Bump to upgrade — follow Authentik's sequential minor-version
        upgrade path (e.g. 2026.5.x → 2026.8.x, do not skip).
      '';
    };

    secretKey = mkOption {
      type = types.str;
      description = "Authentik secret key for token signing (generate with: openssl rand -hex 64)";
    };

    postgresPassword = mkOption {
      type = types.str;
      description = "Password for the Authentik PostgreSQL user";
    };

    emailHost = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "SMTP server hostname for Authentik email notifications.";
    };

    emailPort = mkOption {
      type = types.int;
      default = 465;
      description = "SMTP server port.";
    };

    emailUsername = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "SMTP authentication username (full email address).";
    };

    emailPassword = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "SMTP authentication password (use an app password, not your account password).";
    };

    emailFrom = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Sender email address for Authentik notifications.";
    };

    emailUseSSL = mkOption {
      type = types.bool;
      default = true;
      description = "Use implicit TLS/SSL (typically port 465).";
    };

    emailUseTLS = mkOption {
      type = types.bool;
      default = false;
      description = "Use STARTTLS / explicit TLS (typically port 587).";
    };

    emailTimeout = mkOption {
      type = types.int;
      default = 10;
      description = "SMTP connection timeout in seconds.";
    };
  };

  config = mkIf cfg.enable {
    virtualisation.docker.enable = true;

    systemd.services.authentik = {
      description = "Authentik Docker Compose stack";
      after = [ "docker.service" "docker.socket" ];
      wants = [ "docker.service" ];
      wantedBy = [ "multi-user.target" ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
      };
      preStart = ''
        mkdir -p /var/lib/authentik/{data,certs,custom-templates}
        # Branded email templates. Adds or overwrites files only; anything
        # copied here by hand is left in place.
        cp -r --no-preserve=mode ${./authentik-email-templates}/. /var/lib/authentik/custom-templates/
        cat > /var/lib/authentik/.env << EOF
        PG_PASS=${cfg.postgresPassword}
        AUTHENTIK_SECRET_KEY=${cfg.secretKey}
        AUTHENTIK_TAG=${cfg.version}
        ${optionalString (cfg.emailHost != null) ''
        AUTHENTIK_EMAIL__HOST=${cfg.emailHost}
        AUTHENTIK_EMAIL__PORT=${toString cfg.emailPort}
        AUTHENTIK_EMAIL__USERNAME=${cfg.emailUsername}
        AUTHENTIK_EMAIL__PASSWORD=${cfg.emailPassword}
        AUTHENTIK_EMAIL__USE_SSL=${boolToString cfg.emailUseSSL}
        AUTHENTIK_EMAIL__USE_TLS=${boolToString cfg.emailUseTLS}
        AUTHENTIK_EMAIL__FROM=${cfg.emailFrom}
        AUTHENTIK_EMAIL__TIMEOUT=${toString cfg.emailTimeout}
        ''}
        EOF
        chmod 600 /var/lib/authentik/.env
        cp ${composeFile} /var/lib/authentik/docker-compose.yml
      '';
      script = ''
        ${pkgs.docker}/bin/docker compose --project-directory /var/lib/authentik up -d
      '';
      preStop = ''
        ${pkgs.docker}/bin/docker compose --project-directory /var/lib/authentik down
      '';
    };

    networking.firewall.allowedTCPPorts = [ 9000 9443 ];
  };
}
