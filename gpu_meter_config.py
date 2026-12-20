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

"""Preferences storage for the MATE GPU meter applet.

Kept GTK-free so the validation logic is unit-testable in a plain
build chroot.  The config file is user-editable JSON, so every value
is type-checked and clamped before use: a hand-edited or corrupted
file must degrade to defaults, never crash the panel applet.
"""

import json
import os
import tempfile

CARD_DEFAULTS = {
    "enabled": True,
    "gpu": True,      # load bar + %
    "vram": True,     # VRAM bar + used/total
    "power": True,    # watts now (cap/TDP in tooltip + device info)
    "temp": False,
    "text": True,
    "graph": False,   # load history strip
    "name": "",       # custom panel name; blank = automatic label
}
CONFIG_DEFAULTS = {
    "interval_ms": 1000,
    "show_labels": True,
    "smoothing": True,
    "battery_slowdown": True,
    "order": [],
    "cards": {},
}
MAX_CARDS = 64
MIN_INTERVAL_MS = 250
MAX_INTERVAL_MS = 10000


def config_path(environ=None):
    environ = os.environ if environ is None else environ
    base = environ.get("XDG_CONFIG_HOME") or ""
    if not os.path.isabs(base):
        # XDG spec: relative XDG_CONFIG_HOME is ignored.
        base = os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "mate-gpu-meter", "config.json")


def _defaults():
    return json.loads(json.dumps(CONFIG_DEFAULTS))


def validate_config(raw):
    """Return a safe config dict from untrusted parsed JSON."""
    cfg = _defaults()
    if not isinstance(raw, dict):
        return cfg
    interval = raw.get("interval_ms")
    if isinstance(interval, (int, float)) \
            and not isinstance(interval, bool):
        cfg["interval_ms"] = int(max(MIN_INTERVAL_MS,
                                     min(MAX_INTERVAL_MS, interval)))
    for key in ("show_labels", "smoothing", "battery_slowdown"):
        if isinstance(raw.get(key), bool):
            cfg[key] = raw[key]
    if isinstance(raw.get("order"), list):
        order = []
        for item in raw["order"]:
            if isinstance(item, str) and item not in order:
                order.append(item)
            if len(order) >= MAX_CARDS:
                break
        cfg["order"] = order
    if isinstance(raw.get("cards"), dict):
        for pci, values in list(raw["cards"].items())[:MAX_CARDS]:
            if not isinstance(pci, str) or not isinstance(values, dict):
                continue
            card_cfg = dict(CARD_DEFAULTS)
            for key, default in CARD_DEFAULTS.items():
                if isinstance(default, bool) \
                        and isinstance(values.get(key), bool):
                    card_cfg[key] = values[key]
            name = values.get("name")
            if isinstance(name, str):
                # Printable, single line, bounded: it is drawn on
                # the panel and listed in preferences.
                name = "".join(ch for ch in name.strip()
                               if ch.isprintable())
                card_cfg["name"] = name[:24]
            cfg["cards"][pci] = card_cfg
    return cfg


def load_config(path=None):
    try:
        with open(path or config_path(), "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return _defaults()
    return validate_config(raw)


def save_config(cfg, path=None):
    """Atomically replace the config file (same-directory rename)."""
    path = path or config_path()
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".config-",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
