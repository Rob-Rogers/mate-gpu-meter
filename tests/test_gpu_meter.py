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

"""Sampler tests against a fake sysfs/proc tree shaped like COLUMBIA:
card0 Intel Arc A750 on xe, card1 AMD WX 9100 on amdgpu."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import gpu_meter  # noqa: E402
import gpu_meter_config  # noqa: E402


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class FakeBox:
    def __init__(self, root):
        self.sys = os.path.join(root, "sys")
        self.proc = os.path.join(root, "proc")
        self._card("card0", "0000:03:00.0", "xe", "0x8086", "0x56a1")
        self._card("card1", "0000:0a:00.0", "amdgpu", "0x1002", "0x6861")
        intel = self.pci("0000:03:00.0")
        write(os.path.join(intel, "tile0/physical_vram_size_bytes"),
              str(8 << 30))
        write(os.path.join(intel, "tile0/gt0/gtidle/idle_residency_ms"),
              "1000")
        write(os.path.join(intel, "tile0/gt1/gtidle/idle_residency_ms"),
              "1000")
        write(os.path.join(intel, "hwmon/hwmon0/energy2_input"), "1000000")
        write(os.path.join(intel, "hwmon/hwmon0/power2_max"), "225000000")
        write(os.path.join(intel, "hwmon/hwmon0/power2_cap"), "252000000")
        write(os.path.join(intel, "hwmon/hwmon0/power2_rated_max"),
              "225000000")
        write(os.path.join(intel, "hwmon/hwmon0/temp2_input"), "55000")
        amd = self.pci("0000:0a:00.0")
        write(os.path.join(amd, "gpu_busy_percent"), "87")
        write(os.path.join(amd, "mem_busy_percent"), "40")
        write(os.path.join(amd, "mem_info_vram_used"), str(12 << 30))
        write(os.path.join(amd, "mem_info_vram_total"), str(16 << 30))
        write(os.path.join(amd, "hwmon/hwmon1/power1_input"), "198000000")
        write(os.path.join(amd, "hwmon/hwmon1/power1_cap"), "170000000")
        write(os.path.join(amd, "hwmon/hwmon1/temp1_input"), "60000")
        write(os.path.join(amd, "hwmon/hwmon1/temp1_label"), "edge")
        write(os.path.join(amd, "hwmon/hwmon1/temp2_input"), "72000")
        write(os.path.join(amd, "hwmon/hwmon1/temp2_label"), "junction")
        # One same-uid process holding the Intel card, two fds, one client.
        for fd in ("3", "4"):
            fd_path = os.path.join(self.proc, "1234/fd", fd)
            os.makedirs(os.path.dirname(fd_path), exist_ok=True)
            os.symlink("/dev/dri/renderD128", fd_path)
            write(os.path.join(self.proc, "1234/fdinfo", fd),
                  "drm-driver:\txe\n"
                  "drm-pdev:\t0000:03:00.0\n"
                  "drm-client-id:\t42\n"
                  "drm-resident-vram0:\t2097152 KiB\n"
                  "drm-engine-render:\t500000000 ns\n")

    def pci(self, address):
        return os.path.join(self.sys, "devices/pci0000:00", address)

    def _card(self, card, address, driver, vendor, device):
        pci_dir = self.pci(address)
        write(os.path.join(pci_dir, "vendor"), vendor)
        write(os.path.join(pci_dir, "device"), device)
        write(os.path.join(pci_dir, "power/runtime_status"), "active")
        driver_dir = os.path.join(self.sys, "bus/pci/drivers", driver)
        os.makedirs(driver_dir, exist_ok=True)
        os.symlink(driver_dir, os.path.join(pci_dir, "driver"))
        card_dir = os.path.join(self.sys, "class/drm", card)
        os.makedirs(card_dir, exist_ok=True)
        os.symlink(pci_dir, os.path.join(card_dir, "device"))


class SamplerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.box = FakeBox(self.tmp.name)
        self.sampler = gpu_meter.Sampler(self.box.sys, self.box.proc)

    def tearDown(self):
        self.tmp.cleanup()

    def test_discovery_and_labels(self):
        self.assertEqual([c.label for c in self.sampler.cards],
                         ["Arc", "WX"])
        self.assertEqual([c.driver for c in self.sampler.cards],
                         ["xe", "amdgpu"])

    def test_amd_sample(self):
        self.sampler.sample(now=100.0)
        amd = self.sampler.sample(now=101.0)[1]
        self.assertEqual(amd["gpu_pct"], 87.0)
        self.assertEqual(amd["vram_pct"], 75.0)
        self.assertEqual(amd["power_w"], 198.0)
        self.assertEqual(amd["power_cap_w"], 170.0)
        self.assertEqual(amd["temp_c"], 72.0)  # junction preferred

    def test_intel_delta_load_power_and_vram(self):
        first = self.sampler.sample(now=100.0)[0]
        self.assertIsNone(first["gpu_pct"])  # priming round
        intel_dir = self.box.pci("0000:03:00.0")
        # gt0 idle 250 ms of the next 1000 ms -> 75% busy.
        write(os.path.join(intel_dir, "tile0/gt0/gtidle/idle_residency_ms"),
              "1250")
        write(os.path.join(intel_dir, "tile0/gt1/gtidle/idle_residency_ms"),
              "2000")
        # +50 J in 1 s -> 50 W.
        write(os.path.join(intel_dir, "hwmon/hwmon0/energy2_input"),
              "51000000")
        intel = self.sampler.sample(now=101.0)[0]
        self.assertEqual(intel["gpu_pct"], 75.0)
        self.assertEqual(intel["power_w"], 50.0)
        self.assertEqual(intel["power_cap_w"], 225.0)   # PL1, not PL2
        self.assertEqual(intel["power_pl2_w"], 252.0)
        self.assertEqual(intel["power_rated_max_w"], 225.0)
        self.assertEqual(intel["vram_total_bytes"], 8 << 30)
        # 2 GiB counted once despite two fds for the same client.
        self.assertEqual(intel["vram_used_bytes"], 2 << 30)
        self.assertEqual(intel["vram_pct"], 25.0)
        self.assertTrue(intel["vram_partial"])

    def test_suspended_card_is_left_asleep(self):
        amd_dir = self.box.pci("0000:0a:00.0")
        write(os.path.join(amd_dir, "power/runtime_status"), "suspended")
        write(os.path.join(amd_dir, "gpu_busy_percent"), "99")
        amd = self.sampler.sample(now=100.0)[1]
        self.assertTrue(amd["asleep"])
        self.assertEqual(amd["gpu_pct"], 0.0)
        self.assertIsNone(amd["power_w"])


if __name__ == "__main__":
    unittest.main()


class ConfigTest(unittest.TestCase):
    """Hostile/hand-edited config must degrade to safe defaults."""

    def test_garbage_config(self):
        import gpu_meter_config as cfg
        for raw in (None, [], "x", 42, {"interval_ms": "fast"},
                    {"order": "0000:03:00.0"}, {"cards": []}):
            out = cfg.validate_config(raw)
            self.assertEqual(out["interval_ms"], 1000)
            self.assertEqual(out["order"], [])
            self.assertEqual(out["cards"], {})

    def test_clamps_and_dedup(self):
        import gpu_meter_config as cfg
        out = cfg.validate_config({
            "interval_ms": 10 ** 9,
            "order": ["a", "a", "b", 7],
            "cards": {"a": {"gpu": False, "text": "yes", "bogus": True}},
        })
        self.assertEqual(out["interval_ms"], cfg.MAX_INTERVAL_MS)
        self.assertEqual(out["order"], ["a", "b"])
        self.assertFalse(out["cards"]["a"]["gpu"])
        self.assertTrue(out["cards"]["a"]["text"])  # non-bool ignored
        self.assertNotIn("bogus", out["cards"]["a"])

    def test_relative_xdg_ignored(self):
        import gpu_meter_config as cfg
        path = cfg.config_path({"XDG_CONFIG_HOME": "relative/path"})
        self.assertTrue(os.path.isabs(path))
        self.assertNotIn("relative", path)

    def test_save_load_roundtrip(self):
        import gpu_meter_config as cfg
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sub", "config.json")
            cfg.save_config(cfg.validate_config({"interval_ms": 500}), path)
            self.assertEqual(cfg.load_config(path)["interval_ms"], 500)


class HelpersTest(unittest.TestCase):
    def test_parse_size(self):
        self.assertEqual(gpu_meter.parse_size("2097152 KiB"), 2 << 30)
        self.assertIsNone(gpu_meter.parse_size(""))
        self.assertIsNone(gpu_meter.parse_size("-5 KiB"))
        self.assertIsNone(gpu_meter.parse_size("lots KiB"))

    def test_cli_rejects_bad_interval(self):
        with self.assertRaises(SystemExit) as ctx:
            gpu_meter.main(["--watch", "0"])
        self.assertEqual(ctx.exception.code, 2)
        with self.assertRaises(SystemExit):
            gpu_meter.main(["--busy-threshold", "101"])


class OtherSetupsTest(unittest.TestCase):
    """Cards/setups other users have: degrade, never crash."""

    def _sampler(self, tmp, cards):
        for index, (vendor, device, driver, files) in enumerate(cards):
            base = os.path.join(tmp, "class/drm/card%d" % index)
            pci = os.path.join(tmp, "devices/pci%04d:00:00.0" % index)
            write(os.path.join(pci, "vendor"), vendor)
            write(os.path.join(pci, "device"), device)
            write(os.path.join(pci, "power/runtime_status"), "active")
            os.makedirs(os.path.join(pci, "driver"), exist_ok=True)
            os.makedirs(base, exist_ok=True)
            os.symlink(pci, os.path.join(base, "device"))
            for rel, value in files.items():
                write(os.path.join(pci, rel), value)
        return gpu_meter.Sampler(sysfs_root=tmp,
                                 proc_root=os.path.join(tmp, "proc"))

    def test_nouveau_no_hwmon_degrades_to_dashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            sampler = self._sampler(tmp, [
                ("0x10de", "0x2484", "nouveau", {})])
            sample = sampler.sample(now=100.0)[0]
            self.assertEqual(sample["label"], "N")
            self.assertIsNone(sample["gpu_pct"])
            self.assertIsNone(sample["power_w"])
            self.assertIsNone(sample["power_cap_w"])

    def test_intel_igpu_rc6_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            sampler = self._sampler(tmp, [
                ("0x8086", "0x9a49", "i915", {})])
            card_dir = os.path.join(tmp, "class/drm/card0")
            write(os.path.join(card_dir, "rc6_residency_ms"), "0")
            sampler.sample(now=100.0)
            write(os.path.join(card_dir, "rc6_residency_ms"), "250")
            sample = sampler.sample(now=101.0)[0]
            self.assertEqual(sample["gpu_pct"], 75.0)

    def test_four_cards_labels_unique(self):
        with tempfile.TemporaryDirectory() as tmp:
            sampler = self._sampler(tmp, [
                ("0x1002", "0x73bf", "amdgpu", {}),
                ("0x1002", "0x73df", "amdgpu", {}),
                ("0x8086", "0x56a1", "xe", {}),
                ("0x8086", "0x56a0", "xe", {})])
            labels = [c.label for c in sampler.cards]
            self.assertEqual(len(set(labels)), 4, labels)

    def test_no_cards_at_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            sampler = gpu_meter.Sampler(
                sysfs_root=tmp, proc_root=os.path.join(tmp, "proc"))
            self.assertEqual(sampler.sample(now=1.0), [])


class CustomNameTest(unittest.TestCase):
    def test_name_validated_and_bounded(self):
        cfg = gpu_meter_config.validate_config({"cards": {
            "0000:05:00.0": {"name": "  WX9100\n\x00" + "x" * 40},
            "0000:00:02.0": {"name": 12345},
        }})
        name = cfg["cards"]["0000:05:00.0"]["name"]
        self.assertTrue(name.startswith("WX9100"))
        self.assertLessEqual(len(name), 24)
        self.assertNotIn("\n", name)
        self.assertEqual(cfg["cards"]["0000:00:02.0"]["name"], "")


class BatteryTest(unittest.TestCase):
    def _supply(self, entries):
        root = tempfile.mkdtemp()
        for name, files in entries.items():
            os.makedirs(os.path.join(root, name))
            for key, value in files.items():
                with open(os.path.join(root, name, key), "w") as fh:
                    fh.write(value + "\n")
        return root

    def test_discharging_no_ac(self):
        root = self._supply({
            "AC": {"type": "Mains", "online": "0"},
            "BAT0": {"type": "Battery", "status": "Discharging"}})
        self.assertTrue(gpu_meter.on_battery(root))

    def test_ac_online_wins(self):
        root = self._supply({
            "AC": {"type": "Mains", "online": "1"},
            "BAT0": {"type": "Battery", "status": "Discharging"}})
        self.assertFalse(gpu_meter.on_battery(root))

    def test_desktop_no_battery(self):
        root = self._supply({"AC": {"type": "Mains", "online": "1"}})
        self.assertFalse(gpu_meter.on_battery(root))
        self.assertFalse(gpu_meter.on_battery("/nonexistent"))


class NvidiaTest(unittest.TestCase):
    def _card(self, driver):
        root = tempfile.mkdtemp()
        card_dir = os.path.join(root, "card0")
        device = os.path.join(card_dir, "device")
        os.makedirs(os.path.join(device, "power"))
        for name, value in (("vendor", "0x10de"), ("device", "0x2484")):
            with open(os.path.join(device, name), "w") as fh:
                fh.write(value + "\n")
        with open(os.path.join(device, "power", "runtime_status"),
                  "w") as fh:
            fh.write("active\n")
        os.makedirs(os.path.join(root, "drivers", driver))
        os.symlink(os.path.join(root, "drivers", driver),
                   os.path.join(device, "driver"))
        card = gpu_meter.Card(card_dir)
        card.name, card.label = "GeForce RTX 3070", "N"
        return card

    def test_nvml_readings_fill_sample(self):
        card = self._card("nvidia")
        card._nvml = type("Fake", (), {"sample": lambda self: {
            "gpu_pct": 73.0, "mem_busy_pct": 41.0,
            "vram_used_bytes": 6 << 30, "vram_total_bytes": 8 << 30,
            "power_w": 198.0, "power_cap_w": 220.0,
            "temp_c": 67.0}})()
        out = card.sample(1000.0, {})
        self.assertEqual(out["gpu_pct"], 73.0)
        self.assertEqual(out["power_w"], 198.0)
        self.assertEqual(out["power_cap_w"], 220.0)
        self.assertEqual(out["temp_c"], 67.0)
        self.assertAlmostEqual(out["vram_pct"], 75.0)
        self.assertFalse(out["vram_partial"])

    def test_nouveau_without_nvml_degrades(self):
        card = self._card("nouveau")
        card._nvml = type("Fake", (), {"sample": lambda self: {}})()
        out = card.sample(1000.0, {})
        self.assertIsNone(out["gpu_pct"])
        self.assertIsNone(out["power_w"])


class NouveauHwmonTest(unittest.TestCase):
    """Open-source nouveau: hwmon temp/power + fdinfo load, no NVML."""

    def test_nouveau_hwmon_and_fdinfo(self):
        root = tempfile.mkdtemp()
        card_dir = os.path.join(root, "card0")
        device = os.path.join(card_dir, "device")
        hwmon = os.path.join(device, "hwmon", "hwmon3")
        os.makedirs(os.path.join(device, "power"))
        os.makedirs(hwmon)
        files = {
            os.path.join(device, "vendor"): "0x10de",
            os.path.join(device, "device"): "0x1f82",
            os.path.join(device, "power", "runtime_status"): "active",
            os.path.join(hwmon, "temp1_input"): "54000",
            os.path.join(hwmon, "power1_input"): "35000000",
            os.path.join(hwmon, "power1_cap"): "75000000",
        }
        for path, value in files.items():
            with open(path, "w") as fh:
                fh.write(value + "\n")
        os.makedirs(os.path.join(root, "drivers", "nouveau"))
        os.symlink(os.path.join(root, "drivers", "nouveau"),
                   os.path.join(device, "driver"))
        card = gpu_meter.Card(card_dir)
        card.name, card.label = "GeForce GTX 1650", "N"
        card._nvml = type("Fake", (), {"sample": lambda self: {}})()
        fdinfo = {card.pci_address: {
            "vram_used_bytes": 1 << 30,
            "engines_ns": {"gr": 0}}}
        card.sample(1000.0, fdinfo)
        fdinfo[card.pci_address]["engines_ns"]["gr"] = 400_000_000
        out = card.sample(1001.0, fdinfo)
        self.assertEqual(out["temp_c"], 54.0)
        self.assertEqual(out["power_w"], 35.0)
        self.assertEqual(out["power_cap_w"], 75.0)
        self.assertEqual(out["gpu_pct"], 40.0)
        self.assertTrue(out["vram_partial"])
