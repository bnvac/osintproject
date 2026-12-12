# NixOS module: services.tieline
self:
{ config, lib, pkgs, ... }:

let
  cfg = config.services.tieline;
  toml = pkgs.formats.toml { };
  configFile = toml.generate "tieline.toml" cfg.settings;
  # Watchlists and a Claude research reader make outbound HTTPS requests; only then wait for the
  # network and pin the CA bundle.
  watching = ((cfg.settings.watch or { }).enabled or false)
    || (((cfg.settings.research or { }).provider or "none") != "none");
in
{
  options.services.tieline = {
    enable = lib.mkEnableOption "Tieline personal relationship graph API";

    package = lib.mkOption {
      type = lib.types.package;
      # self is the flake, or null from nix/nixos.nix (channels): then build with the system's nixpkgs.
      default = if self != null
        then self.packages.${pkgs.stdenv.hostPlatform.system}.tieline
        else pkgs.callPackage ./package.nix { };
      defaultText = lib.literalExpression "tieline.packages.\${system}.tieline";
      description = "Tieline package to run.";
    };

    tokenFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "/run/secrets/tieline-token";
      description = ''
        File holding the API bearer token (e.g. from sops-nix or agenix). Passed to the
        service with systemd LoadCredential, so it never enters the Nix store. When null,
        a token is generated in the state directory on first start.
      '';
    };

    user = lib.mkOption {
      type = lib.types.str;
      default = "tieline";
      description = "User to run as. Set to your login user to export into a vault in your home.";
    };

    group = lib.mkOption {
      type = lib.types.str;
      default = "tieline";
      description = "Group to run as.";
    };

    settings = lib.mkOption {
      type = lib.types.submodule {
        freeformType = toml.type;
        options.server.host = lib.mkOption {
          type = lib.types.str;
          default = "127.0.0.1";
          description = "Bind address. Non-loopback also needs settings.server.allow_remote = true.";
        };
        options.server.port = lib.mkOption {
          type = lib.types.port;
          default = 8765;
          description = "Listen port. No firewall port is opened.";
        };
        options.paths.data_dir = lib.mkOption {
          type = lib.types.str;
          default = "/var/lib/tieline";
          description = "SQLite database, screenshots, generated token.";
        };
        options.paths.cache_dir = lib.mkOption {
          type = lib.types.str;
          default = "/var/cache/tieline";
          description = "Cache directory.";
        };
      };
      default = { };
      example = lib.literalExpression ''
        {
          paths.vault_dir = "/home/ben/Obsidian/Main";
          privacy = { sensitive_policy = "block"; retention_days = 730; };
          scoring.half_life_days = 365;
          agents.mode = "read";              # MCP agents may read but not write
          watch = {                          # off by default: no outbound requests
            enabled = true;
            user_agent = "tieline (you@example.com)";   # SEC EDGAR requires a contact
            min_interval_hours = 6;
          };
          research = {                       # page reader for research runs; "none" stays offline
            provider = "anthropic";
            api_key_file = "/run/secrets/anthropic-api-key";   # sops-nix/agenix, readable by the service user
          };
        }
      '';
      description = "Rendered to /etc/tieline/config.toml. See config.example.toml for every key.";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.etc."tieline/config.toml".source = configFile;
    environment.systemPackages = [ cfg.package ];

    users.users = lib.mkIf (cfg.user == "tieline") {
      tieline = { isSystemUser = true; group = cfg.group; home = "/var/lib/tieline"; };
    };
    users.groups = lib.mkIf (cfg.group == "tieline") { tieline = { }; };

    systemd.services.tieline = {
      description = "Tieline relationship graph API";
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" ] ++ lib.optional watching "network-online.target";
      wants = lib.optional watching "network-online.target";
      restartTriggers = [ configFile ];
      environment = lib.optionalAttrs (cfg.tokenFile != null) {
        TIELINE_TOKEN_FILE = "%d/token";
      } // lib.optionalAttrs watching {
        SSL_CERT_FILE = config.security.pki.caBundle;
      };
      serviceConfig = {
        ExecStart = "${lib.getExe cfg.package} --config /etc/tieline/config.toml serve";
        User = cfg.user;
        Group = cfg.group;
        Restart = "on-failure";
        StateDirectory = "tieline";
        StateDirectoryMode = "0700";
        CacheDirectory = "tieline";
        LoadCredential = lib.optional (cfg.tokenFile != null) "token:${cfg.tokenFile}";
        ReadWritePaths = lib.optional (cfg.settings ? paths && cfg.settings.paths ? vault_dir) cfg.settings.paths.vault_dir;
        # hardening
        NoNewPrivileges = true;
        ProtectSystem = "strict";
        ProtectHome = if (cfg.settings ? paths && cfg.settings.paths ? vault_dir) then "tmpfs" else true;
        BindPaths = lib.optional (cfg.settings ? paths && cfg.settings.paths ? vault_dir) cfg.settings.paths.vault_dir;
        PrivateTmp = true;
        PrivateDevices = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectKernelLogs = true;
        ProtectControlGroups = true;
        ProtectClock = true;
        ProtectHostname = true;
        ProtectProc = "invisible";
        # AF_INET/6 also carry watchlist fetches and research reader calls. The app itself refuses private and loopback
        # targets (SSRF guard), so no IPAddressDeny is needed for that.
        RestrictAddressFamilies = [ "AF_INET" "AF_INET6" "AF_UNIX" ];
        RestrictNamespaces = true;
        RestrictRealtime = true;
        RestrictSUIDSGID = true;
        LockPersonality = true;
        MemoryDenyWriteExecute = true;
        SystemCallArchitectures = "native";
        SystemCallFilter = [ "@system-service" "~@privileged" "~@resources" ];
        CapabilityBoundingSet = "";
        AmbientCapabilities = "";
        UMask = "0077";
      };
    };
  };
}
