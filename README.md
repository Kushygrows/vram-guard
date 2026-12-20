![VRAM Guard by Kushy — a winged stone guardian framed by a red sun and GPU circuits](assets/vram-guard.jpg)

# VRAM Guard

**Make room for your 3D editor without shutting down your local AI server.**

[Download RC1](https://github.com/Kushygrows/vram-guard/releases/tag/v1.0.0-rc.1) · [Setup](#install-from-source) · [Commands](#commands) · [Hardware testing](CONTRIBUTING.md#hardware-reports) · [Security](SECURITY.md)

Start Blender while Hermes is writing a local reply. VRAM Guard waits for the reply to finish, checks that the model is idle and asks **Hermes Local Models** to release its weights from memory. Close Blender and your next local prompt can load the model again. The model files stay on disk.

| When | What the guard does |
| --- | --- |
| Unreal, Unity, Godot, s&box or Blender opens | Watches the configured executable names. Add yours with `/vram-guard add MyEditor.exe`. |
| Free VRAM falls below the threshold | Checks for an idle model even without an editor in `auto` mode. Choose `process_only` for editor launches alone. |
| A request is running or queued | Defers the unload. Unclear ownership or missing runtime telemetry also stops it. |
| The model is idle and the trigger persists | Rechecks the trigger and requests one unload. It never kills a process or sends a warm-up prompt. |

> [!IMPORTANT]
> **1.0.0-rc.1 · Community preview · Off by default.** For a trusted, single-user Hermes-managed llama.cpp router only. Not an official Marketplace listing. One private Hermes API is still required. Do not use this release on a shared router: the final idle check and unload are separate operations. See [safety boundaries](#unload-protocol-and-safety-boundaries).

This is not a GPU reservation. New inference can reload weights even while an editor is open. If the trigger persists, the guard may request another idle unload after the cooldown. Reloading adds latency. Ollama, LM Studio and independently launched servers are outside this plugin's scope.

## What has been tested

| Area | Evidence for this preview |
| --- | --- |
| Windows, NVIDIA | Native `nvidia-smi` reading; isolated Hermes 1.0.7 plugin registration, command dispatch and teardown. |
| Busy, idle and next request | Automated checks with a disposable loopback router and simulated model state. No measurement of actual VRAM reclaimed yet. |
| AMD and Linux | AMD SMI, ROCm SMI and Linux DRM data fixtures. Native driver and Linux testing still needed. |
| Real model unload and reload | Not yet qualified. [Report a hardware test](CONTRIBUTING.md#hardware-reports) from a dedicated test setup. |

## Install from source

Requires Hermes Agent **1.0.7 or newer** with the managed Local Models router, `psutil` (included with the desktop distribution), and a local Hermes session. GPU utilities are optional. No extra daemon, Python package installation or administrator rights are needed for the standard Hermes distribution.

Download **`vram-guard-1.0.0-rc.1.zip`** and **`SHA256SUMS.txt`** from the [prerelease](https://github.com/Kushygrows/vram-guard/releases/tag/v1.0.0-rc.1). Use the named ZIP, not GitHub's automatic source archives. Run `sha256sum -c SHA256SUMS.txt` on Linux, or compare `(Get-FileHash .\vram-guard-1.0.0-rc.1.zip -Algorithm SHA256).Hash` with the checksum on Windows. Stop if they differ.

1. Extract the verified ZIP outside the plugin directory. In the directory containing `vram-guard/`, run `hermes plugins validate ./vram-guard --json`. Read the warnings before installing.
2. Copy the **single** `vram-guard` folder into the intended profile's `plugins` folder. The final path must be `<HERMES_HOME>/plugins/vram-guard/plugin.yaml`. Use the active Hermes home, not a project directory or an additional nested `vram-guard` folder. Do not overwrite another install.
3. When ready to register the plugin, run `hermes plugins enable vram-guard --no-allow-tool-override`. Restart the Hermes host if it does not reload automatically. The monitor itself defaults to **off**.
4. In a trusted local chat, run `/vram-guard doctor`. Check the sensor, process matches and managed router. Use `/vram-guard on` for this host session. To start monitoring on future launches, set the plugin's `enabled` setting to `true` in Hermes and reload.

**Compatibility notice:** the validator warns about one non-public Hermes import, `hermes_cli.local_runtime.endpoint.managed_root`. This is the version-sensitive ownership check, isolated in `runtime.py`. If unavailable, monitoring cannot unload a model. The guard does not read credentials from files, guess a port, start a server, or fall back to an unverified endpoint. Catalog approval is not implied.

## Commands

| Local command | Effect |
|---|---|
| `/vram-guard status` | Show on/off, policy, last sample and matches, reason for waiting, last unload outcome and cooldown. |
| `/vram-guard doctor` | Refresh detection and inspect router readiness. Read-only even when off; never requests an unload. |
| `/vram-guard on` | Start or resume the poller. Repeating this does not create another worker. |
| `/vram-guard off` | Disarm immediately and invalidate any pending idle decision. Cannot recall a POST already sent. |
| `/vram-guard add Godot_v4.5-stable_win64.exe` | Add an exact executable name. Spaces in the basename are allowed; do not quote it. |

Changes made by commands are **in memory** for this plugin registration, shared across its local sessions. They do not write `config.yaml`. Reload resets them to saved settings. Only Hermes `cli`, `tui`, `desktop` and `local` surfaces are accepted. Messaging adapters and unidentified callers are refused. Use only on a trusted, single-user host; a surface label is not a separate authentication system.

## Configuration

The settings below are the defaults. The example shows the namespace, not a replacement for the rest of your configuration. Use the Hermes plugin settings UI or `hermes config set plugins.entries.vram-guard.settings.enabled true` for persistent activation. Settings are read once at registration.

```yaml
plugins:
  entries:
    vram-guard:
      settings:
        enabled: false
        mode: auto
        vram_free_threshold_mb: 2048
        cooldown_minutes: 5
        check_interval_seconds: 10
        notify: true
        processes:
          - UnrealEditor.exe
          - Unity.exe
          - Godot.exe
          - sbox-dev.exe
          - blender.exe
```

- `auto`: a watched process **or** free VRAM below the threshold triggers an idle check. No working sensor? Continue in process-only mode. A low threshold can still trigger after the editor exits if memory remains scarce.
- `process_only`: skip GPU probes during monitoring. Only matching editor names count. Doctor can still test GPU support.
- `vram_only`: ignore processes. Missing, failed or invalid telemetry suspends eviction rather than silently changing this explicit policy.
- `vram_free_threshold_mb`: integer 0–1048576, measured in **MiB**. Strictly less than; 0 disables the pressure signal. Choose a value below normal idle free memory with your model loaded, or select `process_only` to avoid repeated cold starts.
- `cooldown_minutes`: integer 0–1440. Minimum time between POST attempts, including uncertain transport outcomes. It is not an inference lock or a timer that starts a model.
- `check_interval_seconds`: integer 1–3600. Time between completed checks; the first check begins on activation. Two matching idle observations must span at least one interval. Tool timeouts and busy requests can extend that delay.
- `notify`: boolean. Emit state changes to the local Hermes INFO log. Warnings and errors remain enabled. No remote push service. `status` works even if INFO is filtered out.
- `processes`: 1–128 names, each 1–127 ASCII characters. Start with a letter, digit or underscore. Subsequent characters may also include spaces, `+`, `.`, `-`; no paths, globbing, trailing dots/spaces, or `..`. Matching is by basename, ignoring case and one `.exe` suffix on both systems. Add versioned Godot names explicitly. A configured list replaces the defaults.

Use real YAML booleans and integers. Invalid recognized settings leave the monitor off; correct them and reload. Do not run multiple guards against a shared router. The managed runtime can be shared between profiles, so an eviction can also make another profile's next request cold.

## Detection and platform support

At startup in `auto` or `vram_only`, select the first backend that returns valid readings. An installed but broken utility does not count. A failed reading tries the alternatives; the priority order is retried periodically or immediately by `doctor`.

| Priority | Source | Platforms / input |
|---|---|---|
| 1 | `nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits` | NVIDIA on Windows or Linux; MiB |
| 2 | `amd-smi metric --mem-usage --json` | AMD SMI where supported; numeric or unit-bearing `mem_usage` |
| 3 | `rocm-smi --showmeminfo vram --json` | ROCm installations, typically Linux; bytes |
| 4 | `/sys/class/drm/card*/device/mem_info_vram_{total,used}` | Linux DRM drivers exposing dedicated VRAM counters; bytes |
| 5 | Process detection | Windows and Linux, no GPU utility required |

Only the first usable backend is consulted for pressure. Within it the **least free** reported GPU is used, not a sum. On a mixed-vendor machine this may not be the GPU serving the model. Use process-only mode if that policy does not fit. AMD driver packages, especially on Windows, may not ship a supported CLI. The guard never fabricates readings or substitutes system RAM for VRAM.

Tools are sought in system-managed directories only. Windows: System32, NVIDIA Corporation/NVSMI and selected AMD SMI/ROCm directories under Program Files. Linux: `/usr/bin`, `/usr/local/bin`, `/opt/rocm/bin` with root-owned, non-group/world-writable targets and directory checks. Arbitrary PATH entries, shell aliases, scripts in a project and user-provided tool paths are not searched. If a utility is unavailable, fix the vendor installation separately or use process detection. Process visibility is limited by OS permissions and namespaces; a Linux container may not see a Windows editor.

## Unload protocol and safety boundaries

1. A single worker polls while enabled. Five request hooks track local main and auxiliary starts, completions and errors by request ID. A start invalidates earlier idle evidence. A missing completion is not timed out into permission to evict.
2. Only Hermes's ownership-checked, authenticated `http://127.0.0.1:<port>` router is eligible. `GET /models` must show exactly one resident (`loaded` or `ready`) and no ambiguous or transitional state. Multiple residents are deliberately left alone.
3. `GET /slots?model=…&autoload=false` must show a nonempty set of explicitly idle slots. `GET /metrics?model=…&autoload=false` must report zero processing **and** deferred requests. If available, prompt and generation counters must remain stable. Missing metrics, malformed responses, unsafe model IDs, ownership changes and transport errors are not treated as idle.
4. After the quiet interval, recheck pressure, residency and telemetry. Check editor presence again when that is the trigger. Serialize `POST /models/unload` with observed request starts and the off switch. Send only `{"model":"<resident-id>"}`. A successful acknowledgment is **pending**, not proof of freed memory; re-read the inventory. `unloaded` means the router reported that state, not that a specific number of MiB was reclaimed.
5. Once pressure clears, normal on-demand reload requires no action from this plugin. It never sends `/models/load`, kills a process, changes the selected provider, switches models, or edits presets.

The underlying router has no atomic compare-and-unload operation. The final check and POST are separate operations. Another client or a second Hermes host could start work between them. For a hard no-interruption guarantee, leave the guard off on shared or externally driven routers. A missing request ID can conservatively hold eviction until plugin reload; use `doctor` before restarting. Never disable safety telemetry to force an unload.

### Security and privacy

- No internet requests, DNS endpoint discovery, proxy forwarding, redirects, telemetry uploads or update checks. The only plugin HTTP traffic is direct authenticated IPv4 loopback to the owned router. If your policy prohibits even loopback sockets, do not activate this plugin or call `doctor`.
- No credential files opened by the plugin, no configurable network destination, no logged tokens, prompts, model IDs, command lines or raw tool output. The observer hooks ignore request and response bodies. Matching names in local status come from the configured watch list.
- The only subprocesses started are the three fixed GPU utilities above, with fixed argument lists, no shell, a minimal environment and four-second timeouts. No elevation, driver changes or installation of tools. Vendor programs and administrator-managed directories must be trusted.
- Local polling stops on plugin unload. To undo, run `/vram-guard off`, then `hermes plugins disable vram-guard` and restart the host if necessary. No model files or settings need restoring. A model already unloaded is available on the next normal request.

## Verification for contributors

From the unpacked plugin root in a Python environment with `psutil` and PyYAML:

```text
python -B -m unittest discover -s tests -v
hermes plugins validate . --json
```

The suite uses synthetic process and GPU cases and a short-lived HTTP server bound to an ephemeral **127.0.0.1** port. It does not use a live model or enable a plugin in a profile. Hardware and end-to-end qualification are separate: test each target driver, a long streaming reply overlapping editor launch, an idle unload, and the next prompt after editor exit in an isolated profile before production use.

## Project

Created by [Kushy](https://github.com/Kushygrows). [Release history](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md)

[MIT](LICENSE) covers the software. The guardian, wordmark and related artwork have [separate terms](assets/NOTICE.md). This community project is not endorsed by Nous Research or hardware vendors.
