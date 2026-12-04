#!/bin/sh
# Install SYNPS on macOS or Linux: in this folder, run: sh install.sh
set -eu

here=$(cd "$(dirname "$0")" && pwd)

if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv (it also downloads Python for SYNPS)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$PATH"
fi

echo "Installing SYNPS..."
uv tool install --force "$here"

bin=$(uv tool dir --bin)
case ":$PATH:" in
    *":$bin:"*) ;;
    *) uv tool update-shell ;;
esac

echo ""
echo "SYNPS is installed. Next:"
echo "  1. Open a new terminal."
echo "  2. Go to your project folder, for example: cd ~/my-project"
echo "  3. Run: synps start"
echo "  4. Commit the files it lists."
