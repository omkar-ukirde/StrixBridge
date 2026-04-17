# StrixBridge 🌉

> **Run Strix for free** by routing LLM calls through multiple free providers simultaneously.

StrixBridge is a local proxy that sits between [Strix](https://github.com/usestrix/strix) and free LLM providers. It distributes requests across **all enabled providers in round-robin**, so you can combine Claude Code credits + free API tiers for maximum usage.

## How It Works

```
                                         ┌─ Claude Code CLI (unlimited w/ subscription)
                                         ├─ Gemini CLI (1000/day free)
                                         ├─ Google AI Studio (250/day free)
Strix ──→ StrixBridge (localhost:8000) ──→├─ Groq (1000/day free)
           rotates across all ↑          ├─ OpenRouter (200/day free)
                                         ├─ Mistral (1000/day free)
                                         └─ Ollama (unlimited, local)
```

**With all free APIs enabled = 2,450+ free requests/day. With Claude Code = unlimited.**

Each request goes to the next provider in rotation. If a provider hits its limit or errors, it's automatically skipped.

## Quick Start

### 1. Clone & Setup

```bash
git clone <this-repo> StrixBridge
cd StrixBridge
python3 -m venv venv
source venv/bin/activate
pip install fastapi uvicorn httpx pydantic pyyaml
```

### 2. Get Free API Keys (no credit card)

| Provider | Free Limit | Get Key |
|----------|-----------|---------|
| **Claude Code** | Unlimited (Pro/Max) | `npm install -g @anthropic-ai/claude-code` |
| **Gemini CLI** | 1000 req/day | `npm install -g @google-gemini/gemini-cli` (or `apt install gemini-cli`) |
| Google AI Studio | 250 req/day | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |
| Groq | 1000 req/day | [console.groq.com/keys](https://console.groq.com/keys) |
| OpenRouter | 200 req/day | [openrouter.ai/keys](https://openrouter.ai/keys) |
| Mistral | 1B tokens/month | [console.mistral.ai/api-keys](https://console.mistral.ai/api-keys) |

### 3. Configure `config.yaml`

Enable your providers and paste API keys:

```yaml
strategy: "rotate"  # Distributes across ALL enabled providers

providers:
  claude_code:
    enabled: true          # ← Uses your Claude subscription
    command: "claude"

  gemini_cli:
    enabled: true          # ← Uses your Google account (1000/day)
    command: "gemini-cli"
    args: ["--output-format", "json"]

  groq:
    enabled: true
    api_key: "gsk_..."     # ← Your free key
```

### 4. Run

```bash
# Terminal 1 — Start the bridge
source venv/bin/activate
python -m strixbridge

# Terminal 2 — Run Strix through the bridge
source setup_env.sh
strix --target ./your-app
```

## Supported Providers

### Subscription Credits (best quality)
- **Claude Code CLI** — Uses `claude -p` pipe mode. Unlimited within your Pro/Max plan.
- **Gemini CLI** — Uses Google account. 1000 req/day.

### Free API Keys (no account cost)
- **Google AI Studio** — Gemini 2.0 Flash. 250/day.
- **Groq** — Llama 3.3 70B. 1000/day. Fastest inference.
- **OpenRouter** — Many free models. 200/day.
- **Mistral** — 1B tokens/month.

### Local (fully offline)
- **Ollama** — Run any open-source model locally. Unlimited.

## Routing Strategies

| Strategy | Behavior |
|----------|----------|
| `rotate` | Round-robin across all providers **(recommended)** |
| `fallback` | Try first, fall back on error |
| `random` | Random pick each request |

## Monitoring

```bash
# Check provider health and usage
curl http://localhost:8000/status | python3 -m json.tool

# Or
python -m strixbridge --status
```

## Project Structure

```
StrixBridge/
├── config.yaml              ← Your API keys & provider settings
├── setup_env.sh             ← Source this to configure Strix env vars
├── README.md
└── strixbridge/
    ├── __main__.py          ← CLI (python -m strixbridge)
    ├── server.py            ← FastAPI proxy (/v1/chat/completions)
    └── providers.py         ← Multi-provider rotation & failover
```

## License

MIT
