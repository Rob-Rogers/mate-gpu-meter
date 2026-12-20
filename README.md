# GPU Load, VRAM and Power Meter for MATE

A MATE panel applet showing GPU load, VRAM and power/TDP for every
graphics card at once, because the system monitor applet does not
cover GPUs and opening nvtop to answer "is the card busy?" is silly.

![The applet on a MATE panel: Intel Arc and AMD WX side by side](panel-screenshot.png)

Per card on the panel (all configurable): label, load bar, VRAM bar,
text numbers (load %, watts, VRAM used/total), optional temperature
and load-history graph. Hover for the full tooltip including power
cap/TDP. Left-click for the menu.

## Preferences

Sensors-applet style, three tabs:

- **Cards** - enable/disable each card, move cards up/down to set
  panel placement order, per card choose what shows (GPU load,
  VRAM, power draw, temperature, text numbers, history graph),
  and use **Edit name...** (right side, below the Show on panel
  list) to set a custom panel name; blank restores automatic.
- **General** - update interval, card labels, smoothing.
- **Device info** - name, PCI address, vendor:device, driver, VRAM
  total, TDP/cap (and PL2 on Intel where reported).

Settings: `~/.config/mate-gpu-meter/config.json`, keyed by PCI
address so they survive card numbering changes.

Default size fits a default 24 px mate-panel with no resize:
two cards at default settings are about 220 x 24 px. The applet
reads the panel size (and orientation) from the panel and follows
`change-size` / `change-orient` live, so resizing the panel taller
just gives the meters more room.

## Look

MATE design language, not a custom skin: panel background, text,
font and borders all come from the active GTK theme, so it follows
TraditionalOk, Menta, BlackMATE or whatever is running. Meters are
battstat-style segmented bars in sunken multiload-style frames,
coloured from the Tango palette the stock applets use (chameleon
green, butter yellow, orange, scarlet for load; sky blue for VRAM,
like the multiload memory graph). Preferences are a traditional
GTK notebook dialog with theme icons. Ships its own hicolor icon
(`mate-gpu-meter.svg`, Tango aluminium chip with meter bars).

## How it reads the cards

GTK 3 (what mate-desktop uses) + MatePanelApplet 4.0 bindings.
No vendor tools, no root, nothing to install beyond the bindings:

- **AMD (amdgpu):** sysfs `gpu_busy_percent`, `mem_info_vram_*`,
  hwmon power/temp. Power cap from `power1_cap`.
- **Intel (xe):** load from GT `idle_residency_ms` deltas (global,
  so other users' work counts), VRAM total from tile
  `physical_vram_size_bytes`, VRAM used from DRM fdinfo, power from
  hwmon energy deltas, TDP from `power1_max` (PL1; PL2 shown too).
- **Intel (i915) / other DRM drivers:** rc6 residency or fdinfo
  engine time, fdinfo resident memory.

Honest limits:

- fdinfo is same-uid only, so Intel VRAM used is labelled
  "(your processes)" in the tooltip. Load is not affected.
- A runtime-suspended card is shown asleep and is deliberately not
  read: reading `gpu_busy_percent`/hwmon wakes a suspended amdgpu
  card and restarts its autosuspend timer, so a naive 1 Hz meter
  keeps a headless card awake (~20 W) forever.

## Compatibility and known limitations

Tested live 2026-12-19 on COLUMBIA (Intel Arc A750 on xe +
AMD Radeon PRO WX 9100 on amdgpu, system install, Rob approved
the panel result) and at sampler level on Odyssey, a hybrid
laptop (AMD Lexa PRO / Radeon 540-550 class, 4 GiB, 25 W cap +
Intel UHD 620 on i915 with no hwmon).  A metric a card never
reports is not drawn at all - no bar, no "--W", no "?/?" - rather
than taking panel width; once a card has reported a metric its
slot stays, so a gapped sample does not shuffle the panel.
Unit tests (15) cover these setups with fake sysfs trees:

- AMD discrete (amdgpu): load, VRAM, power, cap, temperature.
- Intel discrete (xe): load from GT idle residency, VRAM used from
  DRM fdinfo (your processes only, labelled as such), power from
  whichever hwmon channel exists (card or package).
- Intel integrated (i915/xe): load from rc6/idle residency; VRAM
  is shared system memory and usually unreported, so no VRAM bar
  or watts are drawn for it.
- NVIDIA, both drivers: proprietary (including the open kernel
  modules) via NVML, dlopened if libnvidia-ml.so.1 is present -
  load, VRAM, power/TDP, temperature, no nvidia-smi shell-out and
  no package dependency.  Open-source nouveau has no NVML, so it
  uses hwmon temperature/power where the card exposes them plus
  DRM fdinfo engine time for load and resident VRAM (your
  processes); readings nouveau does not expose are not drawn.
- AMD APUs: hwmon power is whole-socket power (CPU+GPU), as the
  driver reports it.
- Sleeping cards (runtime-suspended) are shown dimmed and are
  deliberately not read, so the meter never keeps a card awake.
- On battery the applet samples 5x less often by default
  (Preferences, General), detected from sysfs power_supply.
- Hotplugged cards (eGPU, driver reload) are picked up within
  about 30 seconds; cards are keyed by PCI address, so cardN
  renumbering does not lose preferences.
- Any MATE panel size/orientation and any GTK theme: colours,
  font and background come from the theme; drawing scales with
  panel height.  Per-user config in
  ~/.config/mate-gpu-meter/config.json; no root at runtime.

## Install

Debian bindings first if missing:
`apt install python3-gi gir1.2-gtk-3.0 gir1.2-matepanelapplet-4.0`

```
./install.sh --user     # ~/.local, no root
./install.sh --system   # as root; definitions in /usr/share
```

Then restart the panel as printed, right-click panel,
Add to Panel, GPU Load, VRAM and Power Meter.

Try it without registering first:
`./mate_gpu_meter_applet.py --window`
(`--preferences` opens straight into preferences.)

Sampler alone, also usable as a busy-check for scripts:
`./gpu_meter.py`, `./gpu_meter.py --json`,
`./gpu_meter.py --busy amd` (exit 0 busy / 1 idle / 2 no such card).

## Tests

`python3 -m unittest discover -s tests -v` - 21 tests, fake
sysfs/proc shaped like COLUMBIA (Arc A750 xe channel-2 power only,
WX 9100 power1_input with 170 W cap) and Odyssey-class hybrid
setups, including the suspended-card and hostile-config cases.

## Debian

Target: Debian **main** (not contrib - every dependency is already
in main), package name `mate-gpu-meter-applet`, after full testing
on real hardware.  Packaging skeleton lives in `debian/`; the plan,
gates and submission route are in `DEBIAN-PACKAGING.md`.

## License

Copyright (C) 2026 Rob Rogers <rob@ontariohighspeed.ca>.  Licensed under the GNU Lesser
General Public License, version 2.1 or (at your option) any later
version (LGPL-2.1-or-later).  Full text in `LICENSE`.

## No warranty

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
Lesser General Public License for more details.  You use it at
your own risk: the author accepts no liability for any damage
arising from its use, including hardware, data or battery life.
