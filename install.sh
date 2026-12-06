#!/usr/bin/env bash
# Create a venv with textual and link `clab-term` into ~/.local/bin
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
python3 -m venv "${here}/.venv"
"${here}/.venv/bin/pip" install -q --upgrade pip textual
mkdir -p "${HOME}/.local/bin"
cat > "${HOME}/.local/bin/clab-term" <<EOF
#!/usr/bin/env bash
exec "${here}/.venv/bin/python" "${here}/clab_term.py" "\$@"
EOF
chmod +x "${HOME}/.local/bin/clab-term"
echo "installed: ${HOME}/.local/bin/clab-term"
