# modules/repo/authentik.nix
# Authentik IdP/SSO via official Docker Compose on NixOS.
#
# Uses the official Authentik docker-compose.yml with its own PostgreSQL
# and Redis in the compose stack. The compose file is committed alongside
# this module; the .env file (with secrets) is generated at runtime.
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
        cat > /var/lib/authentik/.env << EOF
        PG_PASS=${cfg.postgresPassword}
        AUTHENTIK_SECRET_KEY=${cfg.secretKey}
        AUTHENTIK_TAG=${cfg.version}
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
