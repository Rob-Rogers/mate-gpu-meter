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

"""MATE panel GPU meter: load, VRAM and power/TDP for every card.

GTK 3, because that is what mate-desktop uses, via the
MatePanelApplet 4.0 introspection bindings
(gir1.2-matepanelapplet-4.0 on Debian).  Out-of-process applet:
the panel activates this file over D-Bus using the .service and
.mate-panel-applet files the installer drops in.

Left-click the meter for Preferences / Device info.  Preferences are
sensors-applet style: a card list you can enable/disable and reorder,
per-card choices for what shows on the panel, and a device-info tab.
Settings live in ~/.config/mate-gpu-meter/config.json, keyed by PCI
address so they survive card numbering shuffles.

Run with --window to try it in a plain window without registering
with the panel first.
"""

import gettext
import os
import sys
import threading
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu_meter  # noqa: E402
import gpu_meter_config  # noqa: E402

_ = gettext.gettext

import gi  # noqa: E402
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

try:
    gi.require_version("MatePanelApplet", "4.0")
    from gi.repository import MatePanelApplet  # noqa: E402
except (ValueError, ImportError):
    MatePanelApplet = None

VERSION = "0.1.0"
APP_ID = "GpuMeterApplet"
FACTORY_ID = "GpuMeterAppletFactory"
HISTORY_LEN = 60
DEFAULT_PANEL_SIZE = 24  # mate-panel's default; sensors-applet too.
                         # The applet must fit this with no resize,
                         # and grows gracefully if Rob resizes.

CARD_DEFAULTS = gpu_meter_config.CARD_DEFAULTS
load_config = gpu_meter_config.load_config
save_config = gpu_meter_config.save_config


def fmt_vram_pair(used, total):
    """Panel-short VRAM: '12/16G', '2.5/8.0G', '?/16G'."""
    if not total:
        return "?/?"
    gib = float(1 << 30)
    if total >= gib:
        if used is not None and used < gib / 10:
            used_s = "%.0fM" % (used / float(1 << 20))
        else:
            used_s = "?" if used is None else "%.4g" % (used / gib)
        return "%s/%.4gG" % (used_s, total / gib)
    mib = float(1 << 20)
    used_s = "?" if used is None else "%.4g" % (used / mib)
    return "%s/%.4gM" % (used_s, total / mib)


# Tango palette: the GNOME 2 / MATE heritage colours the stock
# applets (multiload, sensors, battstat) draw with.  Everything else
# - panel background, text, borders - comes from the active GTK
# theme, so the applet follows TraditionalOk, Menta, BlackMATE or
# whatever theme is running instead of imposing its own look.
TANGO = {
    "green": (0x73 / 255, 0xD2 / 255, 0x16 / 255),    # chameleon
    "yellow": (0xED / 255, 0xD4 / 255, 0x00 / 255),   # butter
    "orange": (0xF5 / 255, 0x79 / 255, 0x00 / 255),   # orange
    "red": (0xCC / 255, 0x00 / 255, 0x00 / 255),      # scarlet
    "blue": (0x34 / 255, 0x65 / 255, 0xA4 / 255),     # sky blue
    "purple": (0x75 / 255, 0x50 / 255, 0x7B / 255),   # plum
    "grey": (0x88 / 255, 0x8A / 255, 0x85 / 255),     # aluminium
}


def load_color(pct):
    if pct is None:
        return TANGO["grey"]
    if pct < 50:
        return TANGO["green"]
    if pct < 75:
        return TANGO["yellow"]
    if pct < 90:
        return TANGO["orange"]
    return TANGO["red"]


def segment_color(fraction):
    """LED-meter colour for a bar segment at this height."""
    if fraction < 0.5:
        return TANGO["green"]
    if fraction < 0.75:
        return TANGO["yellow"]
    if fraction < 0.9:
        return TANGO["orange"]
    return TANGO["red"]


class MeterWidget(Gtk.DrawingArea):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.set_has_tooltip(True)
        self.set_can_focus(True)
        accessible = self.get_accessible()
        if accessible is not None:
            accessible.set_name(_("GPU load, VRAM and power meter"))
            accessible.set_description(
                _("GPU load, VRAM and power for every graphics card. "
                  "Activate for preferences and device info."))
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect("draw", self.on_draw)
        self.connect("button-press-event", self.on_button)

    def visible_samples(self):
        cfg = self.controller.config
        by_pci = {s["pci_address"]: s for s in self.controller.samples}
        ordered = [by_pci[p] for p in cfg["order"] if p in by_pci]
        ordered += [s for s in self.controller.samples
                    if s["pci_address"] not in cfg["order"]]
        return [s for s in ordered
                if self.controller.card_cfg(s["pci_address"])["enabled"]]

    def _show(self, sample, cfg_key, metric_key):
        """Draw a metric only if enabled and the card reports it."""
        card_cfg = self.controller.card_cfg(sample["pci_address"])
        if not card_cfg[cfg_key]:
            return False
        seen = self.controller.available.get(sample["pci_address"], set())
        return metric_key in seen or sample.get(metric_key) is not None

    def block_size(self, sample):
        cfg = self.controller.config
        card_cfg = self.controller.card_cfg(sample["pci_address"])
        width = 8
        if cfg["show_labels"]:
            label = sample.get("label") or "GPU"
            width += max(24, min(72, 6 + 7 * len(label)))
        if self._show(sample, "gpu", "gpu_pct"):
            width += 11
        if self._show(sample, "vram", "vram_pct"):
            width += 11
        if card_cfg["graph"] and self._show(sample, "gpu", "gpu_pct"):
            width += 29
        if card_cfg["text"] and (
                self._show(sample, "gpu", "gpu_pct")
                or self._show(sample, "power", "power_w")
                or self._show(sample, "vram", "vram_pct")):
            width += 68
        height = 26 if self.controller.vertical \
            else self.controller.panel_size
        if not self.controller.vertical:
            width = int(width * self._scale())
        return width, height

    def _scale(self):
        """Panel-height scale: 1.0 at the 24 px default panel."""
        return max(1.0, min(2.0, self.controller.panel_size
                            / float(DEFAULT_PANEL_SIZE)))

    def refresh_size(self):
        samples = self.visible_samples()
        if not samples:
            self.set_size_request(52, self.controller.panel_size)
            return
        sizes = [self.block_size(s) for s in samples]
        if self.controller.vertical:
            self.set_size_request(max(w for w, _ in sizes),
                                  sum(h for _, h in sizes))
        else:
            self.set_size_request(sum(w for w, _ in sizes),
                                  max(h for _, h in sizes))
        self.queue_resize()
        self.queue_draw()

    def on_button(self, _widget, event):
        if event.button == 1:
            self.controller.popup_menu(event)
            return True
        return False

    def _theme_font(self, widget):
        """Panel font from the active GTK theme, a touch smaller."""
        try:
            desc = widget.get_pango_context().get_font_description()
            family = desc.get_family() or "Sans"
            size = desc.get_size() / 1024.0  # Pango scale
            if size <= 0:
                size = 10
        except Exception:
            family, size = "Sans", 10
        return family, max(8.0, min(11.0, size - 1.5))

    def _sunken_frame(self, cr, x, y, w, h, fg):
        """Multiload-style inset frame, in theme foreground tones so
        it reads correctly on light and dark panels alike."""
        cr.set_line_width(1.0)
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.45)
        cr.rectangle(x + 0.5, y + 0.5, w - 1, h - 1)
        cr.stroke()
        cr.set_source_rgba(1, 1, 1, 0.18)
        cr.move_to(x + 1, y + h - 0.5)
        cr.line_to(x + w - 1, y + h - 0.5)
        cr.stroke()

    def _segmented_bar(self, cr, x, y, w, h, pct, fg, asleep, led):
        """Battstat-style segmented meter.  Load bars colour each
        segment by height (green/yellow/orange/red); VRAM is a
        single Tango blue, like the multiload memory graph."""
        self._sunken_frame(cr, x, y, w, h, fg)
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.10)
        cr.rectangle(x + 1, y + 1, w - 2, h - 2)
        cr.fill()
        if pct is None:
            return
        seg_h, gap = 2, 1
        total = max(1, int((h - 3) // (seg_h + gap)))
        lit = int(round(total * max(0.0, min(100.0, pct)) / 100.0))
        for i in range(total):
            sy = y + h - 2 - (i + 1) * seg_h - i * gap
            if i < lit:
                color = segment_color(i / total) if led else TANGO["blue"]
                alpha = 0.45 if asleep else 0.95
                cr.set_source_rgba(color[0], color[1], color[2], alpha)
            else:
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.13)
            cr.rectangle(x + 1.5, sy, w - 3, seg_h)
            cr.fill()

    def on_draw(self, widget, cr):
        alloc = widget.get_allocation()
        style = widget.get_style_context()
        fg = style.get_color(Gtk.StateFlags.NORMAL)
        family, font_size = self._theme_font(widget)
        samples = self.visible_samples()
        if not samples:
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.8)
            cr.select_font_face(family)
            cr.set_font_size(font_size)
            cr.move_to(4, alloc.height / 2 + 3)
            cr.show_text("GPU ?")
            return False
        sizes = [self.block_size(s) for s in samples]
        if self.controller.vertical:
            need_w = max(w for w, _ in sizes)
            need_h = sum(h for _, h in sizes)
        else:
            need_w = sum(w for w, _ in sizes)
            need_h = max(h for _, h in sizes)
        if need_w > 0 and need_h > 0:
            scale = min(alloc.width / need_w, alloc.height / need_h)
            if scale != 1.0:
                cr.translate((alloc.width - need_w * scale) / 2,
                             (alloc.height - need_h * scale) / 2)
                cr.scale(scale, scale)
        x = y = 0
        for index, sample in enumerate(samples):
            w, h = self.block_size(sample)
            if index:
                # Hairline separator between cards, panel-style.
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.25)
                cr.set_line_width(1.0)
                if self.controller.vertical:
                    cr.move_to(3, y + 0.5)
                    cr.line_to(need_w - 3, y + 0.5)
                else:
                    cr.move_to(x + 0.5, 3)
                    cr.line_to(x + 0.5, need_h - 3)
                cr.stroke()
            if self.controller.vertical:
                self._draw_block(cr, sample, 0, y, need_w, h, fg,
                                 family, font_size)
                y += h
            else:
                self._draw_block(cr, sample, x, 0, w, need_h, fg,
                                 family, font_size)
                x += w
        return False

    def _draw_block(self, cr, s, x, y, w, h, fg, family, font_size):
        cfg = self.controller.config
        card_cfg = self.controller.card_cfg(s["pci_address"])
        disp = self.controller.display.get(s["pci_address"], s)
        k = 1.0 if self.controller.vertical else self._scale()
        cursor = x + 4 * k
        if h <= DEFAULT_PANEL_SIZE:
            bar_top, bar_h = y + 2, max(12, h - 4)
            font_size = min(font_size, 8.5)
        else:
            bar_top, bar_h = y + 3, max(12, h - 6)
            font_size = font_size * k
        cr.select_font_face(family)

        if cfg["show_labels"]:
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.92)
            cr.set_font_size(font_size)
            label = s["label"] or "GPU"
            ext = cr.text_extents(label)
            label_w = max(24, min(72, 6 + 7 * len(label)))
            cr.move_to(cursor + (label_w * k - ext.width) / 2,
                       y + h / 2 + 3 * k)
            cr.show_text(label)
            cursor += label_w * k

        if self._show(s, "gpu", "gpu_pct"):
            self._segmented_bar(cr, cursor, bar_top, 9 * k, bar_h,
                                disp.get("gpu_pct"), fg,
                                s["asleep"], led=True)
            cursor += 11 * k
        if self._show(s, "vram", "vram_pct"):
            self._segmented_bar(cr, cursor, bar_top, 9 * k, bar_h,
                                s.get("vram_pct"), fg,
                                s["asleep"], led=False)
            cursor += 11 * k

        if card_cfg["graph"] and self._show(s, "gpu", "gpu_pct"):
            hist = list(self.controller.history.get(s["pci_address"], ()))
            self._sunken_frame(cr, cursor, bar_top, 27 * k, bar_h, fg)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.10)
            cr.rectangle(cursor + 1, bar_top + 1, 27 * k - 2, bar_h - 2)
            cr.fill()
            if len(hist) > 1:
                # Multiload look: filled area under a 1px line.
                points = []
                for i, pct in enumerate(hist):
                    px = cursor + 1 + (27 * k - 2) * i / (HISTORY_LEN - 1)
                    py = bar_top + bar_h - 1 - (bar_h - 2) * \
                        max(0.0, min(100.0, pct or 0)) / 100.0
                    points.append((px, py))
                color = TANGO["green"]
                cr.set_source_rgba(color[0], color[1], color[2], 0.35)
                cr.move_to(points[0][0], bar_top + bar_h - 1)
                for px, py in points:
                    cr.line_to(px, py)
                cr.line_to(points[-1][0], bar_top + bar_h - 1)
                cr.close_path()
                cr.fill()
                cr.set_source_rgba(color[0], color[1], color[2], 0.95)
                cr.set_line_width(1.0)
                for i, (px, py) in enumerate(points):
                    if i == 0:
                        cr.move_to(px, py)
                    else:
                        cr.line_to(px, py)
                cr.stroke()
            cursor += 29 * k

        if card_cfg["text"]:
            line1, line2 = [], []
            if self._show(s, "gpu", "gpu_pct") \
                    and disp.get("gpu_pct") is not None:
                line1.append(gpu_meter.fmt_pct(disp["gpu_pct"]))
            if self._show(s, "power", "power_w") \
                    and s["power_w"] is not None:
                now = "%.0f" % s["power_w"]
                if s["power_cap_w"]:
                    line1.append("%s/%.0fW" % (now, s["power_cap_w"]))
                else:
                    line1.append(now + "W")
            if self._show(s, "temp", "temp_c") \
                    and s["temp_c"] is not None:
                line1.append("%.0fC" % s["temp_c"])
            if self._show(s, "vram", "vram_pct") \
                    and s["vram_total_bytes"]:
                line2.append(fmt_vram_pair(s["vram_used_bytes"],
                                           s["vram_total_bytes"]))
            if s["asleep"]:
                line2.append("asleep")
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.95)
            cr.set_font_size(font_size)
            if line1:
                cr.move_to(cursor + 1, y + h / 2 - 1)
                cr.show_text(" ".join(line1))
            if line2:
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.78)
                cr.move_to(cursor + 1, y + h / 2 + font_size)
                cr.show_text(" ".join(line2))


class Controller:
    def __init__(self, vertical=False, panel_size=DEFAULT_PANEL_SIZE):
        self.panel_size = max(16, min(96, int(panel_size or
                                               DEFAULT_PANEL_SIZE)))
        self.config = load_config()
        self.sampler = gpu_meter.Sampler()
        self.samples = []
        self.display = {}
        self.history = {}
        self.available = {}   # pci -> set of metric keys ever seen
        self.vertical = vertical
        self.widget = MeterWidget(self)
        self._lock = threading.Lock()
        self._sampler_lock = threading.Lock()
        self._sampling = False
        self._timer_id = None
        self._prefs = None
        self._ticks = 0
        self._sync_order()
        self._sample_async()
        self._restart_timer()

    def card_cfg(self, pci):
        return self.config["cards"].setdefault(pci, dict(CARD_DEFAULTS))

    def _apply_names(self):
        for card in self.sampler.cards:
            custom = self.card_cfg(card.pci_address).get("name") or ""
            if not hasattr(card, "default_label"):
                card.default_label = card.label
            card.label = custom or card.default_label

    def _sync_order(self):
        self._apply_names()
        known = [c.pci_address for c in self.sampler.cards]
        order = [p for p in self.config["order"] if p in known]
        order += [p for p in known if p not in order]
        self.config["order"] = order
        for pci in known:
            self.card_cfg(pci)

    def _effective_interval_ms(self):
        interval = self.config["interval_ms"]
        if self.config.get("battery_slowdown") and gpu_meter.on_battery():
            # On battery, sample 5x less often (at least every 5 s):
            # the meter should not be a measurable battery load, and
            # a sleeping card is never read either way.
            interval = max(interval * 5, 5000)
        return interval

    def _restart_timer(self):
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
        self._timer_id = GLib.timeout_add(self._effective_interval_ms(),
                                          self._tick)

    def _tick(self):
        self._ticks += 1
        # Pick up hotplugged / removed cards (eGPU, driver reload)
        # about every 30 s without the user asking.
        if self._ticks % 30 == 0:
            before = [c.pci_address for c in self.sampler.cards]
            with self._sampler_lock:
                self.sampler.rediscover()
            after = [c.pci_address for c in self.sampler.cards]
            if after != before:
                self._sync_order()
                if self._prefs is not None:
                    self._prefs._rebuild_card_list()
        self._sample_async()
        # Reschedule every tick so plugging/unplugging AC changes
        # the rate on the next sample, not at the next restart.
        self._timer_id = GLib.timeout_add(self._effective_interval_ms(),
                                          self._tick)
        return False

    def _sample_async(self):
        with self._lock:
            if self._sampling:
                return
            self._sampling = True

        def work():
            try:
                with self._sampler_lock:
                    samples = self.sampler.sample()
            except Exception as exc:  # never take the panel down
                print("gpu meter sample failed: %r" % (exc,), file=sys.stderr)
                samples = []
            GLib.idle_add(self._on_samples, samples)

        threading.Thread(target=work, daemon=True).start()

    def _on_samples(self, samples):
        with self._lock:
            self._sampling = False
        if samples:
            self.samples = samples
            for s in samples:
                pci = s["pci_address"]
                seen = self.available.setdefault(pci, set())
                for key in ("gpu_pct", "vram_pct", "power_w", "temp_c"):
                    if s.get(key) is not None:
                        seen.add(key)
                shown = dict(s)
                prev = self.display.get(pci)
                if self.config["smoothing"] and prev is not None \
                        and s["gpu_pct"] is not None \
                        and prev.get("gpu_pct") is not None:
                    shown["gpu_pct"] = 0.5 * s["gpu_pct"] \
                        + 0.5 * prev["gpu_pct"]
                self.display[pci] = shown
                hist = self.history.setdefault(pci, deque(maxlen=HISTORY_LEN))
                hist.append(s["gpu_pct"] or 0.0)
            self.widget.set_tooltip_markup(self._tooltip())
            self.widget.refresh_size()
            if self._prefs is not None and self._prefs.get_visible():
                self._prefs.refresh_device_info()
        return False

    def _tooltip(self):
        lines = []
        for s in self.widget.visible_samples():
            name = GLib.markup_escape_text(s["name"] or s["card"])
            power = "-- W" if s["power_w"] is None else "%.0f W" % s["power_w"]
            cap = ""
            if s["power_cap_w"]:
                cap = " / %.0f W cap" % s["power_cap_w"]
                if s["power_pl2_w"] and abs(s["power_pl2_w"]
                                            - s["power_cap_w"]) > 1:
                    cap += " (PL2 %.0f W)" % s["power_pl2_w"]
            temp = "" if s["temp_c"] is None else "  %.0f C" % s["temp_c"]
            partial = " (your processes)" if s["vram_partial"] else ""
            lines.append(
                "<b>%s</b> (%s, %s)\nGPU %s   VRAM %s / %s (%s)%s\n"
                "Power %s%s%s%s" % (
                    name,
                    GLib.markup_escape_text(s["driver"]),
                    GLib.markup_escape_text(s["pci_address"]),
                    gpu_meter.fmt_pct(s["gpu_pct"]),
                    gpu_meter.fmt_bytes(s["vram_used_bytes"]),
                    gpu_meter.fmt_bytes(s["vram_total_bytes"]),
                    gpu_meter.fmt_pct(s["vram_pct"]), partial,
                    power, cap, temp,
                    "   asleep" if s["asleep"] else ""))
        lines.append(_("Click for preferences and device info."))
        return "\n\n".join(lines)

    def popup_menu(self, event):
        menu = Gtk.Menu()
        for label, handler in (
                (_("Preferences..."), lambda *_: self.show_prefs(0)),
                (_("Device info..."), lambda *_: self.show_prefs(2)),
                (_("Refresh cards"), lambda *_: self.refresh_cards()),
                (_("About GPU Load, VRAM and Power Meter"),
                 lambda *_: self.show_about())):
            item = Gtk.MenuItem(label=label)
            item.connect("activate", handler)
            menu.append(item)
        menu.show_all()
        menu.popup_at_pointer(event)

    def show_about(self):
        dialog = Gtk.AboutDialog()
        dialog.set_program_name(_("GPU Load, VRAM and Power Meter"))
        dialog.set_version(VERSION)
        dialog.set_comments(_(
            "GPU load, VRAM and power/TDP meter for the MATE panel, "
            "for every graphics card at once."))
        dialog.set_copyright("Copyright (C) 2026 Rob Rogers")
        dialog.set_license_type(Gtk.License.LGPL_2_1)
        dialog.set_logo_icon_name("mate-gpu-meter")
        dialog.connect("response", lambda d, *_: d.destroy())
        dialog.present()

    def refresh_cards(self):
        with self._sampler_lock:
            self.sampler.rediscover()
        self._sync_order()
        self._sample_async()

    def show_prefs(self, tab=0):
        if self._prefs is None:
            self._prefs = Preferences(self)
        self._prefs.present(tab)

    def config_changed(self, restart_timer=False):
        self._apply_names()
        try:
            save_config(self.config)
        except OSError as exc:
            print("gpu meter: cannot save preferences: %s" % exc,
                  file=sys.stderr)
        if restart_timer:
            self._restart_timer()
        self.widget.refresh_size()
        self.widget.set_tooltip_markup(self._tooltip())


class Preferences(Gtk.Dialog):
    """Sensors-applet style: card list + what to show + device info."""

    def __init__(self, controller):
        super().__init__(
            title=_("GPU Load, VRAM and Power Meter Preferences"))
        self.controller = controller
        self.set_icon_name("mate-gpu-meter")
        self.set_default_size(560, 380)
        self.add_button(_("Close"), Gtk.ResponseType.CLOSE)
        self.connect("response", lambda *_: self.hide())
        self.connect("delete-event", lambda *_: self.hide() or True)

        self.notebook = Gtk.Notebook()
        self.get_content_area().pack_start(self.notebook, True, True, 6)
        self.notebook.append_page(
            self._cards_tab(),
            self._tab_label("video-display", _("Cards")))
        self.notebook.append_page(
            self._general_tab(),
            self._tab_label("preferences-system", _("General")))
        self.notebook.append_page(
            self._device_tab(),
            self._tab_label("dialog-information", _("Device info")))
        self._rebuild_card_list()
        self.show_all()
        self.hide()

    def present(self, tab=0):
        self._rebuild_card_list()
        self.refresh_device_info()
        self.notebook.set_current_page(tab)
        self.show_all()
        super().present()

    @staticmethod
    def _tab_label(icon_name, text):
        box = Gtk.Box(spacing=6)
        box.pack_start(Gtk.Image.new_from_icon_name(
            icon_name, Gtk.IconSize.MENU), False, False, 0)
        box.pack_start(Gtk.Label(label=text), False, False, 0)
        box.show_all()
        return box

    # -- Cards tab -------------------------------------------------------
    def _cards_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_border_width(10)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.pack_start(Gtk.Label(label=_("Cards (top shows first)"),
                                  xalign=0), False, False, 0)
        self.card_list = Gtk.ListBox()
        self.card_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.card_list.connect("row-selected", self._on_card_selected)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_min_content_width(250)
        scrolled.add(self.card_list)
        left.pack_start(scrolled, True, True, 0)
        move = Gtk.Box(spacing=6)
        for label, icon, delta in ((_("Move up"), "go-up", -1),
                                   (_("Move down"), "go-down", 1)):
            button = Gtk.Button(label=label)
            button.set_image(Gtk.Image.new_from_icon_name(
                icon, Gtk.IconSize.BUTTON))
            button.connect("clicked", self._move_selected, delta)
            move.pack_start(button, True, True, 0)
        left.pack_start(move, False, False, 0)
        box.pack_start(left, True, True, 0)

        frame = Gtk.Frame()
        frame_label = Gtk.Label()
        frame_label.set_markup("<b>%s</b>" % _("Show on panel"))
        frame.set_label_widget(frame_label)
        self.metric_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                  spacing=6)
        self.metric_box.set_border_width(10)
        self.metric_checks = {}
        for key, label in (("gpu", _("GPU load")), ("vram", _("VRAM")),
                           ("power", _("Power draw (W)")),
                           ("temp", _("Temperature")),
                           ("text", _("Text numbers")),
                           ("graph", _("Load history graph"))):
            check = Gtk.CheckButton(label=label)
            check.connect("toggled", self._on_metric_toggled, key)
            self.metric_checks[key] = check
            self.metric_box.pack_start(check, False, False, 0)
        edit_name = Gtk.Button(label=_("Edit name..."))
        edit_name.connect("clicked", self._on_edit_name)
        self.metric_box.pack_start(edit_name, False, False, 6)
        frame.add(self.metric_box)
        box.pack_start(frame, False, False, 0)
        return box

    def _ordered_cards(self):
        by_pci = {c.pci_address: c for c in self.controller.sampler.cards}
        return [by_pci[p] for p in self.controller.config["order"]
                if p in by_pci]

    def _rebuild_card_list(self):
        selected = self._selected_pci()
        for row in list(self.card_list.get_children()):
            self.card_list.remove(row)
        for card in self._ordered_cards():
            row = Gtk.ListBoxRow()
            row.pci = card.pci_address
            inner = Gtk.Box(spacing=8)
            inner.set_border_width(4)
            check = Gtk.CheckButton()
            check.set_active(
                self.controller.card_cfg(card.pci_address)["enabled"])
            check.connect("toggled", self._on_enabled_toggled,
                          card.pci_address)
            inner.pack_start(check, False, False, 0)
            inner.pack_start(Gtk.Label(
                label="%s - %s" % (card.label, card.name), xalign=0),
                True, True, 0)
            row.add(inner)
            self.card_list.add(row)
            if card.pci_address == selected:
                self.card_list.select_row(row)
        self.card_list.show_all()
        if self.card_list.get_selected_row() is None \
                and self.card_list.get_children():
            self.card_list.select_row(self.card_list.get_row_at_index(0))
        self._sync_metric_checks()

    def _selected_pci(self):
        row = self.card_list.get_selected_row() \
            if hasattr(self, "card_list") else None
        return getattr(row, "pci", None) if row else None

    def _sync_metric_checks(self):
        pci = self._selected_pci()
        cfg = self.controller.card_cfg(pci) if pci else CARD_DEFAULTS
        self._syncing = True
        for key, check in self.metric_checks.items():
            check.set_active(bool(cfg[key]))
            check.set_sensitive(pci is not None)
        self._syncing = False

    def _on_card_selected(self, _listbox, _row):
        self._sync_metric_checks()

    def _on_edit_name(self, _button):
        pci = self._selected_pci()
        if not pci:
            return
        card = next((c for c in self.controller.sampler.cards
                     if c.pci_address == pci), None)
        dialog = Gtk.Dialog(title=_("Edit panel name"),
                            transient_for=self, modal=True)
        dialog.add_buttons(_("Cancel"), Gtk.ResponseType.CANCEL,
                           _("Save"), Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        box = dialog.get_content_area()
        box.set_border_width(10)
        box.set_spacing(6)
        if card is not None:
            box.pack_start(Gtk.Label(
                label=_("Name shown on the panel for %s:")
                % card.name, xalign=0), False, False, 0)
        entry = Gtk.Entry()
        entry.set_max_length(24)
        entry.set_placeholder_text(
            _("blank = automatic (%s)")
            % (getattr(card, "default_label", "") or "GPU"))
        entry.set_text(self.controller.card_cfg(pci).get("name") or "")
        entry.set_activates_default(True)
        box.pack_start(entry, False, False, 0)
        dialog.show_all()
        if dialog.run() == Gtk.ResponseType.OK:
            name = entry.get_text().strip()[:24]
            if self.controller.card_cfg(pci).get("name") != name:
                self.controller.card_cfg(pci)["name"] = name
                self.controller.config_changed()
                self._rebuild_card_list()
        dialog.destroy()

    def _on_enabled_toggled(self, check, pci):
        self.controller.card_cfg(pci)["enabled"] = check.get_active()
        self.controller.config_changed()

    def _on_metric_toggled(self, check, key):
        if getattr(self, "_syncing", False):
            return
        pci = self._selected_pci()
        if pci:
            self.controller.card_cfg(pci)[key] = check.get_active()
            self.controller.config_changed()

    def _move_selected(self, _button, delta):
        pci = self._selected_pci()
        order = self.controller.config["order"]
        if pci not in order:
            return
        index = order.index(pci)
        target = index + delta
        if 0 <= target < len(order):
            order[index], order[target] = order[target], order[index]
            self.controller.config_changed()
            self._rebuild_card_list()

    # -- General tab -----------------------------------------------------
    def _general_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(10)
        row = Gtk.Box(spacing=8)
        row.pack_start(Gtk.Label(label=_("Update every (ms):")), False, False, 0)
        spin = Gtk.SpinButton.new_with_range(250, 10000, 250)
        spin.set_value(self.controller.config["interval_ms"])
        spin.connect("value-changed", self._on_interval)
        row.pack_start(spin, False, False, 0)
        box.pack_start(row, False, False, 0)
        for key, label in (("show_labels", _("Show card labels")),
                           ("smoothing", _("Smooth load changes")),
                           ("battery_slowdown",
                            _("Slow down on battery (5x interval)"))):
            check = Gtk.CheckButton(label=label)
            check.set_active(self.controller.config[key])
            check.connect("toggled", self._on_general_toggled, key)
            box.pack_start(check, False, False, 0)
        box.pack_start(Gtk.Label(
            label=_("A sleeping card is left asleep and shown dimmed;\n"
                  "reading its sensors would wake it."),
            xalign=0), False, False, 0)
        return box

    def _on_interval(self, spin):
        self.controller.config["interval_ms"] = int(spin.get_value())
        self.controller.config_changed(restart_timer=True)

    def _on_general_toggled(self, check, key):
        self.controller.config[key] = check.get_active()
        self.controller.config_changed()

    # -- Device info tab -------------------------------------------------
    def _device_tab(self):
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_border_width(10)
        self.device_view = Gtk.TextView()
        self.device_view.set_editable(False)
        self.device_view.set_monospace(True)
        scrolled.add(self.device_view)
        return scrolled

    def refresh_device_info(self):
        if not hasattr(self, "device_view"):
            return
        samples = {s["pci_address"]: s for s in self.controller.samples}
        chunks = []
        for card in self._ordered_cards():
            s = samples.get(card.pci_address, {})
            cap = s.get("power_cap_w")
            lines = [
                "%s (%s)" % (card.name, card.label),
                "  PCI address : %s" % card.pci_address,
                "  Vendor:device: %s:%s" % (card.vendor_id, card.device_id),
                "  Driver      : %s" % card.driver,
                "  DRM card    : %s" % card.card_name,
                "  VRAM total  : %s" % gpu_meter.fmt_bytes(
                    s.get("vram_total_bytes")),
                "  TDP / cap   : %s" % (
                    "%.0f W" % cap if cap else "not reported by hwmon"),
            ]
            if s.get("power_rated_max_w"):
                lines.append("  Rated TDP   : %.0f W"
                             % s["power_rated_max_w"])
            if s.get("power_pl2_w"):
                lines.append("  PL2         : %.0f W" % s["power_pl2_w"])
            if s.get("gtt_total_bytes"):
                lines.append("  GTT total   : %s" % gpu_meter.fmt_bytes(
                    s["gtt_total_bytes"]))
            if s.get("asleep"):
                lines.append("  State       : runtime-suspended (asleep)")
            chunks.append("\n".join(lines))
        text = "\n\n".join(chunks) or _("No DRM cards found.")
        buffer = self.device_view.get_buffer()
        if buffer.get_text(buffer.get_start_iter(),
                           buffer.get_end_iter(), True) != text:
            buffer.set_text(text)


def applet_factory(applet, iid, _data):
    if iid != APP_ID:
        return False
    def is_vertical(orient):
        return orient in (MatePanelApplet.AppletOrient.LEFT,
                          MatePanelApplet.AppletOrient.RIGHT)

    vertical, panel_size = False, DEFAULT_PANEL_SIZE
    try:
        vertical = is_vertical(applet.get_orient())
        panel_size = applet.get_size() or DEFAULT_PANEL_SIZE
    except Exception:
        pass
    controller = Controller(vertical=vertical, panel_size=panel_size)

    def on_change_size(_applet, size):
        controller.panel_size = max(16, min(96, int(size)))
        controller.widget.refresh_size()

    def on_change_orient(_applet, orient):
        controller.vertical = is_vertical(orient)
        controller.widget.refresh_size()

    try:
        applet.connect("change-size", on_change_size)
        applet.connect("change-orient", on_change_orient)
    except Exception:
        pass
    applet.add(controller.widget)
    applet.show_all()
    # Keep a reference alive for the life of the applet process.
    applet.gpu_meter_controller = controller
    return True


def run_window(open_prefs=False):
    controller = Controller()
    window = Gtk.Window(
        title=_("MATE GPU Load, VRAM and Power Meter (test window)"))
    window.connect("destroy", Gtk.main_quit)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    box.set_border_width(8)
    box.pack_start(controller.widget, True, True, 0)
    box.pack_start(Gtk.Label(
        label=_("Left-click the meter for preferences / device info.")),
        False, False, 0)
    window.add(box)
    window.show_all()
    if open_prefs:
        controller.show_prefs(0)
    Gtk.main()
    return 0


def main(argv):
    gettext.bindtextdomain("mate-gpu-meter", "/usr/share/locale")
    gettext.textdomain("mate-gpu-meter")
    if "--window" in argv or "--preferences" in argv:
        return run_window(open_prefs="--preferences" in argv)
    if MatePanelApplet is None:
        print("MatePanelApplet bindings not found; install "
              "gir1.2-matepanelapplet-4.0, or use --window",
              file=sys.stderr)
        return 1
    return MatePanelApplet.Applet.factory_main(
        FACTORY_ID, True, MatePanelApplet.Applet.__gtype__,
        applet_factory, None)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
