# AI services module. Coordinates Ollama, Open WebUI, and llama-server.
#
# Desktop: Ollama auto-starts at boot. llama-server starts manually:
#   sudo systemctl start qwen4-programming       # Qwen4-35B-A3B, 4 slots (port 8001)
#   sudo systemctl start qwen4-assist             # Qwen4-35B-A3B, 1 slot  (port 8001)
#   sudo systemctl start inkling2-programming     # Inkling-2-Mini, 5 slots (port 8002)
#   sudo systemctl start inkling2-assist          # Inkling-2-Mini, 1 slot  (port 8002)
#   sudo systemctl start qwen4-min                # Qwen4-35B-A3B, 1 slot, 128k (port 8001)
#   sudo systemctl start inkling2-min             # Inkling-2-Mini, 1 slot, 128k (port 8002)
# The four 1M-context units are mutually exclusive; the two *-min units are not.
# Open WebUI is disabled on desktop (dedicated LXC connects remotely).
# Tatchi: llama-server (CUDA) auto-starts at boot with the fine-tuned HA
#   model. Ollama disabled to maximize memory headroom on 8GB Jetson.
{ lib, config, ... }:
with lib; let
  cfg = config.ai;
in {
  imports = [
    ./repo/ollama.nix
    ./repo/openwebui.nix
    ./repo/llama-server.nix
  ];

  options.ai = {
    enable = mkEnableOption "AI services";

    acceleration = mkOption {
      type = types.enum [ "rocm" "jetson-cuda" ];
      default = "rocm";
      description = "GPU acceleration backend for ollama.";
    };

    ollama = {
      enable = mkOption {
        type = types.bool;
        default = true;
        description = "Enable Ollama LLM server.";
      };

      autoStart = mkOption {
        type = types.bool;
        default = true;
        description = "Auto-start Ollama at boot.";
      };
    };

    models = mkOption {
      type = types.listOf types.str;
      default = [];
      description = "Ollama models to preload on startup.";
    };

    idleTimeout = mkOption {
      type = types.nullOr types.str;
      default = null;
      example = "5min";
      description = "Stop ollama after this idle period. Null disables the timeout.";
    };

    openwebui = {
      enable = mkEnableOption "Open WebUI frontend";

      port = mkOption {
        type = types.port;
        default = 8080;
        description = "Port for Open WebUI.";
      };

      corsOrigin = mkOption {
        type = types.str;
        default = "*";
        example = "https://ai.example.com";
        description = "Value for CORS_ALLOW_ORIGIN.";
      };

      openaiBaseUrl = mkOption {
        type = types.str;
        default = "http://localhost:8001/v1";
        description = "OpenAI-compatible endpoint for llama-server. Open WebUI connects to both Ollama and this.";
      };
    };

    # llama.cpp server with Vulkan (desktop) or CUDA (Jetson) backend.
    # Supports MTP speculative decoding and hybrid-thinking reasoning.
    llamaServer = {
      enable = mkEnableOption "llama.cpp server (Vulkan or CUDA backend)";

      modelPath = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Absolute path to the main GGUF model file (single-model units). Null disables them.";
      };

      draftModelPath = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Path to a separate MTP draft head GGUF (Gemma 4 needs this; Qwen has it embedded).";
      };

      alias = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Display name for the model.";
      };

      port = mkOption {
        type = types.port;
        default = 8001;
        description = "Port for llama-server (single-model units).";
      };

      contextSize = mkOption {
        type = types.int;
        default = 1048576;
        description = "Total context window size. Divided across parallel slots.";
      };

      kvCacheType = mkOption {
        type = types.str;
        default = "q8_0";
        description = "KV cache type (-ctk/-ctv).";
      };

      minKvCacheType = mkOption {
        type = types.str;
        default = "q8_0";
        description = "KV cache type (-ctk/-ctv) for the *-min units.";
      };

      minContextSize = mkOption {
        type = types.int;
        default = 131072;
        description = "Total context for qwen4-min and inkling2-min (1 slot each).";
      };

      acceleration = mkOption {
        type = types.enum [ "vulkan" "cuda" ];
        default = "vulkan";
        description = "GPU acceleration backend for llama-server.";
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

      specDraftNMax = mkOption {
        type = types.int;
        default = 3;
        description = "Max draft tokens for speculative decoding. NVIDIA recommends 7 for DFlash.";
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

      parallel = mkOption {
        type = types.int;
        default = 4;
        description = "Number of concurrent request slots.";
      };

      ubatchSize = mkOption {
        type = types.int;
        default = 1024;
        description = "Micro-batch size for prompt processing.";
      };

      gpuLayers = mkOption {
        type = types.int;
        default = 99;
        description = "Number of layers to offload to GPU (-ngl).";
      };

      flashAttention = mkOption {
        type = types.bool;
        default = true;
        description = "Enable flash attention (-fa 1).";
      };

      warmup = mkOption {
        type = types.bool;
        default = true;
        description = "Enable warmup at startup (pre-compiles shaders, pre-allocates KV cache).";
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

      user = mkOption {
        type = types.str;
        default = "lalobied";
        description = "User account to run the service as (for GPU access).";
      };

      extraFlags = mkOption {
        type = types.listOf types.str;
        default = [];
        description = "Additional flags to pass to llama-server.";
      };

      # --- Qwen4-35B-A3B per-model options ---

      qwen4ModelPath = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Path to the Qwen4-35B-A3B GGUF. Null disables Qwen4 units.";
      };

      qwen4DraftModelPath = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Path to a separate Qwen4 MTP draft GGUF. Null uses the embedded MTP layer.";
      };

      qwen4Alias = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Display name for Qwen4.";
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
        description = "Parallel slots for qwen4-programming.";
      };

      qwen4EnableSpeculative = mkOption {
        type = types.bool;
        default = true;
        description = "Enable MTP speculative decoding for Qwen4.";
      };

      qwen4SpecDraftNMax = mkOption {
        type = types.int;
        default = 3;
        description = "Max draft tokens for Qwen4 MTP.";
      };

      # --- Inkling-2-Mini per-model options ---

      inkling2ModelPath = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Path to the Inkling-2-Mini GGUF. Null disables Inkling2 units.";
      };

      inkling2Alias = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Display name for Inkling-2-Mini.";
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
        description = "Parallel slots for inkling2-programming.";
      };
    };
  };

  config = mkIf cfg.enable {
    ollamamodule = mkIf cfg.ollama.enable {
      enable = true;
      acceleration = cfg.acceleration;
      models = cfg.models;
      idleTimeout = cfg.idleTimeout;
      autoStart = cfg.ollama.autoStart;
    };

    openwebuimodule = mkIf cfg.openwebui.enable {
      enable = true;
      port = cfg.openwebui.port;
      corsOrigin = cfg.openwebui.corsOrigin;
      ollamaEnabled = cfg.ollama.enable;
      openaiBaseUrl = mkIf cfg.llamaServer.enable cfg.openwebui.openaiBaseUrl;
    };

    llamaservermodule = mkIf cfg.llamaServer.enable {
      enable = true;
      acceleration = cfg.llamaServer.acceleration;
      enableSpeculative = cfg.llamaServer.enableSpeculative;
      specType = cfg.llamaServer.specType;
      specDraftNMax = cfg.llamaServer.specDraftNMax;
      enableReasoning = cfg.llamaServer.enableReasoning;
      autoStart = cfg.llamaServer.autoStart;
      modelPath = cfg.llamaServer.modelPath;
      draftModelPath = cfg.llamaServer.draftModelPath;
      alias = cfg.llamaServer.alias;
      port = cfg.llamaServer.port;
      contextSize = cfg.llamaServer.contextSize;
      kvCacheType = cfg.llamaServer.kvCacheType;
      minKvCacheType = cfg.llamaServer.minKvCacheType;
      minContextSize = cfg.llamaServer.minContextSize;
      parallel = cfg.llamaServer.parallel;
      ubatchSize = cfg.llamaServer.ubatchSize;
      gpuLayers = cfg.llamaServer.gpuLayers;
      flashAttention = cfg.llamaServer.flashAttention;
      warmup = cfg.llamaServer.warmup;
      mmap = cfg.llamaServer.mmap;
      reasoningBudget = cfg.llamaServer.reasoningBudget;
      user = cfg.llamaServer.user;
      extraFlags = cfg.llamaServer.extraFlags;

      # Qwen4 per-model passthrough
      qwen4ModelPath = cfg.llamaServer.qwen4ModelPath;
      qwen4DraftModelPath = cfg.llamaServer.qwen4DraftModelPath;
      qwen4Alias = cfg.llamaServer.qwen4Alias;
      qwen4Port = cfg.llamaServer.qwen4Port;
      qwen4ContextSize = cfg.llamaServer.qwen4ContextSize;
      qwen4UbatchSize = cfg.llamaServer.qwen4UbatchSize;
      qwen4Parallel = cfg.llamaServer.qwen4Parallel;
      qwen4EnableSpeculative = cfg.llamaServer.qwen4EnableSpeculative;
      qwen4SpecDraftNMax = cfg.llamaServer.qwen4SpecDraftNMax;

      # Inkling2 per-model passthrough
      inkling2ModelPath = cfg.llamaServer.inkling2ModelPath;
      inkling2Alias = cfg.llamaServer.inkling2Alias;
      inkling2Port = cfg.llamaServer.inkling2Port;
      inkling2ContextSize = cfg.llamaServer.inkling2ContextSize;
      inkling2UbatchSize = cfg.llamaServer.inkling2UbatchSize;
      inkling2Parallel = cfg.llamaServer.inkling2Parallel;
    };
  };
}
