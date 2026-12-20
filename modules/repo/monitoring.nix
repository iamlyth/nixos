# modules/repo/monitoring.nix
# Prometheus + Grafana monitoring stack.
# Prometheus collects metrics (self, node_exporter, Home Assistant, and — when
# pveNode is set — Proxmox via the PVE exporter); Grafana visualizes them with
# a pre-provisioned Prometheus data source.
#
# Secrets live in the host's sops file (logOS: secrets/logOS.yaml) and are
# decrypted by sops-nix to /run/secrets at activation — they never reach the
# Nix store. Required keys in the sops file:
#   grafana_secret_key   Grafana secret key (encrypts secrets in Grafana's DB)
#   ha_prometheus_token  Home Assistant long-lived token for /api/prometheus
#   pve_token            Proxmox API token value for prometheus@pve!<pveTokenName>
#   grafana_smtp_user       Purelymail SMTP login (mailbox that owns the app password)
#   grafana_smtp_password  Purelymail SMTP app password (when alertEmail is enabled)
{ config, lib, ... }:
with lib;
let
  cfg = config.monitoringmodule;
in
{
  options.monitoringmodule = {
    enable = mkEnableOption "Prometheus + Grafana monitoring stack";

    pveNode = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Proxmox node (IP or hostname) scraped through the PVE exporter; null disables the PVE job.";
    };

    pveTokenName = mkOption {
      type = types.str;
      default = "exporter";
      description = "API token ID (the part after the '!') of the prometheus@pve token whose value is the pve_token secret.";
    };

    telegrafTargets = mkOption {
      type = types.listOf types.str;
      default = [ ];
      example = [ "10.23.10.2:9273" ];
      description = "host:port endpoints of Telegraf (lm-sensors + smartctl temperatures on the Proxmox nodes), scraped as job 'sensors'.";
    };

    alertEmail = {
      enable = mkEnableOption "Grafana alert email through the Purelymail SMTP relay";

      recipient = mkOption {
        type = types.str;
        description = "Address alert emails are sent to.";
      };

      smtpHost = mkOption {
        type = types.str;
        default = "smtp.purelymail.com:465";
        description = "SMTP host:port (465 = implicit TLS).";
      };

      fromAddress = mkOption {
        type = types.str;
        default = "alerts@wavecave.dev";
      };

      fromName = mkOption {
        type = types.str;
        default = "Grafana Alerts";
      };
    };
  };

  config = mkIf cfg.enable {
    # sops-nix decrypts these to /run/secrets/<name>. The group defaults to the
    # owner's primary group.
    sops.secrets = {
      grafana_secret_key.owner = "grafana";
      ha_prometheus_token.owner = "prometheus";
      pve_token.owner = "pve-exporter"; # user created by services.prometheus.exporters.pve
    };

    # The PVE exporter reads credentials from an environment file; render it
    # in /run/secrets/rendered from the sops secret.
    sops.templates."pve-exporter.env" = {
      owner = "pve-exporter";
      # The exporter reads this file only at start; restart it when the token changes.
      restartUnits = [ "prometheus-pve-exporter.service" ];
      content = ''
        PVE_USER=prometheus@pve
        PVE_TOKEN_NAME=${cfg.pveTokenName}
        PVE_TOKEN_VALUE=${config.sops.placeholder.pve_token}
        PVE_VERIFY_SSL=false
      '';
    };

    # Grafana reads every ini setting from a GF_* environment variable; the SMTP
    # login and password arrive through an EnvironmentFile instead of the
    # generated ini, so neither reaches the store. The login is the Purelymail
    # mailbox that owns the app password; From stays the alerts@ address.
    sops.secrets.grafana_smtp_user = mkIf cfg.alertEmail.enable {
      owner = "grafana";
      mode = "0400";
    };
    sops.secrets.grafana_smtp_password = mkIf cfg.alertEmail.enable {
      owner = "grafana";
      mode = "0400";
    };
    sops.templates."grafana-smtp.env" = mkIf cfg.alertEmail.enable {
      owner = "grafana";
      restartUnits = [ "grafana.service" ];
      content = ''
        GF_SMTP_USER=${config.sops.placeholder.grafana_smtp_user}
        GF_SMTP_PASSWORD=${config.sops.placeholder.grafana_smtp_password}
      '';
    };

    services.prometheus = {
      enable = true;
      port = 9090;

      # promtool runs inside the build sandbox and cannot see the runtime-only
      # /run/secrets credential files, so it would reject a correct config;
      # check the syntax only.
      checkConfig = "syntax-only";

      exporters = {
        node = {
          enable = true;
          enabledCollectors = [ "systemd" ];
        };
        pve.enable = cfg.pveNode != null;
        pve.environmentFile = mkIf (cfg.pveNode != null) config.sops.templates."pve-exporter.env".path;
      };

      scrapeConfigs = [
        {
          job_name = "prometheus";
          static_configs = [{ targets = [ "localhost:${toString config.services.prometheus.port}" ]; }];
        }
        {
          job_name = "node";
          static_configs = [{ targets = [ "localhost:${toString config.services.prometheus.exporters.node.port}" ]; }];
        }
        {
          job_name = "homeassistant";
          metrics_path = "/api/prometheus";
          authorization = {
            type = "Bearer";
            credentials_file = config.sops.secrets.ha_prometheus_token.path;
          };
          static_configs = [{ targets = [ "10.23.30.50:8123" ]; }];
        }
      ] ++ optionals (cfg.pveNode != null) [
        {
          job_name = "pve";
          metrics_path = "/pve";
          params = {
            module = [ "default" ];
            cluster = [ "1" ];
            node = [ "1" ];
          };
          static_configs = [{ targets = [ cfg.pveNode ]; }];
          # Follow the upstream pve-exporter example: the scraped address is the
          # Proxmox node (passed as ?target=), the actual scrape goes to the
          # exporter on localhost.
          relabel_configs = [
            {
              source_labels = [ "__address__" ];
              target_label = "__param_target";
            }
            {
              source_labels = [ "__param_target" ];
              target_label = "instance";
            }
            {
              target_label = "__address__";
              replacement = "localhost:${toString config.services.prometheus.exporters.pve.port}";
            }
          ];
        }
      ] ++ optionals (cfg.telegrafTargets != [ ]) [
        {
          job_name = "sensors";
          static_configs = [{ targets = cfg.telegrafTargets; }];
        }
      ];
    };

    services.grafana = {
      enable = true;
      settings = {
        server = {
          http_addr = "0.0.0.0";
          http_port = 3000;
          domain = "localhost";
        };
        smtp = mkIf cfg.alertEmail.enable {
          enabled = true;
          host = cfg.alertEmail.smtpHost;
          from_address = cfg.alertEmail.fromAddress;
          from_name = cfg.alertEmail.fromName;
          startTLS_policy = "NoStartTLS"; # 465 is implicit TLS
        };
        # $__file{} is Grafana's file provider: the generated ini in the store
        # holds only this path, sops-nix supplies the value at runtime.
        security.secret_key = "$__file{${config.sops.secrets.grafana_secret_key.path}}";
      };
      provision.datasources.settings.datasources = [
        {
          name = "Prometheus";
          type = "prometheus";
          access = "proxy";
          url = "http://localhost:${toString config.services.prometheus.port}";
          isDefault = true;
        }
      ];

      # Contact point and default policy. Provisioning replaces the whole
      # notification-policy tree, which is fine since this is all of it.
      provision.alerting = mkIf cfg.alertEmail.enable {
        contactPoints.settings.contactPoints = [
          {
            name = "email";
            receivers = [
              {
                uid = "email";
                type = "email";
                settings.addresses = cfg.alertEmail.recipient;
              }
            ];
          }
        ];
        policies.settings.policies = [
          {
            receiver = "email";
            group_by = [ "alertname" "instance" "host" ];
            group_wait = "30s";
            group_interval = "5m";
            repeat_interval = "4h";
          }
        ];
      };
    };

    systemd.services.grafana.serviceConfig.EnvironmentFile = mkIf cfg.alertEmail.enable [
      config.sops.templates."grafana-smtp.env".path
    ];

    networking.firewall.allowedTCPPorts = [ 9090 3000 ];
  };
}
