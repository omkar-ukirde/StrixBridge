#!/usr/bin/env python3
"""
StrixBridge — Run Strix for free.

Usage:
    # Start the proxy server
    python -m strixbridge

    # Then configure Strix:
    export LLM_API_BASE="http://localhost:8000/v1"
    export LLM_API_KEY="strixbridge"
    export STRIX_LLM="openai/strixbridge"
    strix --target ./your-app
"""

import argparse
import sys

import uvicorn


def main():
    parser = argparse.ArgumentParser(
        description="StrixBridge — Free LLM proxy for Strix",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m strixbridge                    # Start with default config
  python -m strixbridge --port 9000        # Custom port
  python -m strixbridge --config my.yaml   # Custom config file

Free API keys (no credit card needed):
  • Google AI Studio: https://aistudio.google.com/apikey
  • Groq:             https://console.groq.com/keys
  • OpenRouter:        https://openrouter.ai/keys
  • Mistral:           https://console.mistral.ai/api-keys
        """,
    )
    parser.add_argument("--host", default="0.0.0.0", help="Host to bind (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000, help="Port to bind (default: 8000)")
    parser.add_argument("--config", default=None, help="Path to config.yaml")
    parser.add_argument("--reload", action="store_true", help="Auto-reload on code changes (dev mode)")
    parser.add_argument("--status", action="store_true", help="Show provider status and exit")

    args = parser.parse_args()

    if args.config:
        import os
        os.environ["STRIXBRIDGE_CONFIG"] = args.config

    if args.status:
        _show_status(args)
        return

    print(r"""
  ____  _        _      ____       _     _
 / ___|| |_ _ __(_)_  _| __ ) _ __(_) __| | __ _  ___
 \___ \| __| '__| \ \/ /  _ \| '__| |/ _` |/ _` |/ _ \
  ___) | |_| |  | |>  <| |_) | |  | | (_| | (_| |  __/
 |____/ \__|_|  |_/_/\_\____/|_|  |_|\__,_|\__, |\___|
                                            |___/
    Free LLM proxy for Strix security scanner
    """)

    uvicorn.run(
        "strixbridge.server:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )


def _show_status(args):
    """Show provider status."""
    import httpx
    try:
        r = httpx.get(f"http://localhost:{args.port}/status", timeout=5)
        data = r.json()
        print(f"\nStrixBridge Status (uptime: {data['uptime_seconds']:.0f}s)")
        print(f"Strategy: {data['strategy']}\n")
        for p in data["providers"]:
            avail = "✓" if p["available"] else "✗"
            limit = p["daily_limit"]
            used = p["requests_today"]
            print(f"  {avail} {p['name']:20s} │ {p['model']:30s} │ {used}/{limit} today │ {p['total_requests']} total")
            if p["last_error"]:
                print(f"    └─ Last error: {p['last_error'][:80]}")
        print()
    except Exception as e:
        print(f"Cannot connect to StrixBridge on port {args.port}: {e}")
        print("Is the server running?")
        sys.exit(1)


if __name__ == "__main__":
    main()
