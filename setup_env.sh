#!/bin/bash
# StrixBridge — Quick setup helper
# Sources the venv and sets environment variables to point Strix at the bridge.
#
# Usage: source setup_env.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BRIDGE_PORT="${STRIXBRIDGE_PORT:-8000}"

echo ""
echo "  ╔══════════════════════════════════════════════╗"
echo "  ║         StrixBridge Environment Setup        ║"
echo "  ╚══════════════════════════════════════════════╝"
echo ""

# Activate venv
if [ -f "$SCRIPT_DIR/venv/bin/activate" ]; then
    source "$SCRIPT_DIR/venv/bin/activate"
    echo "  ✓ Virtual environment activated"
else
    echo "  ✗ Virtual environment not found."
    echo "    Run: python3 -m venv venv && source venv/bin/activate && pip install fastapi uvicorn httpx pydantic pyyaml"
    return 1 2>/dev/null || exit 1
fi

# Set Strix env vars to point at StrixBridge proxy
export LLM_API_BASE="http://localhost:${BRIDGE_PORT}/v1"
export LLM_API_KEY="strixbridge"
export STRIX_LLM="openai/strixbridge"

# Auto-detect Strix and add to PATH if found
STRIX_PATH=$(command -v strix 2>/dev/null)
if [ -z "$STRIX_PATH" ]; then
    # Check common install locations
    if [ -f "$HOME/.strix/bin/strix" ]; then
        export PATH="$HOME/.strix/bin:$PATH"
        echo "  ✓ Strix found at ~/.strix/bin/strix"
    elif [ -f "$SCRIPT_DIR/venv/bin/strix" ]; then
        echo "  ✓ Strix found in venv"
    else
        echo "  ⚠ Strix not found in PATH. Install with: curl -sSL https://strix.ai/install | bash"
    fi
else
    echo "  ✓ Strix found at $STRIX_PATH"
fi

# Auto-detect Claude Code
CLAUDE_PATH=$(command -v claude 2>/dev/null)
if [ -n "$CLAUDE_PATH" ]; then
    echo "  ✓ Claude Code found at $CLAUDE_PATH"
else
    echo "  ℹ Claude Code not in PATH (optional — enable in config.yaml if installed)"
fi

echo ""
echo "  ✓ Environment variables set:"
echo "      LLM_API_BASE = $LLM_API_BASE"
echo "      LLM_API_KEY  = strixbridge"
echo "      STRIX_LLM    = openai/strixbridge"
echo ""
echo "  Next steps:"
echo "    1. Start the bridge (if not running):"
echo "       python -m strixbridge"
echo ""
echo "    2. Run Strix (in this or another terminal):"
echo "       strix --target ./your-app"
echo ""
