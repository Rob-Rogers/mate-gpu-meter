# Changelog

## 0.1.1 - 2026-12-19

- NVIDIA proprietary-driver support via NVML (dlopened, optional):
  load, VRAM, power/TDP, temperature.  nouveau degrades gracefully.
- Battery-aware slowdown: sample 5x less often on battery.
- Explicit no-warranty statement in README.

## 0.1.0 - 2026-12-19

Initial release.

- MATE panel applet showing GPU load, VRAM and power/TDP for every
  graphics card at once, with segmented load/VRAM bars and text
  numbers (current watts over cap).
- AMD (amdgpu), Intel (xe/i915) and generic DRM/fdinfo sampling;
  no vendor tools, no privileges at runtime.
- Runtime-suspended cards are shown asleep and never woken by
  sensor reads; metrics a card does not report are not drawn.
- Sensors-applet style preferences: enable/disable and reorder
  cards, per-card metric toggles, custom panel names, update
  interval, device info.
- Standalone `mate-gpu-meter` sampler CLI with `--json`, `--watch`,
  `--busy` and `--debug`.
- Debian packaging for `mate-gpu-meter-applet` (main).
