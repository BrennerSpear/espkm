# ESPKM

Passkey-gated USB HID hardware unlocker and isolated absolute pointer for headless Macs, running natively on a **Seeed Studio XIAO ESP32S3** with built-in Wi-Fi, native Tailscale (MicroLink), and Let's Encrypt HTTPS.

**Upgrading an existing board?** The first flash of the renamed firmware requires a [one-time runtime NVS erase and passkey re-enrollment](esp32/README.md#one-time-upgrade-to-espkm).

## Repository Layout

- `esp32/` — ESP-IDF v5.5.7 firmware, WebAuthn PRF verification, encrypted NVS vault, TinyUSB composite Boot Keyboard + Absolute Pointer, embedded phone UI, provisioning tools, and QEMU/host tests. See [`esp32/README.md`](esp32/README.md) and [`esp32/BRINGUP_SMOKE_TEST.md`](esp32/BRINGUP_SMOKE_TEST.md).
- `case-esp32/` — 48 mm rounded 12-sided Dodeca 3D-printable enclosure for the Seeed XIAO ESP32S3, parametric CAD scripts, mesh/STEP verification, and STL exports. See [`case-esp32/README.md`](case-esp32/README.md).
- `mac/` — Optional macOS LaunchAgent (`espkm-state-agent.py`) that reports live screen-lock state (`locked` / `unlocked`) to `:8443/state` so ESPKM refuses to type passwords into an already-unlocked desktop.
- `docs/esp32-pipeline.md` & `scripts/esp32-gate.sh` — Verification contract and automated gate runner.

## Mac state agent

Place the agent token at `~/.config/espkm/agent-token` with mode `0600`. Unload the previous reporter before installing `com.espkm.state-agent`. Run `mac/install-mac-state-agent.sh https://espkm.tailnet.ts.net:8443` with your actual HTTPS hostname. The installer sets `ESPKM_AGENT_URL` and installs `~/.local/share/espkm/espkm-state-agent.py`. Set `ESPKM_AGENT_TOKEN_FILE` in the agent environment to override the token path.

## License

MIT — see [`LICENSE`](LICENSE).
