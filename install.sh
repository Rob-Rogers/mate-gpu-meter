#!/bin/sh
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

# Install the MATE GPU meter applet.
#   ./install.sh --user     ~/.local, no root; panel needs the
#                           MATE_PANEL_APPLETS_DIR hint printed at the end
#   ./install.sh --system   run as root (su); definitions go to /usr/share
#                           where mate-panel and D-Bus already look
#   ./install.sh --dry-run  print what would happen (with --user/--system)
set -eu

MODE=user
DRY_RUN=0
for arg in "$@"; do
    case "$arg" in
        --user) MODE=user ;;
        --system) MODE=system ;;
        --dry-run) DRY_RUN=1 ;;
        *) echo "usage: $0 [--user|--system] [--dry-run]" >&2; exit 2 ;;
    esac
done

SRC=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if [ "$MODE" = system ]; then
    if [ "$(id -u)" -ne 0 ] && [ "$DRY_RUN" -eq 0 ]; then
        echo "--system must run as root (su, then run this again)" >&2
        exit 1
    fi
    LIBDIR=/usr/local/lib/mate-gpu-meter
    APPLET_DIR=/usr/share/mate-panel/applets
    SERVICE_DIR=/usr/share/dbus-1/services
    ICON_DIR=/usr/share/icons/hicolor/scalable/apps
else
    LIBDIR="$HOME/.local/lib/mate-gpu-meter"
    APPLET_DIR="$HOME/.local/share/mate-panel/applets"
    SERVICE_DIR="$HOME/.local/share/dbus-1/services"
    ICON_DIR="$HOME/.local/share/icons/hicolor/scalable/apps"
fi

# D-Bus Exec lines and applet Location do not tolerate spaces/quotes
# without escaping games; refuse rather than write a broken file.
case "$LIBDIR" in
    *[[:space:]\"\']*)
        echo "install path contains spaces or quotes: $LIBDIR" >&2
        exit 1 ;;
esac

run() {
    if [ "$DRY_RUN" -eq 1 ]; then
        printf 'would run: %s\n' "$*"
    else
        "$@"
    fi
}

run mkdir -p "$LIBDIR" "$APPLET_DIR" "$SERVICE_DIR" "$ICON_DIR"
run install -m 0755 "$SRC/mate_gpu_meter_applet.py" "$LIBDIR/"
run install -m 0644 "$SRC/gpu_meter.py" "$SRC/gpu_meter_config.py" "$LIBDIR/"
run install -m 0644 "$SRC/mate-gpu-meter.svg" "$ICON_DIR/"
# Without a cache refresh the Add to Panel dialog shows a blank
# thumbnail for a newly installed icon.
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    run gtk-update-icon-cache -q -f -t \
        "$(dirname "$(dirname "$ICON_DIR")")" || true
fi

# Applet/service definitions come from data/*.in so the Debian
# package and this installer can never drift apart.
if [ "$DRY_RUN" -eq 1 ]; then
    printf 'would write: %s\n' "$APPLET_DIR/org.mate.panel.GpuMeter.mate-panel-applet"
    printf 'would write: %s\n' "$SERVICE_DIR/org.mate.panel.applet.GpuMeterAppletFactory.service"
else
    sed "s|@LIBDIR@|$LIBDIR|g" \
        "$SRC/data/org.mate.panel.GpuMeter.mate-panel-applet.in" \
        >"$APPLET_DIR/org.mate.panel.GpuMeter.mate-panel-applet"
    sed "s|@LIBDIR@|$LIBDIR|g" \
        "$SRC/data/org.mate.panel.applet.GpuMeterAppletFactory.service.in" \
        >"$SERVICE_DIR/org.mate.panel.applet.GpuMeterAppletFactory.service"
fi

# Dependency check only; never install packages from here.
if ! python3 -c 'import gi; gi.require_version("Gtk", "3.0"); gi.require_version("MatePanelApplet", "4.0"); from gi.repository import Gtk, MatePanelApplet' 2>/dev/null; then
    echo "warning: GTK3 / MatePanelApplet Python bindings not importable." >&2
    echo "On Debian: apt install python3-gi gir1.2-gtk-3.0 gir1.2-matepanelapplet-4.0" >&2
fi

echo "Installed ($MODE). Executable: $LIBDIR/mate_gpu_meter_applet.py"
if [ "$MODE" = user ]; then
    echo "Restart the panel so it sees the user applet directory:"
    echo "  MATE_PANEL_APPLETS_DIR=\"$APPLET_DIR:/usr/share/mate-panel/applets\" mate-panel --replace &"
    echo "If it still is not in Add to Panel, use --system instead."
else
    echo "Restart the panel: mate-panel --replace &"
fi
echo "Then right-click panel -> Add to Panel -> GPU Load, VRAM and Power Meter."
echo "Quick test without the panel: $LIBDIR/mate_gpu_meter_applet.py --window"
