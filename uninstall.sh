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

# Remove the MATE GPU meter applet.  Settings in
# ~/.config/mate-gpu-meter/ are left alone.
set -eu

MODE=user
for arg in "$@"; do
    case "$arg" in
        --user) MODE=user ;;
        --system) MODE=system ;;
        *) echo "usage: $0 [--user|--system]" >&2; exit 2 ;;
    esac
done

if [ "$MODE" = system ]; then
    if [ "$(id -u)" -ne 0 ]; then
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

rm -f "$APPLET_DIR/org.mate.panel.GpuMeter.mate-panel-applet"
rm -f "$SERVICE_DIR/org.mate.panel.applet.GpuMeterAppletFactory.service"
rm -f "$LIBDIR/mate_gpu_meter_applet.py" "$LIBDIR/gpu_meter.py" \
    "$LIBDIR/gpu_meter_config.py"
rm -f "$ICON_DIR/mate-gpu-meter.svg"
rmdir "$LIBDIR" 2>/dev/null || true
echo "Removed ($MODE). Remove it from the panel too, then: mate-panel --replace &"
