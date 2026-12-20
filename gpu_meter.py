#!/usr/bin/env python3
# mate-gpu-meter - GPU load, VRAM and power meter for the MATE panel
# Copyright (C) 2026 Rob Rogers
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU Lesser General Public
# License as published by the Free Software Foundation; either
# version 2.1 of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
# Lesser General Public License for more details.
#
# You should have received a copy of the GNU Lesser General Public
# License along with this program.  If not, see
# <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: LGPL-2.1-or-later

"""GPU load / VRAM / power sampler for the MATE GPU meter applet.

No GTK in here on purpose: the sampler is testable on its own and the
applet is a thin GTK3 shell around it.

Sources, all unprivileged, no vendor tools (no nvtop, no rocm-smi,
no intel_gpu_top):
  AMD (amdgpu)   sysfs gpu_busy_percent, mem_info_vram_*, hwmon power/temp
  Intel (xe)     GT idle_residency_ms deltas for load, tile
                 physical_vram_size_bytes for total VRAM, DRM fdinfo
                 resident VRAM for used VRAM, hwmon power/temp
  Intel (i915)   rc6_residency_ms deltas, lmem_total_bytes, fdinfo
  NVIDIA         NVML (libnvidia-ml.so.1, loaded with ctypes if the
                 proprietary driver provides it; no nvidia-smi shell-out,
                 no hard dependency).  nouveau has no NVML and falls
                 back to fdinfo/hwmon like anything else.
  anything else  DRM fdinfo engine time + resident memory (nouveau etc.)

A runtime-suspended card is reported asleep and is NOT read further:
reading gpu_busy_percent/hwmon wakes a suspended amdgpu card and
restarts its autosuspend timer, so a 1 Hz meter would keep a headless
card awake around the clock.  power/runtime_status is a PCI-core file;
reading it does not touch the card.

fdinfo note: /proc/<pid>/fdinfo is only readable for processes of the
same uid (or root), so fdinfo-derived VRAM is "your processes" VRAM.
Load for Intel comes from the global idle counter instead, so work
running as another user still shows up in the load bar.
"""

import argparse
import glob
import json
import os
import re
import sys
import time

VENDOR_NAMES = {
    "0x1002": "AMD",
    "0x8086": "Intel",
    "0x10de": "NVIDIA",
}

# Short panel labels for cards we know by PCI device id.  Anything else
# falls back to a vendor initial, numbered if a vendor repeats.
KNOWN_LABELS = {
    ("0x1002", "0x6861"): "WX",    # Radeon PRO WX 9100
    ("0x1002", "0x6860"): "MI25",  # Radeon Instinct MI25
    ("0x8086", "0x56a1"): "Arc",   # Arc A750
    ("0x8086", "0x56a0"): "Arc",   # Arc A770
}

# VRAM totals for cards whose driver no longer exposes them in sysfs
# (xe removed physical_vram_size_bytes; the size is query-ioctl only).
# Exact device ids only, and only where the model has one size.
KNOWN_VRAM_BYTES = {
    ("0x8086", "0x56a1"): 8 << 30,    # Arc A750, always 8 GiB
    ("0x1002", "0x6861"): 16 << 30,   # Radeon PRO WX 9100, 16 GiB
}

PCI_IDS_PATHS = ("/usr/share/hwdata/pci.ids", "/usr/share/misc/pci.ids")


def on_battery(root="/sys/class/power_supply"):
    """True if a battery is discharging and no AC adapter is online.

    Plain sysfs, no UPower/D-Bus dependency.  Desktops (no battery)
    and unreadable entries report False, so the applet only ever
    slows down when it is sure the machine is on battery.
    """
    try:
        names = os.listdir(root)
    except OSError:
        return False
    discharging = False
    for name in names:
        base = os.path.join(root, name)
        kind = (_read(os.path.join(base, "type")) or "").strip()
        if kind == "Mains":
            if (_read(os.path.join(base, "online")) or "").strip() == "1":
                return False
        elif kind == "Battery":
            status = (_read(os.path.join(base, "status")) or "").strip()
            if status == "Discharging":
                discharging = True
    return discharging


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def _read_int(path):
    raw = _read(path)
    if raw is None:
        return None
    try:
        return int(raw.split()[0], 0)
    except (ValueError, IndexError):
        return None


def _clamp_pct(value):
    if value is None:
        return None
    return max(0.0, min(100.0, float(value)))


class Nvml:
    """Minimal NVML reader for NVIDIA proprietary-driver cards.

    The library is dlopened lazily and every call is optional: if
    libnvidia-ml.so.1 is absent (nouveau, no NVIDIA card) or a call
    fails, the card simply reports what sysfs/fdinfo gave, which
    for NVIDIA is usually nothing, and those parts are not drawn.
    No nvidia-smi subprocess, no root, no package dependency.
    """

    _lib = None
    _lib_tried = False

    def __init__(self, pci_address):
        self.pci_address = pci_address
        self._handle = None

    @classmethod
    def _load(cls):
        if cls._lib_tried:
            return cls._lib
        cls._lib_tried = True
        try:
            import ctypes
            lib = ctypes.CDLL("libnvidia-ml.so.1")
            if lib.nvmlInit_v2() != 0:
                return None
            cls._lib = lib
        except (OSError, AttributeError):
            cls._lib = None
        return cls._lib

    def _device(self):
        if self._handle is not None:
            return self._handle
        lib = self._load()
        if lib is None:
            return None
        import ctypes
        handle = ctypes.c_void_p()
        # NVML wants e.g. "0000:01:00.0"; our PCI address is that.
        rc = lib.nvmlDeviceGetHandleByPciBusId_v2(
            self.pci_address.encode(), ctypes.byref(handle))
        if rc != 0:
            return None
        self._handle = handle
        return handle

    def sample(self):
        """Dict of readings, keys present only when NVML answered."""
        lib = self._load()
        handle = self._device()
        if lib is None or handle is None:
            return {}
        import ctypes
        out = {}

        class Utilization(ctypes.Structure):
            _fields_ = [("gpu", ctypes.c_uint),
                        ("memory", ctypes.c_uint)]

        class Memory(ctypes.Structure):
            _fields_ = [("total", ctypes.c_ulonglong),
                        ("free", ctypes.c_ulonglong),
                        ("used", ctypes.c_ulonglong)]

        util = Utilization()
        if lib.nvmlDeviceGetUtilizationRates(
                handle, ctypes.byref(util)) == 0:
            out["gpu_pct"] = _clamp_pct(util.gpu)
            out["mem_busy_pct"] = _clamp_pct(util.memory)
        mem = Memory()
        if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)) == 0:
            out["vram_used_bytes"] = int(mem.used)
            out["vram_total_bytes"] = int(mem.total)
        milli_watts = ctypes.c_uint()
        if lib.nvmlDeviceGetPowerUsage(
                handle, ctypes.byref(milli_watts)) == 0:
            out["power_w"] = milli_watts.value / 1000.0
        limit = ctypes.c_uint()
        if lib.nvmlDeviceGetPowerManagementLimit(
                handle, ctypes.byref(limit)) == 0 and limit.value:
            out["power_cap_w"] = limit.value / 1000.0
        temp = ctypes.c_uint()
        # Sensor 0 is NVML_TEMPERATURE_GPU.
        if lib.nvmlDeviceGetTemperature(
                handle, 0, ctypes.byref(temp)) == 0:
            out["temp_c"] = float(temp.value)
        return out


class Card:
    """One DRM card.  Identity is the PCI address: cardN numbering can
    shuffle between boots, the PCI address does not."""

    def __init__(self, card_dir):
        self.card_dir = card_dir                    # .../sys/class/drm/card1
        self.card_name = os.path.basename(card_dir)  # card1
        self.device_dir = os.path.join(card_dir, "device")
        real = os.path.realpath(self.device_dir)
        self.pci_address = os.path.basename(real)
        self.vendor_id = (_read(os.path.join(self.device_dir, "vendor")) or "").lower()
        self.device_id = (_read(os.path.join(self.device_dir, "device")) or "").lower()
        driver_link = os.path.join(self.device_dir, "driver")
        self.driver = os.path.basename(os.path.realpath(driver_link)) \
            if os.path.exists(driver_link) else "unknown"
        self.vendor = VENDOR_NAMES.get(self.vendor_id, "GPU")
        self.name = None        # filled by Sampler (pci.ids lookup)
        self.label = None       # short panel label, filled by Sampler
        # delta state
        self._prev_idle = {}        # path -> (idle_ms, wall_s)
        self._prev_energy = None    # (microjoules, wall_s)
        self._prev_engines = None   # (dict engine->ns, wall_s)
        self._last_vram_total = None
        self._last_power_cap_w = None
        self._rated_max_w = None
        self._nvml = None       # lazy Nvml, NVIDIA cards only

    # -- static-ish info -------------------------------------------------
    def runtime_status(self):
        return _read(os.path.join(self.device_dir, "power", "runtime_status"))

    def hwmon_dir(self):
        hits = sorted(glob.glob(os.path.join(self.device_dir, "hwmon", "hwmon*")))
        return hits[0] if hits else None

    def vram_total_bytes(self):
        total = _read_int(os.path.join(self.device_dir, "mem_info_vram_total"))
        if total:
            self._last_vram_total = total
            return total
        # Intel xe: one physical_vram_size_bytes per tile.
        tiles = glob.glob(os.path.join(self.device_dir, "tile*",
                                       "physical_vram_size_bytes"))
        if tiles:
            total = sum(_read_int(p) or 0 for p in tiles)
            if total:
                self._last_vram_total = total
                return total
        # Intel i915 discrete.
        total = _read_int(os.path.join(self.card_dir, "lmem_total_bytes"))
        if total:
            self._last_vram_total = total
            return total
        if self._last_vram_total:
            return self._last_vram_total
        return KNOWN_VRAM_BYTES.get((self.vendor_id, self.device_id))

    def _power_channel(self, hwmon):
        """Hwmon power channel that actually exists: 1, else 2."""
        if not hwmon:
            return 1
        for channel in (1, 2):
            for suffix in ("average", "input", "cap", "max"):
                if os.path.exists(os.path.join(
                        hwmon, "power%d_%s" % (channel, suffix))):
                    return channel
            if os.path.exists(os.path.join(
                    hwmon, "energy%d_input" % channel)):
                return channel
        return 1

    def power_cap_w(self, hwmon):
        """TDP / power cap in watts, best available hwmon file.

        amdgpu: power1_cap is the enforced cap.  xe: power1_max is PL1
        and power1_cap is PL2, so prefer power1_max there.  Either way
        the tooltip shows both when both exist (see sample())."""
        if not hwmon:
            return self._last_power_cap_w
        ch = self._power_channel(hwmon)
        cap = _read_int(os.path.join(hwmon, "power%d_cap" % ch))
        pmax = _read_int(os.path.join(hwmon, "power%d_max" % ch))
        rated = _read_int(os.path.join(hwmon, "power%d_rated_max" % ch))
        self._rated_max_w = rated / 1e6 if rated else None
        chosen = None
        if self.driver == "xe":
            # PL1 first, then PL2, then the rated TDP.  PL1 reads 0
            # when the sustained limit is disabled.
            chosen = pmax or cap or rated
        else:
            chosen = cap or pmax or rated
        if chosen:
            self._last_power_cap_w = chosen / 1e6
        return self._last_power_cap_w

    # -- sampling --------------------------------------------------------
    def sample(self, now, fdinfo):
        """fdinfo: {pci_address: {vram_used_bytes, engines_ns}} or {}."""
        out = {
            "pci_address": self.pci_address,
            "card": self.card_name,
            "name": self.name,
            "label": self.label,
            "vendor": self.vendor,
            "vendor_id": self.vendor_id,
            "device_id": self.device_id,
            "driver": self.driver,
            "asleep": False,
            "gpu_pct": None,
            "mem_busy_pct": None,
            "vram_used_bytes": None,
            "vram_total_bytes": self.vram_total_bytes(),
            "vram_pct": None,
            "vram_partial": False,
            "power_w": None,
            "power_cap_w": self._last_power_cap_w,
            "power_pl2_w": None,
            "power_rated_max_w": self._rated_max_w,
            "temp_c": None,
            "gtt_used_bytes": None,
            "gtt_total_bytes": None,
        }
        if self.runtime_status() == "suspended":
            # Do not touch busy/hwmon files: that wakes the card.
            out["asleep"] = True
            out["gpu_pct"] = 0.0
            return out

        hwmon = self.hwmon_dir()
        out["power_cap_w"] = self.power_cap_w(hwmon)
        out["power_rated_max_w"] = self._rated_max_w
        if hwmon:
            out["power_w"] = self._power_w(hwmon, now)
            pl2 = _read_int(os.path.join(
                hwmon, "power%d_cap" % self._power_channel(hwmon)))
            if self.driver == "xe" and pl2:
                out["power_pl2_w"] = pl2 / 1e6
            out["temp_c"] = self._temp_c(hwmon)

        if self.vendor_id == "0x10de":
            if self._nvml is None:
                self._nvml = Nvml(self.pci_address)
            for key, value in self._nvml.sample().items():
                if value is not None:
                    out[key] = value
            if out["gpu_pct"] is None:
                # nouveau: no NVML, fdinfo is all there is.
                info = fdinfo.get(self.pci_address) or {}
                out["gpu_pct"] = self._fdinfo_engine_pct(info, now)
                if info.get("vram_used_bytes") is not None:
                    out["vram_used_bytes"] = info["vram_used_bytes"]
                    out["vram_partial"] = True
        elif self.driver == "amdgpu":
            out["gpu_pct"] = _clamp_pct(_read_int(
                os.path.join(self.device_dir, "gpu_busy_percent")))
            out["mem_busy_pct"] = _clamp_pct(_read_int(
                os.path.join(self.device_dir, "mem_busy_percent")))
            out["vram_used_bytes"] = _read_int(
                os.path.join(self.device_dir, "mem_info_vram_used"))
            out["gtt_used_bytes"] = _read_int(
                os.path.join(self.device_dir, "mem_info_gtt_used"))
            out["gtt_total_bytes"] = _read_int(
                os.path.join(self.device_dir, "mem_info_gtt_total"))
        else:
            out["gpu_pct"] = self._idle_delta_pct(now)
            info = fdinfo.get(self.pci_address) or {}
            if out["gpu_pct"] is None:
                out["gpu_pct"] = self._fdinfo_engine_pct(info, now)
            if info.get("vram_used_bytes") is not None:
                out["vram_used_bytes"] = info["vram_used_bytes"]
                # Same-uid processes only; say so rather than lie.
                out["vram_partial"] = True

        if out["vram_used_bytes"] is not None and out["vram_total_bytes"]:
            out["vram_pct"] = _clamp_pct(
                100.0 * out["vram_used_bytes"] / out["vram_total_bytes"])
        return out

    def _power_w(self, hwmon, now):
        ch = self._power_channel(hwmon)
        for name in ("power%d_average" % ch, "power%d_input" % ch):
            avg = _read_int(os.path.join(hwmon, name))
            if avg is not None:
                return avg / 1e6
        # Intel hwmon often gives an energy counter instead of average.
        energy = _read_int(os.path.join(hwmon, "energy%d_input" % ch))
        if energy is None:
            return None
        prev = self._prev_energy
        self._prev_energy = (energy, now)
        if not prev or now <= prev[1] or energy < prev[0]:
            return None
        return (energy - prev[0]) / 1e6 / (now - prev[1])

    def _temp_c(self, hwmon):
        best = None
        for path in sorted(glob.glob(os.path.join(hwmon, "temp*_input"))):
            milli = _read_int(path)
            if milli is None:
                continue
            label = (_read(path.replace("_input", "_label")) or "").lower()
            value = milli / 1000.0
            # Prefer junction/hotspot, else the hottest sensor.
            if "junction" in label or "hotspot" in label:
                return value
            if best is None or value > best:
                best = value
        return best

    def _idle_delta_pct(self, now):
        """Busiest-GT load from idle residency deltas (xe / i915)."""
        paths = sorted(
            glob.glob(os.path.join(self.device_dir, "tile*", "gt*",
                                   "gtidle", "idle_residency_ms"))
            + glob.glob(os.path.join(self.card_dir, "gt", "gt*",
                                     "rc6_residency_ms"))
            + glob.glob(os.path.join(self.card_dir, "rc6_residency_ms")))
        busiest = None
        for path in paths:
            idle_ms = _read_int(path)
            if idle_ms is None:
                continue
            prev = self._prev_idle.get(path)
            self._prev_idle[path] = (idle_ms, now)
            if not prev or now <= prev[1] or idle_ms < prev[0]:
                continue
            wall_ms = (now - prev[1]) * 1000.0
            busy = _clamp_pct(100.0 * (1.0 - (idle_ms - prev[0]) / wall_ms))
            if busiest is None or busy > busiest:
                busiest = busy
        return busiest

    def _fdinfo_engine_pct(self, info, now):
        engines = info.get("engines_ns") or {}
        if not engines:
            return None
        prev = self._prev_engines
        self._prev_engines = (dict(engines), now)
        if not prev or now <= prev[1]:
            return None
        wall_ns = (now - prev[1]) * 1e9
        busiest = None
        for engine, ns in engines.items():
            before = prev[0].get(engine)
            if before is None or ns < before:
                continue
            busy = _clamp_pct(100.0 * (ns - before) / wall_ns)
            if busiest is None or busy > busiest:
                busiest = busy
        return busiest


def discover_cards(sysfs_root="/sys"):
    cards = []
    for card_dir in sorted(glob.glob(os.path.join(sysfs_root, "class",
                                                  "drm", "card[0-9]*"))):
        if not re.fullmatch(r"card\d+", os.path.basename(card_dir)):
            continue
        if not os.path.isdir(os.path.join(card_dir, "device")):
            continue
        cards.append(Card(card_dir))
    return cards


def pci_names(cards, pci_ids_paths=PCI_IDS_PATHS):
    """Best-effort device names from pci.ids; never fatal."""
    wanted = {(c.vendor_id[2:], c.device_id[2:]) for c in cards
              if c.vendor_id.startswith("0x")}
    found = {}
    for path in pci_ids_paths:
        if not wanted or len(found) == len(wanted):
            break
        try:
            fh = open(path, "r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        vendor = None
        with fh:
            for line in fh:
                if not line.strip() or line.startswith("#"):
                    continue
                if not line[0].isspace():
                    vendor = line.split()[0].lower() if line.split() else None
                    continue
                if line.startswith("\t") and not line.startswith("\t\t"):
                    parts = line.strip().split(None, 1)
                    if len(parts) == 2 and (vendor, parts[0].lower()) in wanted:
                        found[(vendor, parts[0].lower())] = parts[1].strip()
    return found


def assign_labels(cards):
    counts = {}
    for card in cards:
        counts[card.vendor] = counts.get(card.vendor, 0) + 1
    seen = {}
    for card in cards:
        base = KNOWN_LABELS.get((card.vendor_id, card.device_id)) \
            or card.vendor[:1]
        if counts[card.vendor] > 1 and base == card.vendor[:1]:
            seen[card.vendor] = seen.get(card.vendor, 0) + 1
            card.label = "%s%d" % (base, seen[card.vendor])
        elif counts[card.vendor] > 1 and \
                sum(1 for c in cards
                    if KNOWN_LABELS.get((c.vendor_id, c.device_id)) == base) > 1:
            seen[base] = seen.get(base, 0) + 1
            card.label = "%s%d" % (base, seen[base])
        else:
            card.label = base


_SIZE_UNITS = ((1 << 30, "GiB"), (1 << 20, "MiB"), (1 << 10, "KiB"))


def parse_size(text):
    """fdinfo memory values look like '123456 KiB'."""
    parts = text.split()
    if not parts:
        return None
    try:
        value = int(parts[0])
    except ValueError:
        return None
    if value < 0:
        return None
    unit = parts[1] if len(parts) > 1 else "B"
    mult = {"B": 1, "KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30}.get(unit, 1)
    return value * mult


def scan_fdinfo(proc_root="/proc", uid=None, fd_cache=None, now=None,
                rescan_s=5.0):
    """Aggregate DRM fdinfo per PCI address for same-uid processes.

    Returns (result, fd_cache).  The fd list is rescanned at most every
    rescan_s seconds; counters are re-read every call.  Clients are
    deduplicated by drm-client-id so a process with several fds on the
    same card is counted once.
    """
    if uid is None:
        uid = os.getuid()
    if now is None:
        now = time.monotonic()
    if fd_cache is None or now - fd_cache[0] >= rescan_s:
        fds = []
        for pid_dir in glob.glob(os.path.join(proc_root, "[0-9]*")):
            try:
                if os.stat(pid_dir).st_uid != uid:
                    continue
            except OSError:
                continue
            fd_dir = os.path.join(pid_dir, "fd")
            try:
                names = os.listdir(fd_dir)
            except OSError:
                continue
            for name in names:
                try:
                    target = os.readlink(os.path.join(fd_dir, name))
                except OSError:
                    continue
                if target.startswith("/dev/dri/"):
                    fds.append(os.path.join(pid_dir, "fdinfo", name))
        fd_cache = (now, fds)

    result = {}
    seen_clients = set()
    for path in fd_cache[1]:
        text = _read(path)
        if not text or "drm-" not in text:
            continue
        kv = {}
        for line in text.splitlines():
            key, sep, value = line.partition(":")
            if sep:
                kv[key.strip()] = value.strip()
        pdev = kv.get("drm-pdev")
        if not pdev:
            continue
        client = kv.get("drm-client-id")
        dedup_key = (pdev, client) if client else (pdev, path)
        if dedup_key in seen_clients:
            continue
        seen_clients.add(dedup_key)
        entry = result.setdefault(pdev, {"vram_used_bytes": None,
                                         "engines_ns": {}})
        for key, value in kv.items():
            if key.startswith("drm-resident-") and (
                    "vram" in key or "local" in key):
                size = parse_size(value)
                if size is not None:
                    entry["vram_used_bytes"] = \
                        (entry["vram_used_bytes"] or 0) + size
            elif key.startswith("drm-engine-") and \
                    not key.startswith("drm-engine-capacity-"):
                try:
                    ns = int(value.split()[0])
                except (ValueError, IndexError):
                    continue
                engine = key[len("drm-engine-"):]
                entry["engines_ns"][engine] = \
                    entry["engines_ns"].get(engine, 0) + ns
    return result, fd_cache


class Sampler:
    def __init__(self, sysfs_root="/sys", proc_root="/proc"):
        self.sysfs_root = sysfs_root
        self.proc_root = proc_root
        self.cards = discover_cards(sysfs_root)
        names = pci_names(self.cards)
        for card in self.cards:
            card.name = names.get((card.vendor_id[2:], card.device_id[2:])) \
                or "%s %s" % (card.vendor, card.card_name)
        assign_labels(self.cards)
        self._fd_cache = None

    def rediscover(self):
        old = {c.pci_address: c for c in self.cards}
        self.cards = discover_cards(self.sysfs_root)
        names = pci_names(self.cards)
        for card in self.cards:
            prev = old.get(card.pci_address)
            if prev is not None:
                card._prev_idle = prev._prev_idle
                card._prev_energy = prev._prev_energy
                card._prev_engines = prev._prev_engines
                card._last_vram_total = prev._last_vram_total
                card._last_power_cap_w = prev._last_power_cap_w
            card.name = names.get((card.vendor_id[2:], card.device_id[2:])) \
                or "%s %s" % (card.vendor, card.card_name)
        assign_labels(self.cards)

    def sample(self, now=None):
        if now is None:
            now = time.monotonic()
        needs_fdinfo = any(c.driver != "amdgpu" for c in self.cards)
        fdinfo = {}
        if needs_fdinfo:
            fdinfo, self._fd_cache = scan_fdinfo(
                self.proc_root, fd_cache=self._fd_cache, now=now)
        return [card.sample(now, fdinfo) for card in self.cards]


def fmt_bytes(n):
    if n is None:
        return "?"
    for size, unit in _SIZE_UNITS:
        if n >= size:
            value = n / size
            return ("%.1f %s" % (value, unit)) if value < 100 \
                else ("%.0f %s" % (value, unit))
    return "%d B" % n


def fmt_pct(value):
    return "--%" if value is None else "%d%%" % round(value)


def _positive_float(text):
    value = float(text)
    if not 0.1 <= value <= 3600:
        raise argparse.ArgumentTypeError(
            "interval must be between 0.1 and 3600 seconds")
    return value


def _percent(text):
    value = float(text)
    if not 0.0 <= value <= 100.0:
        raise argparse.ArgumentTypeError(
            "threshold must be between 0 and 100")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument("--watch", type=_positive_float, metavar="SECONDS",
                        help="sample repeatedly (default: two samples, "
                             "1 s apart, so delta-based load is real)")
    parser.add_argument("--busy", metavar="SELECTOR",
                        help="exit 0 if the selected card (label, vendor, "
                             "driver or PCI address) is busy above "
                             "--busy-threshold, 1 if idle, 2 if not found")
    parser.add_argument("--busy-threshold", type=_percent, default=10.0)
    parser.add_argument("--debug", action="store_true",
                        help="print hwmon files, modes and readability "
                             "for every card, then exit")
    args = parser.parse_args(argv)

    sampler = Sampler()
    if args.debug:
        for card in sampler.cards:
            print("%s %s driver=%s pci=%s %s:%s label=%s runtime=%s" % (
                card.card_name, card.name, card.driver,
                card.pci_address, card.vendor_id, card.device_id,
                card.label, card.runtime_status()))
            hwmon = card.hwmon_dir()
            print("  hwmon: %s" % (hwmon or "NONE FOUND"))
            if hwmon:
                for path in sorted(glob.glob(os.path.join(
                        hwmon, "power*")) + glob.glob(os.path.join(
                        hwmon, "energy*")) + glob.glob(os.path.join(
                        hwmon, "temp*_input"))):
                    if not os.path.isfile(path):
                        continue
                    try:
                        mode = oct(os.stat(path).st_mode)[-3:]
                    except OSError:
                        mode = "???"
                    value = _read(path)
                    print("    %-28s mode %s value %s" % (
                        os.path.basename(path), mode,
                        value if value is not None else "UNREADABLE"))
            print("  vram total: %s" % fmt_bytes(card.vram_total_bytes()))
        return 0
    if not sampler.cards:
        print("no DRM cards found", file=sys.stderr)
        return 2

    interval = args.watch if args.watch else 1.0
    rounds = 0
    while True:
        samples = sampler.sample()
        rounds += 1
        # First round only primes the delta counters.
        if rounds >= 2:
            if args.busy:
                sel = args.busy.lower()
                match = [s for s in samples if sel in (
                    (s["label"] or "").lower(), s["vendor"].lower(),
                    s["driver"].lower(), s["pci_address"].lower(),
                    s["card"].lower())]
                if not match:
                    print("no card matches %r" % args.busy, file=sys.stderr)
                    return 2
                busy = any((s["gpu_pct"] or 0) > args.busy_threshold
                           for s in match)
                print("busy" if busy else "idle")
                return 0 if busy else 1
            if args.json:
                print(json.dumps(samples, indent=2))
            else:
                for s in samples:
                    power = "-- W" if s["power_w"] is None \
                        else "%.0f W" % s["power_w"]
                    cap = "" if not s["power_cap_w"] \
                        else " / %.0f W cap" % s["power_cap_w"]
                    print("%s %-28s gpu %5s  vram %s / %s (%s)  %s%s%s" % (
                        s["label"], s["name"], fmt_pct(s["gpu_pct"]),
                        fmt_bytes(s["vram_used_bytes"]),
                        fmt_bytes(s["vram_total_bytes"]),
                        fmt_pct(s["vram_pct"]), power, cap,
                        "  asleep" if s["asleep"] else ""))
            if not args.watch:
                return 0
        time.sleep(interval)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except OSError:
            pass
        sys.exit(0)
