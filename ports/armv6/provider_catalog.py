# CodexBar v0.84.0: docs/provider-ids.md and the registered descriptor display names.
UPSTREAM_CATALOG = {
    "codex": "Codex", "openai": "OpenAI", "azureopenai": "Azure OpenAI", "claude": "Claude",
    "clinepass": "ClinePass", "cursor": "Cursor", "opencode": "OpenCode",
    "opencodego": "OpenCode Go", "alibaba": "Alibaba", "alibabatokenplan": "Alibaba Token Plan",
    "qwencloud": "Qwen Cloud", "factory": "Droid", "fireworks": "Fireworks", "gemini": "Gemini",
    "antigravity": "Antigravity", "copilot": "Copilot", "devin": "Devin", "zai": "z.ai / GLM",
    "minimax": "MiniMax", "manus": "Manus", "kimi": "Kimi Code", "kilo": "Kilo", "kiro": "Kiro",
    "vertexai": "Vertex AI", "augment": "Augment", "jetbrains": "JetBrains AI",
    "moonshot": "Moonshot / Kimi Open Platform", "amp": "Amp", "t3chat": "T3 Chat",
    "langdock": "Langdock", "ollama": "Ollama", "synthetic": "Synthetic",
    "openrouter": "OpenRouter", "elevenlabs": "ElevenLabs", "warp": "Warp", "windsurf": "Windsurf",
    "zed": "Zed", "perplexity": "Perplexity", "mimo": "Xiaomi MiMo", "doubao": "Doubao",
    "sakana": "Sakana AI", "abacus": "Abacus AI", "mistral": "Mistral", "deepseek": "DeepSeek",
    "deepinfra": "DeepInfra", "codebuff": "Codebuff", "venice": "Venice",
    "commandcode": "Command Code", "qoder": "Qoder", "stepfun": "StepFun", "bedrock": "AWS Bedrock",
    "grok": "Grok", "groq": "Groq", "llmproxy": "LLM Proxy", "litellm": "LiteLLM",
    "bifrost": "Bifrost", "aixy": "Aixy", "deepgram": "Deepgram", "soniox": "Soniox", "poe": "Poe",
    "chutes": "Chutes", "neuralwatt": "Neuralwatt", "helmcode": "Helmcode",
    "clawrouter": "ClawRouter", "longcat": "LongCat", "sub2api": "sub2api",
    "wayfinder": "Wayfinder", "zenmux": "ZenMux", "aiand": "ai&", "zoommate": "ZoomMate",
    "xai": "xAI", "xapi": "X API", "notion": "Notion AI", "ibmbob": "IBM Bob",
    "nous": "Nous Portal", "muse": "Muse Code", "coderabbit": "CodeRabbit",
    "replicate": "Replicate", "huggingface": "Hugging Face", "raycast": "Raycast", "pi": "Pi",
    "v0": "v0", "typesafe": "TypeSafe", "hyper": "Charm Hyper", "gitkraken": "GitKraken AI",
    "futureagi": "Future AGI", "devpass": "DevPass", "atlascloud": "Atlas Cloud",
    "vercel": "Vercel AI Gateway", "llmman": "llmman", "xkiro": "xKiro", "museai": "Muse (muse.ai)",
    "lithosai": "LithosAI", "workbuddy": "WorkBuddy", "tavily": "Tavily", "linkup": "Linkup",
    "tinyapi": "TinyApi", "exa": "Exa", "cosmic": "Cosmic AI", "aerostack": "Aerostack",
    "sailresearch": "Sail Research", "sofya": "Sofya", "fal": "fal", "flora": "FLORA",
    "parallel": "Parallel", "claudeplatform": "Claude Platform", "munito": "Munito",
    "traecn": "Trae CN", "chatbox": "Chatbox AI", "abliteration": "abliteration.ai",
    "opendesign": "OpenDesign", "siliconflow": "SiliconFlow", "tripo": "Tripo",
}


def panel_source(provider):
    if provider not in UPSTREAM_CATALOG:
        raise ValueError("未知的服務商")
    if provider == "antigravity":
        return "gemini", "antigravity"  # The original panel feed uses this ID.
    if provider == "gemini":
        return "gemini-cli", "api"
    return provider, "oauth" if provider == "codex" else "api"
