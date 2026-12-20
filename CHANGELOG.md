# Changelog

## 1.0.0-rc.1 — first community preview

- Watch 3D editor process names, free VRAM or both. Add an executable for the current host session without editing configuration.
- Probe NVIDIA SMI, AMD SMI, ROCm SMI and Linux DRM in order. Fall back to process detection in auto mode.
- Defer eviction during observed requests. Require a single resident, stable idle slots and empty processing and deferred queues before requesting an unload.
- Add a read-only diagnostic, local controls and cooldown. Start with monitoring disabled.

### Before a stable release

Replace the private Hermes runtime resolver with a supported API. Qualify real streaming, eviction and reload on dedicated Windows and Linux systems with NVIDIA and AMD hardware. Complete independent review. Catalog admission is a separate maintainer decision.
