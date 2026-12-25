#!/bin/bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 https://espkm.tailnet.ts.net:8443" >&2
    exit 1
fi

url=$1
repo=$(cd "$(dirname "$0")/.." && pwd)
dest="$HOME/.local/share/espkm/espkm-state-agent.py"
plist="$HOME/Library/LaunchAgents/com.espkm.state-agent.plist"

install -d -m 0700 "$HOME/.local/share/espkm" "$HOME/Library/LaunchAgents"
install -m 0755 "$repo/mac/espkm-state-agent.py" "$dest"

cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.espkm.state-agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>${dest}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>ESPKM_AGENT_URL</key>
    <string>${url}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
</dict>
</plist>
PLIST

launchctl bootout "gui/$(id -u)/com.espkm.state-agent" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$plist"
echo "Installed and started com.espkm.state-agent -> $url"
