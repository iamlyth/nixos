# llama.cpp server with Vulkan (Strix Halo) or CUDA (Jetson) backend.
# Supports MTP speculative decoding (optional) and hybrid-thinking reasoning.
#
# Multi-model topology (desktop):
#   sudo systemctl start qwen4-programming       # Qwen4-35B-A3B, 4 parallel slots (port 8001)
#   sudo systemctl start qwen4-assist             # Qwen4-35B-A3B, 1 slot, full ctx  (port 8001)
#   sudo systemctl start inkling2-programming     # Inkling-2-Mini, 5 parallel slots (port 8002)
#   sudo systemctl start inkling2-assist          # Inkling-2-Mini, 1 slot, full ctx (port 8002)
#   sudo systemctl start qwen4-min                # Qwen4-35B-A3B, 1 slot, minContextSize (port 8001)
#   sudo systemctl start inkling2-min             # Inkling-2-Mini, 1 slot, minContextSize (port 8002)
# The four full-window units are mutually exclusive (one at a time: a 1M
# context uses most of RAM). The two *-min units have no conflicts and can run
# together. Each port is shared by one model's three units, so stop the other
# units on that port before starting one.
#
# Single-model topology (tatchiOS: nemotron-e4b-ha):
#   sudo systemctl start llama-server             # main unit, multi-slot
#   sudo systemctl start llama-server-single      # single slot, full context (conflicts with main)
# Enabled when modelPath is set; the 6 variant units are enabled when their
# per-model paths are set. Both topologies can coexist if ports differ.
{ pkgs, lib, config, ... }:
with lib;
let
  cfg = config.llamaservermodule;
  # Conflicts work in both directions. Give each conflicting pair just one
  # ordering edge so the outgoing model finishes stopping before the next loads.
  # The four full-window units never run together. Each pair is listed once,
  # declared by the unit that comes first in this block.
  qwen4ProgrammingConflicts = [
    "qwen4-assist.service" "inkling2-programming.service" "inkling2-assist.service"
  ];
  qwen4AssistConflicts = [ "inkling2-programming.service" "inkling2-assist.service" ];
  inkling2ProgrammingConflicts = [ "inkling2-assist.service" ];
  llamaPackage = if cfg.acceleration == "cuda" then
    (pkgs.llama-cpp.override { cudaSupport = true; })
  else
    pkgs.llama-cpp-vulkan;
  jetsonFixRules = pkgs.writeTextFile {
    name = "99-z-llama-jetson-fix";
    destination = "/lib/udev/rules.d/99-z-llama-jetson-fix.rules";
    text = ''
      KERNEL=="nvhost-sched-gpu", GROUP="video", MODE="0660"
    '';
  };

  # Build llama-server scriptArgs from a parameter set.
  # Used by all units to avoid duplicating the 30-line flag list.
  mkServerArgs = { modelPath, port, contextSize, parallel, ubatchSize,
                   enableSpeculative ? false, specType ? "draft-mtp",
                   draftModelPath ? null, specDraftNMax ? 3,
                   gpuLayers ? cfg.gpuLayers, draftGpuLayers ? cfg.draftGpuLayers,
                   flashAttention ? cfg.flashAttention,
                   kvCacheType ? cfg.kvCacheType, host ? cfg.host,
                   mmap ? cfg.mmap, warmup ? cfg.warmup,
                   enableReasoning ? cfg.enableReasoning,
                   reasoningBudget ? cfg.reasoningBudget,
                   alias ? null, extraFlags ? cfg.extraFlags
                 }:
    builtins.concatStringsSep " " ([
      "-m" modelPath
      "-ngl" (toString gpuLayers)
      "--ctx-size" (toString contextSize)
      "--port" (toString port)
      "--host" host
      "--jinja"
      "--ubatch-size" (toString ubatchSize)
      "-fa" (if flashAttention then "1" else "0")
      "-ctk" kvCacheType
      "-ctv" kvCacheType
      "--cache-prompt"
      "--parallel" (toString parallel)
    ] ++ (optionals (enableSpeculative && specType == "draft-dflash") [
      "--spec-type" "draft-dflash"
      "--spec-draft-model" draftModelPath
      "--spec-draft-n-max" (toString specDraftNMax)
      "--spec-draft-ngl" (toString draftGpuLayers)
    ]) ++ (optionals (enableSpeculative && specType == "draft-mtp") [
      "--spec-type" "draft-mtp"
      "--spec-draft-n-max" (toString specDraftNMax)
      "-ngld" (toString draftGpuLayers)
    ]) ++ (optionals (draftModelPath != null && specType != "draft-dflash") [
      "-md" draftModelPath
    ]) ++ (optional mmap "--load-mode mmap")
      ++ (optionals (alias != null) ["--alias" alias])
      ++ (optionals enableReasoning [
        "--reasoning-budget" (toString reasoningBudget)
        "--reasoning-format" "auto"
      ]) ++ (optional (!warmup) "--no-warmup")
      ++ extraFlags);

  # Common serviceConfig for all llama-server units.
  # ExecStopPost drop_caches is included here (per-unit — NOT inherited).
  mkServiceConfig = mkMerge [
    {
      Type = "simple";
      User = cfg.user;
      Group = "video";
      Restart = "on-failure";
      RestartSec = 10;
      StateDirectory = "llama-cpp";
      CacheDirectory = "llama-cpp";
      # Free page cache when the model unloads so mmap'd weights
      # don't linger in RAM after stopping the service.
      ExecStopPost = [
        "+${pkgs.bash}/bin/bash -c 'echo 3 > /proc/sys/vm/drop_caches || true'"
      ];
    }
    (mkIf (cfg.acceleration == "vulkan") {
      # Shader cache fix (nixpkgs#441531)
      Environment = [
        "GGML_VK_PREFER_HOST_MEMORY=ON"
        "XDG_CACHE_HOME=/var/cache/llama-cpp"
        "MESA_SHADER_CACHE_DIR=/var/cache/llama-cpp"
      ];
    })
    (mkIf (cfg.acceleration == "cuda") {
      # Jetson CUDA: need device access and CUDA runtime libraries
      DevicePolicy = mkForce "auto";
      DeviceAllow = mkForce [];
      PrivateDevices = mkForce false;
      SupplementaryGroups = [ "video" ];
      PrivateUsers = mkForce false;
      ProtectProc = mkForce "default";
      Environment = [
        "LD_LIBRARY_PATH=${cfg.package}/lib:/run/opengl-driver/lib"
      ];
    })
  ];

  # Common script for all units.
  serverScript = ''
    exec ${cfg.package}/bin/llama-server "$@"
  '';
in {
  options.llamaservermodule = {
    enable = mkEnableOption "llama.cpp server (Vulkan or CUDA backend)";

    package = mkOption {
      type = types.package;
      default = llamaPackage;
      description = "llama.cpp package (Vulkan for Strix Halo, CUDA for Jetson).";
    };

    acceleration = mkOption {
      type = types.enum [ "vulkan" "cuda" ];
      default = "vulkan";
      description = "GPU acceleration backend.";
    };

    enableSpeculative = mkOption {
      type = types.bool;
      default = true;
      description = "Enable speculative decoding (MTP or DFlash). Disable on memory-constrained devices.";
    };

    specType = mkOption {
      type = types.enum [ "draft-mtp" "draft-dflash" ];
      default = "draft-mtp";
      description = "Speculative decoding type. Use draft-dflash for NVIDIA DFlash drafter.";
    };

    enableReasoning = mkOption {
      type = types.bool;
      default = true;
      description = "Enable hybrid-thinking reasoning. Disable on memory-constrained devices.";
    };

    autoStart = mkOption {
      type = types.bool;
      default = false;
      description = "Auto-start llama-server at boot.";
    };

    # --- Single-model options (tatchiOS: nemotron-e4b-ha) ---
    # When modelPath is set, renders llama-server + llama-server-single units.

    modelPath = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Absolute path to the main GGUF model file. Null disables the single-model units.";
    };

    draftModelPath = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Path to a separate MTP draft head GGUF (Gemma 4 needs this; Qwen has it embedded).";
    };

    alias = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Display name for the model (shows in /v1/models).";
    };

    port = mkOption {
      type = types.port;
      default = 8001;
      description = "Port for llama-server.";
    };

    host = mkOption {
      type = types.str;
      default = "0.0.0.0";
      description = "Host address to bind to.";
    };

    user = mkOption {
      type = types.str;
      default = "lalobied";
      description = "User account to run the service as (for GPU access).";
    };

    contextSize = mkOption {
      type = types.int;
      default = 1048576;
      description = "Total context window size. Divided across parallel slots (e.g. 1048576 / 4 slots = 262144 each).";
    };

    specDraftNMax = mkOption {
      type = types.int;
      default = 3;
      description = "Max draft tokens for MTP. Sweet spot is 3.";
    };

    gpuLayers = mkOption {
      type = types.int;
      default = 99;
      description = "Number of layers to offload to GPU (-ngl).";
    };

    draftGpuLayers = mkOption {
      type = types.int;
      default = 99;
      description = "Number of draft model layers to offload to GPU (-ngld).";
    };

    kvCacheType = mkOption {
      type = types.str;
      default = "q8_0";
      description = "KV cache type for both key and value (-ctk/-ctv).";
    };

    minKvCacheType = mkOption {
      type = types.str;
      default = "q8_0";
      description = "KV cache type for both key and value (-ctk/-ctv) on the *-min units.";
    };

    minContextSize = mkOption {
      type = types.int;
      default = 131072;
      description = "Total context for qwen4-min and inkling2-min (1 slot each).";
    };

    ubatchSize = mkOption {
      type = types.int;
      default = 1024;
      description = "Micro-batch size for prompt processing. 1024 is the Strix Halo sweet spot.";
    };

    flashAttention = mkOption {
      type = types.bool;
      default = true;
      description = "Enable flash attention (-fa 1). Required for good Strix Halo performance.";
    };

    warmup = mkOption {
      type = types.bool;
      default = true;
      description = "Enable warmup at startup (pre-compiles shaders, pre-allocates KV cache). Disable only for faster startup at the cost of high first-request TTFT.";
    };

    mmap = mkOption {
      type = types.bool;
      default = true;
      description = "Use mmap for model weights.";
    };

    reasoningBudget = mkOption {
      type = types.int;
      default = 4096;
      description = "Token cap for hybrid-thinking reasoning. 0 disables thinking.";
    };

    parallel = mkOption {
      type = types.int;
      default = 4;
      description = "Number of concurrent request slots. Allows pi, Hermes, and other clients to share the model.";
    };

    extraFlags = mkOption {
      type = types.listOf types.str;
      default = [];
      description = "Additional flags to pass to llama-server.";
    };

    # --- Qwen4-35B-A3B model options (desktop: programming + assist) ---

    qwen4ModelPath = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Path to the Qwen4-35B-A3B GGUF (first shard if split). Null disables Qwen4 units.";
    };

    qwen4DraftModelPath = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Path to a separate Qwen4 MTP draft GGUF. Null uses the embedded MTP layer.";
    };

    qwen4Alias = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Display name for Qwen4 in /v1/models.";
    };

    qwen4Port = mkOption {
      type = types.port;
      default = 8001;
      description = "Port for Qwen4 llama-server instances.";
    };

    qwen4ContextSize = mkOption {
      type = types.int;
      default = 262144;
      description = "Total context for Qwen4. Divided across parallel slots.";
    };

    qwen4UbatchSize = mkOption {
      type = types.int;
      default = 1024;
      description = "Micro-batch size for Qwen4 prompt processing.";
    };

    qwen4Parallel = mkOption {
      type = types.int;
      default = 4;
      description = "Parallel slots for qwen4-programming. qwen4-assist always uses 1.";
    };

    qwen4EnableSpeculative = mkOption {
      type = types.bool;
      default = true;
      description = "Enable MTP speculative decoding for Qwen4 (embedded in the GGUF).";
    };

    qwen4SpecDraftNMax = mkOption {
      type = types.int;
      default = 3;
      description = "Max draft tokens for Qwen4 MTP.";
    };

    # --- Inkling-2-Mini model options (desktop: programming + assist) ---

    inkling2ModelPath = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Path to the Inkling-2-Mini GGUF. Null disables Inkling2 units.";
    };

    inkling2Alias = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Display name for Inkling-2-Mini in /v1/models.";
    };

    inkling2Port = mkOption {
      type = types.port;
      default = 8002;
      description = "Port for Inkling-2-Mini llama-server instances.";
    };

    inkling2ContextSize = mkOption {
      type = types.int;
      default = 131072;
      description = "Total context for Inkling-2-Mini. Divided across parallel slots.";
    };

    inkling2UbatchSize = mkOption {
      type = types.int;
      default = 2048;
      description = "Micro-batch size for Inkling-2-Mini prompt processing.";
    };

    inkling2Parallel = mkOption {
      type = types.int;
      default = 5;
      description = "Parallel slots for inkling2-programming. inkling2-assist always uses 1.";
    };
  };

  config = mkIf cfg.enable {
    environment.systemPackages = [ cfg.package ];

    # === Single-model units (tatchiOS: nemotron-e4b-ha) ===
    # Gated on modelPath != null. Mutually exclusive on port cfg.port.

    systemd.services.llama-server = mkIf (cfg.modelPath != null) {
      description = "llama.cpp server (Vulkan/CUDA)";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      wantedBy = if cfg.autoStart then [ "multi-user.target" ] else (mkForce [ ]);

      serviceConfig = mkServiceConfig;

      scriptArgs = mkServerArgs {
        modelPath = cfg.modelPath;
        port = cfg.port;
        contextSize = cfg.contextSize;
        parallel = cfg.parallel;
        ubatchSize = cfg.ubatchSize;
        enableSpeculative = cfg.enableSpeculative;
        specType = cfg.specType;
        draftModelPath = cfg.draftModelPath;
        specDraftNMax = cfg.specDraftNMax;
        alias = cfg.alias;
      };

      script = serverScript;
    };

    systemd.services.llama-server-single = mkIf (cfg.modelPath != null) {
      description = "llama.cpp — single slot, full context";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      wantedBy = mkForce [];
      conflicts = [ "llama-server.service" ];
      partOf = [ "llama-server.service" ];

      serviceConfig = mkServiceConfig;

      scriptArgs = mkServerArgs {
        modelPath = cfg.modelPath;
        port = cfg.port;
        contextSize = cfg.contextSize;
        parallel = 1;
        ubatchSize = cfg.ubatchSize;
        enableSpeculative = cfg.enableSpeculative;
        specType = cfg.specType;
        draftModelPath = cfg.draftModelPath;
        specDraftNMax = cfg.specDraftNMax;
        alias = cfg.alias;
      };

      script = serverScript;
    };

    # === Qwen4-35B-A3B units (desktop) ===
    # Gated on qwen4ModelPath != null. Programming/assist/min share port qwen4Port;
    # programming and assist are exclusive with every full-window unit, min is not.
    # MTP speculative decoding is embedded in the unsloth GGUF (no -md needed).

    systemd.services.qwen4-programming = mkIf (cfg.qwen4ModelPath != null) {
      description = "llama.cpp — Qwen4-35B-A3B (programming, ${toString cfg.qwen4Parallel} slots)";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      wantedBy = mkForce [];
      conflicts = qwen4ProgrammingConflicts;
      before = qwen4ProgrammingConflicts;

      serviceConfig = mkServiceConfig;

      scriptArgs = mkServerArgs {
        modelPath = cfg.qwen4ModelPath;
        port = cfg.qwen4Port;
        contextSize = cfg.qwen4ContextSize;
        parallel = cfg.qwen4Parallel;
        ubatchSize = cfg.qwen4UbatchSize;
        enableSpeculative = cfg.qwen4EnableSpeculative;
        specType = "draft-mtp";
        draftModelPath = cfg.qwen4DraftModelPath;
        specDraftNMax = cfg.qwen4SpecDraftNMax;
        alias = cfg.qwen4Alias;
      };

      script = serverScript;
    };

    systemd.services.qwen4-assist = mkIf (cfg.qwen4ModelPath != null) {
      description = "llama.cpp — Qwen4-35B-A3B (assist, 1 slot, full context)";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      wantedBy = mkForce [];
      conflicts = qwen4AssistConflicts;
      before = qwen4AssistConflicts;

      serviceConfig = mkServiceConfig;

      scriptArgs = mkServerArgs {
        modelPath = cfg.qwen4ModelPath;
        port = cfg.qwen4Port;
        contextSize = cfg.qwen4ContextSize;
        parallel = 1;
        ubatchSize = cfg.qwen4UbatchSize;
        enableSpeculative = cfg.qwen4EnableSpeculative;
        specType = "draft-mtp";
        draftModelPath = cfg.qwen4DraftModelPath;
        specDraftNMax = cfg.qwen4SpecDraftNMax;
        alias = cfg.qwen4Alias;
      };

      script = serverScript;
    };

    # === Inkling-2-Mini units (desktop) ===
    # Gated on inkling2ModelPath != null. Programming/assist/min share port inkling2Port;
    # programming and assist are exclusive with every full-window unit, min is not.
    # No speculative decoding — Inkling uses looped layers, not MTP.

    systemd.services.inkling2-programming = mkIf (cfg.inkling2ModelPath != null) {
      description = "llama.cpp — Inkling-2-Mini (programming, ${toString cfg.inkling2Parallel} slots)";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      wantedBy = mkForce [];
      conflicts = inkling2ProgrammingConflicts;
      before = inkling2ProgrammingConflicts;

      serviceConfig = mkServiceConfig;

      scriptArgs = mkServerArgs {
        modelPath = cfg.inkling2ModelPath;
        port = cfg.inkling2Port;
        contextSize = cfg.inkling2ContextSize;
        parallel = cfg.inkling2Parallel;
        ubatchSize = cfg.inkling2UbatchSize;
        enableSpeculative = false;
        alias = cfg.inkling2Alias;
      };

      script = serverScript;
    };

    systemd.services.inkling2-assist = mkIf (cfg.inkling2ModelPath != null) {
      description = "llama.cpp — Inkling-2-Mini (assist, 1 slot, full context)";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      wantedBy = mkForce [];

      serviceConfig = mkServiceConfig;

      scriptArgs = mkServerArgs {
        modelPath = cfg.inkling2ModelPath;
        port = cfg.inkling2Port;
        contextSize = cfg.inkling2ContextSize;
        parallel = 1;
        ubatchSize = cfg.inkling2UbatchSize;
        enableSpeculative = false;
        alias = cfg.inkling2Alias;
      };

      script = serverScript;
    };

    # === Low-memory units (desktop) ===
    # Same models and ports at minContextSize with 1 slot. No conflicts: the two
    # can run together. Each shares its port with that model's full-window units,
    # so stop those first or this unit fails to bind and auto-restarts.

    systemd.services.qwen4-min = mkIf (cfg.qwen4ModelPath != null) {
      description = "llama.cpp — Qwen4-35B-A3B (min, 1 slot, ${toString cfg.minContextSize} ctx)";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      wantedBy = mkForce [];

      serviceConfig = mkServiceConfig;

      scriptArgs = mkServerArgs {
        modelPath = cfg.qwen4ModelPath;
        port = cfg.qwen4Port;
        contextSize = cfg.minContextSize;
        parallel = 1;
        ubatchSize = cfg.qwen4UbatchSize;
        enableSpeculative = cfg.qwen4EnableSpeculative;
        specType = "draft-mtp";
        draftModelPath = cfg.qwen4DraftModelPath;
        specDraftNMax = cfg.qwen4SpecDraftNMax;
        kvCacheType = cfg.minKvCacheType;
        alias = cfg.qwen4Alias;
      };

      script = serverScript;
    };

    systemd.services.inkling2-min = mkIf (cfg.inkling2ModelPath != null) {
      description = "llama.cpp — Inkling-2-Mini (min, 1 slot, ${toString cfg.minContextSize} ctx)";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      wantedBy = mkForce [];

      serviceConfig = mkServiceConfig;

      scriptArgs = mkServerArgs {
        modelPath = cfg.inkling2ModelPath;
        port = cfg.inkling2Port;
        contextSize = cfg.minContextSize;
        parallel = 1;
        ubatchSize = cfg.inkling2UbatchSize;
        enableSpeculative = false;
        kvCacheType = cfg.minKvCacheType;
        alias = cfg.inkling2Alias;
      };

      script = serverScript;
    };

    # Jetson CUDA udev rules for GPU access
    services.udev.packages = mkIf (cfg.acceleration == "cuda") [ jetsonFixRules ];
    services.udev.extraRules = mkIf (cfg.acceleration == "cuda") ''
      SUBSYSTEM=="nvidia-gpu", GROUP="video", MODE="0660"
      KERNEL=="nvmap", GROUP="video", MODE="0660"
    '';

    # Firewall — each port opened only when its model is configured.
    networking.firewall.allowedTCPPorts =
      (optional (cfg.modelPath != null) cfg.port)
      ++ (optional (cfg.qwen4ModelPath != null) cfg.qwen4Port)
      ++ (optional (cfg.inkling2ModelPath != null) cfg.inkling2Port);
  };
}
