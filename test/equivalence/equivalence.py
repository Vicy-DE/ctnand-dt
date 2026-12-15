#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""equivalence.py - is the NEW Cubietruck system equivalent to the PROVEN one?

PROVEN: Armbian 6.18 DTB + BSP NAND overlay, Armbian current-sunxi 6.18.38
        (or 6.18.35), the firmware on the proven rootfs.
NEW:    Debian 13's sun7i-a20-cubietruck.dtb + ctnand.dtbo, Debian armmp
        6.12.121, firmware-brcm80211.

Every item gets one status:
  PASS             equivalent
  INTENDED         differs on purpose: the NAND stack (BSP driver + loop/ext4
                   -> sunxi_nand + mlcguard + UBI/UBIFS)
  DRIFT            differs, and the analysis says it has no effect on a
                   peripheral that worked (naming, version, built-in vs.
                   module loaded by udev)
  REGRESSION-RISK  differs in a way that may break something that worked, or
                   cannot be shown equivalent without the board
  SKIP             not compared: an optional, local-only input was not given

Run through equivalence.sh (make equivalence); see README.md.
Exit status: 0 no REGRESSION-RISK, or every one is accepted in the file given
with --accepted-risks (risks.py); 1 a REGRESSION-RISK that is new or changed
(without --accepted-risks: any); 2 could not run.
Python standard library only; nothing is executed or loaded.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import risks  # noqa: E402
from fdt import FDT, FdtError, Node, references, rendered_props  # noqa: E402

PASS, INTENDED, DRIFT, RISK = "PASS", "INTENDED", "DRIFT", "REGRESSION-RISK"
RANK = {PASS: 0, INTENDED: 1, DRIFT: 2, RISK: 3}
SKIP = "SKIP"       # outside the ranking: says nothing about equivalence

# A provider is (kind, name, compatible): kind is "built-in", "module",
# "out-of-tree" or "core".
Provider = Tuple[str, str, str]
Finding = Tuple[str, str]       # (status, explanation)


class InputError(Exception):
    """An input of the test is missing or unreadable."""


def worst(statuses: Iterable[str], default: str = PASS) -> str:
    out = default
    for s in statuses:
        if RANK[s] > RANK[out]:
            out = s
    return out


NFC = "/soc/nand-controller@1c03000"
PIO = "/soc/pinctrl@1c20800"
WIFI = "/soc/mmc@1c12000/wifi@1"

# ---------------------------------------------------------------------------
# Explained device-tree differences. Anything not matched here and not NAND
# is a REGRESSION-RISK, so a new Debian DTB cannot slip a change through.
# (path regex, property regex, status, explanation)

KNOWN_PROPS = [
    (r"^/aliases$", r"^serial2$", DRIFT,
     "Armbian patch arm-dts-sun7i-a20-cubietruck-add-alias-uart2 (fixes the "
     "number of uart2). uart2 carries the AP6210 Bluetooth as a serdev "
     "device (child node 'bluetooth', identical in both), which has no tty "
     "name; nothing of the proven peripherals uses ttyS2"),
    (r"^/leds/led-3$", r"^linux,default-trigger$", DRIFT,
     "Armbian patch arm-dts-sun7i-a20-cubietruck-green-LED-mmc0-default-trigger: "
     "the green LED blinked on SD card access; in the new DT it starts off. "
     "Cosmetic; settable at run time via /sys/class/leds/*/trigger"),
    (r"^/soc/mmc@1c12000/wifi@1$", r"^interrupt(s|-parent|-names)$", RISK,
     "The proven DTB carries Armbian patch "
     "arm-dts-sun7i-a20-cubietruck-disable-oob-irq-brcm-wifi (Hans de Goede, "
     "Debian bug #908438): the proven WiFi ran with SDIO in-band interrupts. "
     "Debian's DTB gives brcmfmac the out-of-band host-wake IRQ on PH10, a "
     "path the proven system never used. The failure the patch worked around "
     "('brcmf_sdio_bus_rxctl: resumed on timeout', 'dongle is not "
     "responding: err=-110' until a power cycle) was fixed upstream by "
     "8c8e60fb86a9 (5.6, present in 6.12: bcmsdh.c routes the 43362 GPIO to "
     "the SDIO core), so it is expected to work, but it is unproven on these "
     "boards. An overlay cannot delete properties; see README.md for options"),
    (r"^/soc/i2c@1c2ac00/pmic@34/regulators/dcdc2$", r"^regulator-ramp-delay$", INTENDED,
     "ctnand.dtbo fragment@2: vdd-cpu ramp delay. Neither DTB has one, so "
     "AXP209 reg 0x25 stays 0x00 and cpufreq-dt switches the clock right "
     "after raising the voltage; the new system reproduced silent stops by "
     "312<->960 MHz switching alone. 1000 uV/us: the AXP209 ramps at 1.6 "
     "mV/us and the regulator core waits 400 us for 1.0 -> 1.4 V"),
]
KNOWN_NODES = [
    (r"^/soc/i2c@1c2ac00/pmic@34/led$", DRIFT,
     "AXP209 CHGLED node, added to axp209.dtsi after 6.12; status "
     "'disabled' in the proven DTB, so it never had a driver bound"),
]


def classify_prop(path: str, prop: str) -> Finding:
    for pr, pp, st, why in KNOWN_PROPS:
        if re.search(pr, path) and re.search(pp, prop):
            return st, why
    return RISK, "unexplained difference"


def classify_node(path: str) -> Optional[Finding]:
    for pr, st, why in KNOWN_NODES:
        if re.search(pr, path):
            return st, why
    return None


# ---------------------------------------------------------------------------
# A20 port C, pinctrl-sun4i-a10.c of Linux 6.12: function "nand0" is mux 2 on
# every one of PC0-PC22 and PC24.

PC_SIGNAL = {0: "NWE", 1: "NALE", 2: "NCLE", 3: "NCE1", 4: "NCE0", 5: "NRE#",
             6: "NRB0", 7: "NRB1", 8: "NDQ0", 9: "NDQ1", 10: "NDQ2",
             11: "NDQ3", 12: "NDQ4", 13: "NDQ5", 14: "NDQ6", 15: "NDQ7",
             16: "NWP", 17: "NCE2", 18: "NCE3", 19: "NCE4", 20: "NCE5",
             21: "NCE6", 22: "NCE7", 23: "(spi0 CS0, no NAND function)",
             24: "NDQS"}
# Port C bits the BSP driver writes itself (NAND_PIORequest() in
# nand_osal_for_linux.c: 0x22222222 to PC_CFG0 at 0x01c20848 and PC_CFG1 at
# 0x01c2084c), on top of whatever the DT pinctrl state did.
BSP_DRIVER_PC = set(range(0, 16))
# U-Boot 2023.01 nand_pinmux_setup() (board/sunxi/board.c), sun7i
UBOOT_PC = set(range(0, 23)) | {24}
CHIP_PINS = {0, 1, 2, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14, 15, 16}  # CE0/RB0 chip

# ---------------------------------------------------------------------------
# Kernel configuration, per peripheral. group "nand" = the root storage path,
# whose change is intended.

KCONFIG = [
    ("NAND / root storage", "nand", [
        "MTD", "MTD_NAND_CORE", "MTD_RAW_NAND", "MTD_NAND_SUNXI", "MTD_OF_PARTS",
        "MTD_CMDLINE_PARTS",
        "MTD_PARTITIONED_MASTER", "MTD_UBI", "MTD_UBI_BLOCK", "UBIFS_FS",
        "UBIFS_FS_LZO", "UBIFS_FS_ZLIB", "UBIFS_FS_ZSTD", "CRYPTO_LZO",
        "CRYPTO_DEFLATE", "CRYPTO_ZSTD", "BLK_DEV_LOOP", "EXT4_FS", "OF_OVERLAY"]),
    ("Boot and SoC core", "core", [
        "BLK_DEV_INITRD", "MODULES", "DEVTMPFS", "PINCTRL_SUN4I_A10",
        "SUN4I_A10_CCU", "SUNXI_NMI_INTC", "SUN4I_TIMER", "SUN5I_HSTIMER",
        "SUNXI_SRAM", "DMA_SUN4I", "NVMEM_SUNXI_SID"]),
    ("Serial console", "console", ["SERIAL_8250", "SERIAL_8250_DW", "SERIAL_8250_CONSOLE"]),
    ("Watchdog / reboot", "wdt", ["WATCHDOG", "SUNXI_WATCHDOG"]),
    ("Ethernet (gmac + RTL8211E)", "eth", [
        "STMMAC_ETH", "STMMAC_PLATFORM", "DWMAC_SUNXI", "PHYLIB", "PHYLINK",
        "OF_MDIO", "REALTEK_PHY"]),
    ("WiFi (mmc3 + AP6210/BCM43362)", "wifi", [
        "MMC", "MMC_SUNXI", "PWRSEQ_SIMPLE", "CFG80211", "RFKILL",
        "WLAN_VENDOR_BROADCOM", "BRCMUTIL", "BRCMFMAC", "BRCMFMAC_SDIO",
        "FW_LOADER", "FW_LOADER_USER_HELPER", "FW_LOADER_USER_HELPER_FALLBACK"]),
    ("SD card (mmc0)", "sd", ["MMC_BLOCK"]),
    ("SATA", "sata", [
        "ATA", "SATA_HOST", "SATA_AHCI_PLATFORM", "AHCI_SUNXI", "SCSI",
        "BLK_DEV_SD"]),
    ("USB (OTG, EHCI, OHCI)", "usb", [
        "USB", "USB_EHCI_HCD", "USB_EHCI_HCD_PLATFORM", "USB_OHCI_HCD",
        "USB_OHCI_HCD_PLATFORM", "USB_MUSB_HDRC", "USB_MUSB_SUNXI",
        "PHY_SUN4I_USB", "NOP_USB_XCEIV", "EXTCON", "USB_STORAGE"]),
    ("AXP209 PMIC", "axp", [
        "I2C_MV64XXX", "MFD_AXP20X", "MFD_AXP20X_I2C", "REGULATOR_AXP20X",
        "REGULATOR_FIXED_VOLTAGE", "AXP20X_POWER", "BATTERY_AXP20X",
        "CHARGER_AXP20X", "AXP20X_ADC", "INPUT_AXP20X_PEK", "PINCTRL_AXP209",
        "IIO", "SENSORS_IIO_HWMON"]),
    ("RTC", "rtc", ["RTC_CLASS", "RTC_DRV_SUNXI", "RTC_HCTOSYS"]),
    ("LEDs", "leds", [
        "NEW_LEDS", "LEDS_CLASS", "LEDS_GPIO", "LEDS_TRIGGERS",
        "LEDS_TRIGGER_HEARTBEAT"]),
    ("I2C", "i2c", ["I2C", "I2C_CHARDEV", "I2C_MV64XXX"]),
    ("cpufreq", "cpufreq", [
        "CPU_FREQ", "CPUFREQ_DT", "CPUFREQ_DT_PLATDEV",
        "CPU_FREQ_DEFAULT_GOV_ONDEMAND", "CPU_FREQ_DEFAULT_GOV_SCHEDUTIL",
        "CPU_FREQ_DEFAULT_GOV_PERFORMANCE", "CPU_FREQ_GOV_ONDEMAND",
        "CPU_FREQ_GOV_SCHEDUTIL", "ARM_ALLWINNER_SUN50I_CPUFREQ_NVMEM"]),
    ("Thermal", "thermal", [
        "THERMAL", "THERMAL_OF", "CPU_THERMAL", "THERMAL_DEFAULT_GOV_STEP_WISE",
        "THERMAL_DEFAULT_GOV_FAIR_SHARE", "THERMAL_GOV_STEP_WISE",
        "THERMAL_GOV_FAIR_SHARE", "TOUCHSCREEN_SUN4I", "MFD_SUN4I_GPADC",
        "SUN4I_GPADC"]),
    ("Bluetooth (in the DT, not among the proven peripherals)", "bt", [
        "BT", "BT_HCIUART", "BT_HCIUART_SERDEV", "BT_HCIUART_BCM",
        "SERIAL_DEV_BUS"]),
]
KCONFIG_NOTES = {
    "OF_OVERLAY": (INTENDED, "no run-time overlays: U-Boot applies ctnand.dtbo "
                   "(extlinux fdtoverlays) or the kernel hook merges it with "
                   "fdtoverlay; the proven system also merged its overlay "
                   "offline (ctnand-write-boot)"),
    "BLK_DEV_LOOP": (INTENDED, "proven root path only (BSP /dev/nand -> loop -> ext4)"),
    "EXT4_FS": (INTENDED, "proven root path only (BSP /dev/nand -> loop -> ext4); "
                "the new root is UBIFS"),
    "PWRSEQ_SIMPLE": (DRIFT, "built in now: removes the HANDOFF B.10 trap "
                      "(without pwrseq_simple.ko the SDIO host mmc3 defer-probed "
                      "forever)"),
    "SUNXI_WATCHDOG": (DRIFT, "the only restart handler on the A20 (U-Boot's "
                       "PSCI has no SYSTEM_RESET): 'reboot' and panic=N need "
                       "sunxi_wdt loaded. Proven: built in. New: module, in the "
                       "initramfs with MODULES=most, NOT with MODULES=dep"),
    "ARM_ALLWINNER_SUN50I_CPUFREQ_NVMEM": (DRIFT, "H6 speed-bin driver, never "
                                           "used on the A20 (cpufreq-dt with "
                                           "operating-points)"),
    "SUN4I_GPADC": (DRIFT, "second driver for the rtp node "
                    "(allwinner,sun5i-a13-ts): in the proven kernel both "
                    "sun4i-gpadc and sun4i-ts (TOUCHSCREEN_SUN4I) match it and "
                    "udev loads both; the new kernel has only sun4i-ts, which "
                    "provides the thermal sensor the cpu-thermal zone uses"),
    "MTD_RAW_NAND": (INTENDED, "raw NAND core for mainline sunxi_nand"),
    "MTD_CMDLINE_PARTS": (INTENDED, "no mtdparts= parser in the new kernel; the "
                          "partitions come from the DT (ctnand.dtbo, ofpart)"),
    "FW_LOADER_USER_HELPER": (DRIFT, "user-space fallback of request_firmware; "
                              "the proven firmware was read directly from "
                              "/lib/firmware, which the new kernel does too"),
    "FW_LOADER_USER_HELPER_FALLBACK": (DRIFT, "see FW_LOADER_USER_HELPER"),
    "THERMAL_DEFAULT_GOV_FAIR_SHARE": (DRIFT, "default governor of the cpu-thermal "
                                       "zone: fair_share (proven) -> step_wise "
                                       "(new); both throttle cpu0 through the "
                                       "cooling map from the 75 C passive trip; "
                                       "switchable in /sys/class/thermal/*/policy"),
    "THERMAL_DEFAULT_GOV_STEP_WISE": (DRIFT, "see THERMAL_DEFAULT_GOV_FAIR_SHARE"),
    "MFD_SUN4I_GPADC": (DRIFT, "see SUN4I_GPADC"),
    "CPU_FREQ_GOV_ONDEMAND": (DRIFT, "the proven default governor; a module now, "
                              "loaded when it is selected"),
    "I2C_CHARDEV": (DRIFT, "/dev/i2c-N needs i2c-dev, which udev does not load: "
                    "list it in /etc/modules-load.d if user space uses /dev/i2c-*"),
    "CPU_FREQ_DEFAULT_GOV_ONDEMAND": (DRIFT, "default governor; both kernels "
                                      "have ondemand and schedutil available"),
    "CPU_FREQ_DEFAULT_GOV_SCHEDUTIL": (DRIFT, "default governor; both kernels "
                                       "have ondemand and schedutil available"),
    "CPU_FREQ_DEFAULT_GOV_PERFORMANCE": (DRIFT, "default governor"),
}


def read_text(path: str) -> str:
    try:
        with open(path) as f:
            return f.read()
    except OSError as e:
        raise InputError("%s: %s (run fetch-inputs.sh)" % (path, e.strerror)) from e


def read_config(path: str) -> Dict[str, str]:
    """CONFIG_ symbol (without the prefix) -> y, m, n or its value."""
    vals = {}
    for line in read_text(path).split("\n"):
        m = re.match(r"^CONFIG_([A-Za-z0-9_]+)=(.*)$", line)
        if m:
            vals[m.group(1)] = m.group(2).strip('"')
            continue
        m = re.match(r"^# CONFIG_([A-Za-z0-9_]+) is not set", line)
        if m:
            vals[m.group(1)] = "n"
    return vals


def tristate(cfg: Dict[str, str], sym: str) -> str:
    v = cfg.get(sym)
    if v is None:
        return "-"
    return v


# Notes for options that are the same in both kernels but behave differently
KCONFIG_SAME_NOTES = {
    "REALTEK_PHY": (DRIFT, "the RTL8211E's driver. Proven: stmmac was built in "
                    "and probed before the root file system, so the PHY was "
                    "first bound to 'Generic PHY' (HANDOFF B.10). New: stmmac is "
                    "a module loaded from the root file system, so udev can load "
                    "realtek.ko from the PHY's mdio alias first. For phy-mode "
                    "rgmii-id (both DTs) realtek.ko switches the RTL8211E's TX "
                    "and RX delays on; the generic driver left them as strapped, "
                    "and the proven link worked, so the straps select the same"),
}


def kconfig_status(sym: str, group: str, p: str, n: str) -> Finding:
    p_on, n_on = p in ("y", "m"), n in ("y", "m")
    if p == n and sym in KCONFIG_SAME_NOTES:
        return KCONFIG_SAME_NOTES[sym]
    if p == n or (not p_on and not n_on):
        return PASS, ""
    if group == "nand" and sym not in KCONFIG_NOTES:
        return INTENDED, "NAND stack"
    if sym in KCONFIG_NOTES:
        return KCONFIG_NOTES[sym]
    if p_on and not n_on:
        return RISK, "enabled in the proven kernel, missing in the new one"
    if p == "y" and n == "m":
        return DRIFT, "built in -> module; loaded by udev from the root filesystem"
    if p == "m" and n == "y":
        return DRIFT, "module -> built in"
    return DRIFT, "only in the new kernel"


# ---------------------------------------------------------------------------
# Kernel index (modindex.py)

def read_tsv(path: str, columns: int) -> List[List[str]]:
    """Rows of a tab-separated index file, padded to columns fields."""
    return [(line.split("\t", columns - 1) + [""] * columns)[:columns]
            for line in read_text(path).split("\n") if line]


@dataclass
class Module:
    path: str
    deps: List[str]
    firmware: List[str]
    softdep: str


class Kernel:
    """One kernel as fetch-inputs.sh left it: config, kver and modindex.py's index."""

    def __init__(self, label: str, d: str) -> None:
        self.label = label
        self.dir = d
        self.kver = read_text(os.path.join(d, "kver")).strip()
        self.config = read_config(os.path.join(d, "config"))
        ix = os.path.join(d, "index")
        self.modules: Dict[str, Module] = {}
        for name, path, deps, fw, soft in read_tsv(os.path.join(ix, "modules.tsv"), 5):
            self.modules[name] = Module(path, [x for x in deps.split(",") if x],
                                        [x for x in fw.split(";") if x], soft)
        self.aliases = [(n, a) for n, a in read_tsv(os.path.join(ix, "aliases.tsv"), 2)]
        self.builtin = set(read_text(os.path.join(ix, "builtin.txt")).split())
        self.builtin_aliases = [
            (n, a) for n, a in read_tsv(os.path.join(ix, "builtin-aliases.tsv"), 2)]
        self.image_ofids = set(read_text(os.path.join(ix, "image-ofids.txt")).split("\n")) - {""}
        self.image_info = read_text(os.path.join(ix, "image.txt")).strip()

    def of_provider(self, compat: str) -> Optional[Tuple[str, str]]:
        """('built-in', names) / ('module', names) / None for one compatible;
        names lists every driver that matches (udev loads all of them)."""
        pat = re.compile(r"^of:N\*T\*C%s(C\*)?$" % re.escape(compat))
        b = sorted({name for name, a in self.builtin_aliases if pat.match(a)})
        if b:
            return ("built-in", ", ".join(b))
        if compat in self.image_ofids:
            return ("built-in", "kernel image")
        m = sorted({name for name, a in self.aliases if pat.match(a)})
        if m:
            return ("module", ", ".join(m))
        return None

    def alias_provider(self, alias_glob: str) -> Optional[Tuple[str, str]]:
        for name, a in self.aliases:
            if a == alias_glob:
                return ("module", name)
        for name, a in self.builtin_aliases:
            if a == alias_glob:
                return ("built-in", name)
        return None

    def closure(self, names: Iterable[str]) -> List[str]:
        """names and everything they depend on (modules.dep order)."""
        out: List[str] = []
        todo = list(names)
        while todo:
            m = todo.pop(0)
            if m in out:
                continue
            out.append(m)
            if m in self.modules:
                todo.extend(self.modules[m].deps)
        return out

    def kind(self, name: str) -> Optional[str]:
        if name in self.builtin:
            return "built-in"
        if name in self.modules:
            return "module"
        return None


# Devices whose driver is not found through an of: alias
SPECIAL_PROVIDER = {
    # brcmfmac binds to the SDIO function by vendor/device id; the DT node
    # only carries board data. 0x02d0:0xa962 = BCM43362.
    "brcm,bcm4329-fmac": ("alias", "sdio:c*v02D0dA962*"),
}
OUT_OF_TREE = {
    "allwinner,sun7i-a20-nand-bsp":
        "sunxi_nand.ko of sunxi-nand-bsp-modules (out-of-tree BSP port)",
}
CORE_COMPAT = {
    "arm,cortex-a7": "CPU node, no driver",
    "allwinner,sun7i-a20": "machine compatible",
}


def provider(kernel: Kernel, compats: Sequence[str]) -> Optional[Provider]:
    for c in compats:
        if c in OUT_OF_TREE:
            return ("out-of-tree", OUT_OF_TREE[c], c)
        if c in SPECIAL_PROVIDER:
            p = kernel.alias_provider(SPECIAL_PROVIDER[c][1])
            if p:
                return (p[0], p[1], c)
            continue
        p = kernel.of_provider(c)
        if p:
            return (p[0], p[1], c)
    for c in compats:
        if c in CORE_COMPAT:
            return ("core", CORE_COMPAT[c], c)
    return None


def fmt_provider(p: Optional[Provider]) -> str:
    if p is None:
        return "none"
    kind, name, _c = p
    if kind == "built-in":
        return "built-in" + ("" if name == "kernel image" else " (%s)" % name)
    if kind == "module":
        return "module %s" % name
    return name


# ---------------------------------------------------------------------------
# Report

@dataclass
class Row:
    item: str
    status: str
    proven: str = ""
    new: str = ""
    note: str = ""
    key: str = ""                   # "<section id>:<name>", see risks.py
    facts: Tuple[str, ...] = ()     # what a risk's fingerprint covers

    def as_risk(self) -> risks.Found:
        return risks.Found(self.key, risks.fingerprint(self.key, self.facts),
                           self.item, self.proven, self.new, self.note)


@dataclass
class Section:
    id: str
    title: str
    intro: str = ""
    rows: List[Row] = field(default_factory=list)


SUMMARY = "summary"     # its rows repeat the others: not counted, not gated


class Report:
    def __init__(self) -> None:
        self.sections: List[Section] = []

    def section(self, sid: str, title: str, intro: str = "") -> None:
        self.sections.append(Section(sid, title, intro))

    def add(self, item: str, status: str, proven: str = "", new: str = "", note: str = "",
            key: Optional[str] = None, facts: Optional[Sequence[str]] = None) -> None:
        """Add a row to the current section. key names the row in
        accepted-risks.ini (default: item); facts is what its fingerprint
        covers (default: the proven and the new column)."""
        if status not in RANK and status != SKIP:
            raise ValueError("unknown status %r" % status)
        sec = self.sections[-1]
        sec.rows.append(Row(item, status, proven, new, note,
                            "%s:%s" % (sec.id, item if key is None else key),
                            (proven, new) if facts is None else tuple(facts)))

    def rows(self, status: Optional[str] = None) -> Iterator[Row]:
        """The rows of every section but the summary."""
        for s in self.sections:
            if s.id != SUMMARY:
                yield from (r for r in s.rows if status in (None, r.status))

    def counts(self) -> Dict[str, int]:
        c = {k: 0 for k in (*RANK, SKIP)}
        for r in self.rows():
            c[r.status] += 1
        return c

    def result_line(self) -> str:
        c = self.counts()
        return ", ".join("%d %s" % (c[k], k) for k in c if k != SKIP or c[k])

    def text(self) -> str:
        out = []
        for s in self.sections:
            out.append("\n== %s" % s.title)
            for r in s.rows:
                line = "%-15s  %s" % (r.status, r.item)
                if r.status != PASS and (r.proven or r.new):
                    line += "  [proven: %s | new: %s]" % (r.proven or "-", r.new or "-")
                if r.note and r.status != PASS:
                    line += "  -- " + r.note
                out.append(line)
        return "\n".join(out) + "\n"

    def markdown(self, header: str) -> str:
        def cell(x: str) -> str:
            if not x:
                return ""
            x = str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            return x.replace("|", "\\|").replace("\n", "<br>")
        out = [header]
        for s in self.sections:
            out.append("\n## %s\n" % s.title)
            if s.intro:
                out.append(s.intro + "\n")
            out.append("| Item | Proven | New | Status | Note |")
            out.append("|---|---|---|---|---|")
            for r in s.rows:
                out.append("| %s | %s | %s | %s | %s |" % (
                    cell(r.item), cell(r.proven), cell(r.new),
                    "**%s**" % r.status if r.status == RISK else r.status,
                    cell(r.note)))
        return "\n".join(out) + "\n"


@dataclass
class Results:
    """What the summary section needs from the detailed ones."""
    dt: Dict[str, str] = field(default_factory=dict)            # node path -> status
    drv: Dict[str, Tuple[str, Optional[Provider], Optional[Provider]]] = field(
        default_factory=dict)                                   # node path -> status, drivers
    kconfig: Dict[str, List[str]] = field(default_factory=dict)  # group -> statuses
    initramfs: List[Tuple[str, str]] = field(default_factory=list)  # (module, status)
    fw_status: str = PASS


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def short(s: object, n: int = 90) -> str:
    s = str(s)
    return s if len(s) <= n else s[:n - 3] + "..."


# ---------------------------------------------------------------------------
# 1. Device tree

def pin_refs(fdt: FDT) -> Dict[str, Set[str]]:
    """group path -> set of enabled nodes that reference it via pinctrl-N"""
    refs: Dict[str, Set[str]] = {}
    for n in fdt.walk():
        if not fdt.enabled(n):
            continue
        for prop, tgt in references(fdt, n):
            if prop.startswith("pinctrl-"):
                refs.setdefault(tgt.path, set()).add(n.path)
    return refs


def is_pin_group(fdt: FDT, node: Node) -> bool:
    return node.parent is not None and node.parent.path == PIO and (
        "pins" in node.props or "groups" in node.props)


def dt_section(rep: Report, P: FDT, N: FDT, results: Results) -> None:
    rep.section(
        "dt", "1. Device tree, node by node",
        "Merged proven DTB (Armbian 6.18 + BSP NAND overlay) against merged "
        "new DTB (Debian 6.12 + ctnand.dtbo). Every node that is enabled in "
        "either tree is compared property by property; phandle references are "
        "compared by the path of the node they point to, and `phandle` "
        "properties themselves are ignored (Armbian builds with `-@`, Debian "
        "does not, so the numbers differ). Nodes disabled in both trees are "
        "counted, not listed.")
    pref, nref = pin_refs(P), pin_refs(N)
    nand_groups = {t for t, users in list(pref.items()) + list(nref.items()) if NFC in users}
    order, seen = [], set()
    for F in (N, P):
        for n in F.walk():
            if n.path not in seen:
                seen.add(n.path)
                order.append(n.path)
    both_disabled = 0
    unref_groups: Dict[str, List[str]] = {"proven": [], "new": []}
    for path in order:
        if path == "/__symbols__" or path.startswith("/__symbols__/"):
            continue
        a, b = P.get(path), N.get(path)
        nand = path == NFC or path.startswith(NFC + "/") or path in nand_groups
        if a is None or b is None:
            F, x, side = (P, a, "proven") if a is not None else (N, b, "new")
            par = x.parent
            if par is not None and par.path != "/" and \
                    (P.get(par.path) is None or N.get(par.path) is None):
                continue    # reported with its parent
            if nand:
                st, why = INTENDED, "NAND: %s" % (
                    "pin group of the BSP overlay" if side == "proven" and is_pin_group(F, x) else
                    "pin group of ctnand.dtbo" if is_pin_group(F, x) else
                    "chip and partition nodes of ctnand.dtbo")
                rep.add(path, st, "present" if a is not None else "absent",
                        "present" if b is not None else "absent", why)
                results.dt[path] = st
                continue
            if is_pin_group(F, x):
                refs = (pref if side == "proven" else nref).get(path)
                if not refs:
                    unref_groups[side].append(x.name)
                    continue
            known = classify_node(path)
            en = F.enabled(x)
            if known:
                st, why = known
            elif not en:
                st, why = DRIFT, "exists only in the %s DT, disabled there" % side
            else:
                st, why = RISK, "enabled node only in the %s DT" % side
            rep.add(path, st, "present%s" % ("" if a is None or P.enabled(a) else " (disabled)")
                    if a is not None else "absent",
                    "present%s" % ("" if b is None or N.enabled(b) else " (disabled)")
                    if b is not None else "absent", why)
            results.dt[path] = st
            continue
        ea, eb = P.enabled(a), N.enabled(b)
        if not ea and not eb:
            both_disabled += 1
            continue
        ra, rb = rendered_props(P, a), rendered_props(N, b)
        for r in (ra, rb):
            r.pop("phandle", None)
            r.pop("linux,phandle", None)
        diffs = [k for k in sorted(set(ra) | set(rb)) if ra.get(k) != rb.get(k)]
        if ea != eb:
            st = INTENDED if nand else (RISK if ea else DRIFT)
            why = "status: %s -> %s" % ("okay" if ea else "disabled", "okay" if eb else "disabled")
            rep.add(path, st, "enabled" if ea else "disabled", "enabled" if eb else "disabled",
                    why + ("; NAND controller enabled by ctnand.dtbo" if nand else ""))
            results.dt[path] = st
            continue
        if not diffs:
            rep.add(path, PASS, "%d properties" % len(ra), "identical",
                    "compatible %s" % ra["compatible"] if "compatible" in ra else "")
            results.dt[path] = PASS
            continue
        sts, notes, pv, nv = [], [], [], []
        for k in diffs:
            if nand:
                st, why = INTENDED, "NAND"
            else:
                st, why = classify_prop(path, k)
            sts.append(st)
            if why not in notes:
                notes.append(why)
            pv.append("%s = %s" % (k, short(ra.get(k, "(absent)"))))
            nv.append("%s = %s" % (k, short(rb.get(k, "(absent)"))))
        st = worst(sts)
        if nand:
            notes = ["NAND: BSP driver (compatible allwinner,sun7i-a20-nand-bsp, "
                     "pin groups of the BSP overlay) -> mainline sunxi_nand with "
                     "ctnand.dtbo's pin groups, chip and partitions"]
        rep.add(path, st, "\n".join(pv), "\n".join(nv), "; ".join(notes))
        results.dt[path] = st
    rep.add("%d nodes disabled in both DTs" % both_disabled, PASS, "disabled", "disabled",
            "not compared further: no driver binds to them in either system")
    for side in ("proven", "new"):
        if unref_groups[side]:
            rep.add("%d pin groups only in the %s DT" % (len(unref_groups[side]), side), DRIFT,
                    "present" if side == "proven" else "absent",
                    "present" if side == "new" else "absent",
                    "group definitions that %s; no enabled node references them, and a "
                    "pin group has no effect until a device's pinctrl-N names it: %s"
                    % ("sun7i-a20.dtsi gained after 6.12" if side == "proven"
                       else "6.18 dropped", ", ".join(sorted(unref_groups[side]))))
    has_sym = (P.get("/__symbols__") is not None, N.get("/__symbols__") is not None)
    if has_sym[0] != has_sym[1]:
        rep.add("/__symbols__", DRIFT, "present" if has_sym[0] else "absent",
                "present" if has_sym[1] else "absent",
                "Armbian builds DTBs with -@, Debian without. Only overlay "
                "application uses it; ctnand.dtbo uses target-path, and the new "
                "kernel has CONFIG_OF_OVERLAY off")


def pinmux_section(rep: Report, P: FDT, N: FDT) -> None:
    rep.section(
        "pinmux", "2. NAND pin multiplexing (port C)",
        "Function per pin. Proven DT = the BSP overlay's pin groups (applied by "
        "the pinctrl core before the BSP driver probes); BSP driver = what "
        "`NAND_PIORequest()` wrote on top (0x22222222 to PC_CFG0 0x01c20848 and "
        "PC_CFG1 0x01c2084c = PC0-PC15 function 2); New DT = ctnand.dtbo's "
        "groups. U-Boot 2023.01's `nand_pinmux_setup()` muxes PC0-PC22 and PC24 "
        "to NAND before either kernel starts, and Linux leaves unclaimed pins "
        "as they are. Function `nand0` is mux 2 on every port C pin "
        "(pinctrl-sun4i-a10.c).")

    def dt_funcs(F: FDT) -> Dict[int, Tuple[str, str]]:
        out = {}
        nfc = F.get(NFC)
        for prop, tgt in references(F, nfc):
            if not prop.startswith("pinctrl-"):
                continue
            pins = F.strings(tgt.props.get("pins", b"")) or []
            func = F.str_prop(tgt, "function", "?")
            for p in pins:
                m = re.match(r"^PC(\d+)$", p)
                if m:
                    out[int(m.group(1))] = (func, tgt.name)
        return out
    pdt, ndt = dt_funcs(P), dt_funcs(N)
    # pins shared with other groups whose users are enabled
    conflicts = []
    for F, label in ((N, "new"), (P, "proven")):
        for n in F.walk():
            if not F.enabled(n) or n.path == NFC:
                continue
            for prop, tgt in references(F, n):
                if prop.startswith("pinctrl-"):
                    for p in F.strings(tgt.props.get("pins", b"")) or []:
                        m = re.match(r"^PC(\d+)$", p)
                        if m and int(m.group(1)) in (pdt if label == "proven" else ndt):
                            conflicts.append("%s: %s (%s) also used by enabled %s"
                                             % (label, p, tgt.name, n.path))
    for pc in range(0, 25):
        pd = pdt.get(pc)
        proven_eff = "nand0" if pc in BSP_DRIVER_PC else (pd[0] if pd else None)
        nd = ndt.get(pc)
        new_eff = nd[0] if nd else None
        pv = "%s%s" % ("DT %s (%s)" % pd if pd else "DT -",
                       "; driver: nand0" if pc in BSP_DRIVER_PC else "")
        nv = "DT %s (%s)" % nd if nd else "DT - (U-Boot's setting kept)" if pc in UBOOT_PC else "DT -"
        item = "PC%d %s" % (pc, PC_SIGNAL[pc])
        if proven_eff == new_eff:
            st = PASS
            note = "" if new_eff else "not muxed by either kernel%s" % (
                "; U-Boot muxes it to NAND" if pc in UBOOT_PC else "")
        elif pc in (3, 7) and new_eff is None and proven_eff == "nand0":
            st, note = INTENDED, ("second chip select / ready-busy: muxed only by the BSP "
                                  "driver's blanket register write, not by its DT groups. "
                                  "The H27UCG8T2ATR is driven as one chip on CE0/RB0 "
                                  "(nand@0: reg = <0>, allwinner,rb = <0>), so mainline "
                                  "sunxi_nand never asserts NCE1 or samples NRB1")
        elif pc in CHIP_PINS:
            st, note = RISK, "pin of the CE0/RB0 chip muxed differently"
        else:
            st, note = DRIFT, "pin not used by the chip"
        rep.add(item, st, pv, nv, note)
    if conflicts:
        rep.add("pins shared with enabled devices", RISK, "", "", "; ".join(conflicts))
    else:
        rep.add("pins shared with enabled devices", PASS, "none", "none",
                "mmc2-pins (PC6-PC11) overlaps, but mmc@1c11000 is disabled in both")


# ---------------------------------------------------------------------------
# 3. Drivers for every enabled DT node

def driver_section(rep: Report, P: FDT, N: FDT, KP: Kernel, KN: Kernel,
                   results: Results) -> None:
    rep.section(
        "driver", "3. Drivers for the enabled DT nodes",
        "For every enabled node with a compatible: the driver each kernel has "
        "for it. Built-in drivers are found as `of_device_id` entries in the "
        "decompressed kernel image (and in modules.builtin.modinfo where the "
        "kernel records aliases there), modules by their `of:` aliases "
        "(modindex.py). Proven kernel: %s. New kernel: %s." % (KP.kver, KN.kver))
    paths = []
    for F in (P, N):
        for n in F.walk():
            if n.path == "/" or n.path.startswith("/__symbols__"):
                continue
            if "compatible" in n.props and F.enabled(n) and n.path not in paths:
                paths.append(n.path)
    for path in paths:
        a, b = P.get(path), N.get(path)
        ca = P.compatible(a) if a is not None and P.enabled(a) else []
        cb = N.compatible(b) if b is not None and N.enabled(b) else []
        pp = provider(KP, ca) if ca else None
        pn = provider(KN, cb) if cb else None
        nand = path == NFC or path.startswith(NFC + "/")
        if nand:
            st, note = INTENDED, "NAND stack"
            if path == NFC:
                note = ("BSP driver (out of tree) -> mainline sunxi_nand; needed in the "
                        "initramfs (section 5)")
        elif not ca or not cb:
            st, note = DRIFT, "node enabled in one tree only (section 1)"
        elif pp is None and pn is None:
            st, note = PASS, "no driver in either kernel"
        elif pn is None:
            st, note = RISK, "the proven kernel had a driver, the new one has none"
        elif pp is None:
            st, note = DRIFT, "only the new kernel has a driver"
        elif pp[0] == pn[0] or (pp[0] in ("core",) and pn[0] == "core"):
            st, note = PASS, ""
        elif pp[0] == "built-in" and pn[0] == "module":
            st, note = DRIFT, "built-in -> module, loaded by udev from its alias"
        elif pp[0] == "module" and pn[0] == "built-in":
            st, note = DRIFT, "module -> built-in"
        else:
            st, note = DRIFT, ""
        comp = ", ".join(cb or ca)
        rep.add("%s (%s)" % (path, comp), st, fmt_provider(pp), fmt_provider(pn), note,
                key=path)
        results.drv[path] = (st, pp, pn)


# ---------------------------------------------------------------------------
# 4. Kernel configuration

# The kernel the boards ran last; the downloadable 6.18.35 stands in for it.
LAST_PROVEN_KVER = "6.18.38-current-sunxi"


def kconfig_section(rep: Report, KP: Kernel, KN: Kernel, KP_alt: Optional[Kernel],
                    results: Results) -> None:
    rep.section(
        "kconfig", "4. Kernel configuration per peripheral",
        "y = built in, m = module, n = off, - = symbol does not exist in that "
        "kernel. Proven: %s; new: %s." % (KP.kver, KN.kver))
    for title, group, syms in KCONFIG:
        for sym in syms:
            p, n = tristate(KP.config, sym), tristate(KN.config, sym)
            st, note = kconfig_status(sym, group, p if p != "-" else "n", n if n != "-" else "n")
            rep.add("%s: CONFIG_%s" % (title, sym), st, p, n, note, key="CONFIG_" + sym)
            results.kconfig.setdefault(group, []).append(st)
    if KP_alt is not None:
        a, b = KP_alt.config, KP.config
        keys = sorted(set(a) | set(b))
        delta = ["%s: %s -> %s" % (k, a.get(k, "-"), b.get(k, "-")) for k in keys
                 if a.get(k) != b.get(k)]
        st = PASS if all(re.match(r"^AC300_PHY: ", d) for d in delta) else DRIFT
        rep.add("config %s -> %s" % (KP_alt.kver, KP.kver), st, KP_alt.kver, KP.kver,
                "the two proven kernels differ only in: %s (an AC300 PHY is not "
                "on this board)" % "; ".join(delta) if delta else "identical")
    elif KP.kver != LAST_PROVEN_KVER:
        rep.add("config %s -> %s" % (KP.kver, LAST_PROVEN_KVER), SKIP, KP.kver, "not given",
                "the kernel package of %s is no longer served by Armbian and no "
                "local copy was given (fetch-inputs.sh, ARMBIAN_6_18_38_IMAGE_DEB): "
                "this run compares against %s. Recorded result with the package: "
                "the two configs differ only in AC300_PHY"
                % (LAST_PROVEN_KVER, KP.kver))


# ---------------------------------------------------------------------------
# 5. initramfs

# initramfs-tools 0.148.4 (Debian 13), hook-functions auto_add_modules() with
# its default groups "base net ide scsi block ata dasd firewire mmc
# usb_storage fb": module path prefixes it copies (symbol-filtered groups are
# approximated by their directory).
MOST_DIRS = [
    "drivers/bus/", "drivers/clk/", "drivers/devfreq/", "drivers/dma/",
    "drivers/extcon/", "drivers/gpio/", "drivers/hwspinlock/",
    "drivers/interconnect/", "drivers/i2c/busses/", "drivers/i2c/muxes/",
    "drivers/mailbox/", "drivers/memory/", "drivers/mfd/", "drivers/nvmem/",
    "drivers/pci/controller/", "drivers/phy/", "drivers/platform/chrome/",
    "drivers/power/", "drivers/pinctrl/", "drivers/regulator/",
    "drivers/reset/", "drivers/rpmsg/", "drivers/soc/", "drivers/spi/",
    "drivers/spmi/", "drivers/usb/phy/", "drivers/watchdog/", "drivers/rtc/",
    "drivers/input/keyboard/", "drivers/input/serio/", "drivers/tty/serial/",
    "drivers/usb/host/", "drivers/usb/musb/", "drivers/usb/dwc2/",
    "drivers/usb/dwc3/", "drivers/usb/chipidea/", "drivers/usb/storage/",
    "drivers/mmc/", "drivers/net/ethernet/", "drivers/net/mdio/",
    "drivers/net/phy/", "drivers/ata/", "drivers/scsi/", "drivers/block/",
]
# hidden_dep_add_modules(): modules initramfs-tools adds when ubifs is present
UBIFS_HIDDEN = ["deflate", "zlib", "lzo"]


def most_includes(kernel: Kernel, name: str) -> bool:
    m = kernel.modules.get(name)
    if m is None:
        return False
    rel = m.path
    rel = rel[len("kernel/"):] if rel.startswith("kernel/") else rel
    return any(rel.startswith(d) for d in MOST_DIRS)


def initramfs_section(rep: Report, N: FDT, KP: Kernel, KN: Kernel,
                      results: Results) -> None:
    rep.section(
        "initramfs", "5. initramfs (Debian initramfs-tools 0.148.4)",
        "What the new kernel needs before the root filesystem is mounted. The "
        "root is UBIFS on UBI on mlcguard's MTD `rootfs` on raw NAND, so the "
        "NAND controller, its DT suppliers, the partition parser, UBI, UBIFS "
        "and UBIFS's compressors must be in the initramfs. `most` = "
        "MODULES=most (Debian's default: auto_add_modules), `dep` = "
        "MODULES=dep (only what the running root needs: for UBIFS just "
        "`ubifs` and its dependencies). A module added through "
        "/etc/initramfs-tools/modules is also loaded at boot; `ubi` must not "
        "be loaded that way (see README.md).")
    # DT supplier closure of the NAND controller
    nfc = N.get(NFC)
    if nfc is None:
        raise InputError("%s: no %s" % (N.path, NFC))
    sup_nodes: List[Node] = []
    todo = [nfc]
    while todo:
        n = todo.pop(0)
        for prop, t in references(N, n):
            node = t
            if prop.startswith("pinctrl-"):
                node = t.parent      # a pin group's provider is the pin controller
            while node is not None and "compatible" not in node.props:
                node = node.parent
            if node is not None and node.path != "/" and node not in sup_nodes:
                sup_nodes.append(node)
                todo.append(node)
    needed: List[Tuple[str, str]] = []  # (module, why)
    p = provider(KN, N.compatible(nfc))
    needed.append((p[1] if p and p[0] == "module" else "(built-in)", "driver of %s (%s)"
                   % (NFC, fmt_provider(p))))
    for node in sup_nodes:
        p = provider(KN, N.compatible(node))
        if p and p[0] == "module":
            needed.append((p[1], "DT supplier of the NAND controller: %s" % node.path))
        else:
            rep.add("DT supplier %s" % node.path, PASS, "", fmt_provider(p),
                    "supplier of the NAND controller (clocks, dmas, pinctrl, "
                    "interrupts), built into the new kernel")
    fp = provider(KN, ["fixed-partitions"])
    needed.append((fp[1] if fp and fp[0] == "module" else "(built-in)",
                   "partition parser; mtdpart.c request_module(\"fixed-partitions\")"))
    needed.append(("ubi", "loaded by initramfs-tools as 'modprobe ubi mtd=$UBIMTD' "
                          "(kernel command line ubi.mtd=rootfs)"))
    needed.append(("ubifs", "root file system"))
    # UBIFS compressors: ubifs_compressors_init() fails the module load if a
    # compiled-in compressor has no crypto implementation
    comp = []
    if KN.config.get("UBIFS_FS_LZO") == "y":
        comp.append(("lzo", "CRYPTO_LZO"))
    if KN.config.get("UBIFS_FS_ZLIB") == "y":
        comp.append(("deflate", "CRYPTO_DEFLATE"))
    if KN.config.get("UBIFS_FS_ZSTD") == "y":
        comp.append(("zstd", "CRYPTO_ZSTD"))
    for mod, sym in comp:
        needed.append((mod, "crypto '%s' for UBIFS (UBIFS_FS_%s=y): ubifs.ko refuses to "
                            "load if crypto_alloc_comp(\"%s\") fails"
                       % (mod, {"lzo": "LZO", "deflate": "ZLIB", "zstd": "ZSTD"}[mod], mod)))
    wd = None
    for n in N.walk():
        if N.enabled(n) and "allwinner,sun4i-a10-wdt" in N.compatible(n):
            wd = provider(KN, N.compatible(n))
    if wd:
        needed.append((wd[1] if wd[0] == "module" else "(built-in)",
                       "restart handler: without it 'reboot' (or panic=N) from the "
                       "initramfs hangs the board"))
    seen = set()
    rows = []
    for mod, why in needed:
        if mod == "(built-in)" or mod in seen:
            continue
        for m in KN.closure([mod]):
            if m in seen:
                continue
            seen.add(m)
            rows.append((m, why if m == mod else "dependency of %s" % mod))
    for oot, why in (("mlcguard", "out of tree (cubietruck-nand/mlcguard): binds "
                      "rootfs-raw, provides MTD 'rootfs' for UBI; load with its "
                      "parameters before ubi"),
                     ("ctnand_rr", "out of tree (ctnand-readretry): read-retry for the "
                      "MLC chip")):
        rows.append((oot, why))
    ubifs_in = True   # every recommended configuration includes ubifs
    nand_stack = {"sunxi_nand", "ofpart", "ubi", "ubifs", "mlcguard", "ctnand_rr", "crc16"}
    for m, why in rows:
        kind = KN.kind(m)
        pk = KP.kind(m)
        most = most_includes(KN, m) or (ubifs_in and m in UBIFS_HIDDEN)
        dep = m in ("ubifs", "ubi", "crc16") or (m in UBIFS_HIDDEN)
        if kind is None and m in ("mlcguard", "ctnand_rr"):
            kind = "out of tree"
        if m == "zlib_deflate":     # dependency of deflate, copied with it
            most = dep = True
        inc = "most: %s, dep: %s" % ("yes" if most or kind == "built-in" else "no",
                                     "yes" if dep or kind == "built-in" else "no")
        if kind == "built-in":
            st, note = PASS, "built in"
        elif why.startswith("dependency of ") and kind == "module":
            st, note = PASS, "copied together with %s (modules.dep)" % why[len("dependency of "):]
        elif m == "zstd":
            st, note = RISK, ("NOT added by initramfs-tools: its ubifs hidden "
                              "dependencies are deflate, zlib, lzo only. Without "
                              "zstd.ko in the initramfs 'modprobe ubifs' fails "
                              "('UBIFS error: cannot initialize compressor zstd') "
                              "and the root is not mounted. Add it explicitly")
        elif m in nand_stack or kind == "out of tree":
            st, note = INTENDED, "NAND stack; not added by default, the image must add it"
        elif most and dep:
            st, note = PASS, "added by initramfs-tools in both modes"
        elif most:
            st = DRIFT if pk == "built-in" else PASS
            note = ("proven: built in. New: added by MODULES=most, NOT by "
                    "MODULES=dep; keep most or list it" if pk == "built-in"
                    else "added by MODULES=most")
        else:
            st, note = INTENDED, "must be added"
        if m in ("mlcguard", "ctnand_rr"):
            pcol = "- (not used)"
        elif m in nand_stack and pk:
            pcol = "%s (not on the proven root path: BSP sunxi_nand.ko -> loop -> ext4)" % pk
        else:
            pcol = pk or "-"
        rep.add("%s (%s)" % (m, why), st, pcol, "%s; %s" % (kind or "missing", inc), note,
                key=m)
        results.initramfs.append((m, st))
    # late stage: WiFi and ethernet come from the root file system
    late = []
    for path in ("/soc/mmc@1c12000", WIFI, "/soc/ethernet@1c50000"):
        n = N.get(path)
        if n is None or not N.enabled(n):
            continue
        p = provider(KN, N.compatible(n))
        if p and p[0] == "module":
            late.append(p[1])
    phy = KN.alias_provider("mdio:0000000000011100110010??????????")
    if phy:
        late.append(phy[1])
    mods = [m for m in KN.closure(late) if KN.kind(m) == "module"]
    rep.add("late stage: WiFi + ethernet modules", PASS, "", ", ".join(mods),
            "not needed in the initramfs; udev loads them from the root file "
            "system by their of:/sdio:/mdio: aliases (pwrseq_simple is built in)")


# ---------------------------------------------------------------------------
# 6. Firmware

PROVEN_FW = {
    # recorded from the proven rootfs (deliverables/image-v2.1, rootfs image
    # sha256 01aade4b...), package armbian-firmware 26.8.0-trunk.121
    "brcmfmac43362-sdio.bin": {
        "size": 219557,
        "sha256": "5783fd90528cc7ae421b6a6056b1572a3840eac4559b26d299d1acae17523e42",
        "version": "5.90.195.89",
    },
    "brcmfmac43362-sdio.txt": {
        "size": 1121,
        "sha256": "353bc911682d404f2912fc0d3efd3fad6da643c56edda23464e4567c87918b46",
        "params_sha256": "135be273f8b52901cf4c9ed0e0b90720f9a53dbf4bff047d72aff3b4312dbc57",
        "macaddr": "00:90:4c:07:71:12",
    },
}
PROVEN_FW_LISTING = ["brcmfmac43362-sdio.bin", "brcmfmac43362-sdio.txt"]


def fw_version(data: bytes) -> Tuple[str, str]:
    m = re.search(rb"(43362[0-9a-z]*-[\x21-\x7e]*) Version: ([0-9.]+)", data)
    return (m.group(2).decode(), m.group(1).decode()) if m else ("?", "?")


def nvram_params(data: bytes) -> Tuple[str, int, Optional[str]]:
    """(sha256 of the sorted parameters without macaddr, their number, macaddr)"""
    lines = [x.strip().replace("\r", "") for x in data.decode("latin-1").split("\n")]
    params = sorted(x for x in lines if x and not x.startswith("#"))
    mac = [x.split("=", 1)[1] for x in params if x.startswith("macaddr=")]
    rest = [x for x in params if not x.startswith("macaddr=")]
    return hashlib.sha256("\n".join(rest).encode()).hexdigest(), len(rest), (mac[0] if mac else None)


def firmware_section(rep: Report, P: FDT, N: FDT, fw_new: str,
                     fw_proven: Optional[str]) -> None:
    rep.section(
        "firmware", "6. WiFi firmware (BCM43362 on the AP6210)",
        "brcmfmac (6.12 and 6.18 alike) asks for `brcm/brcmfmac43362-sdio.<board>.<ext>` "
        "first and falls back to `brcm/brcmfmac43362-sdio.<ext>`; `<board>` is the "
        "first root compatible (`brcm,board-type` is not set). The .clm_blob is "
        "optional.")
    bp, bn = P.compatible(P.root)[0], N.compatible(N.root)[0]
    rep.add("board type (root compatible[0])", PASS if bp == bn else RISK, bp, bn,
            "requested: brcm/brcmfmac43362-sdio.%s.{bin,txt,clm_blob}, then "
            "brcm/brcmfmac43362-sdio.{bin,txt,clm_blob}" % bn)
    if fw_proven:
        listing = read_text(os.path.join(fw_proven, "brcm-43362-listing.txt")).split()
        ok = listing == PROVEN_FW_LISTING and all(
            sha256(os.path.join(fw_proven, "brcm", k)) == v["sha256"] for k, v in PROVEN_FW.items())
        rep.add("proven firmware files", PASS if ok else RISK, ", ".join(listing),
                "", "read from the proven rootfs image; %s the recorded sha256"
                % ("match" if ok else "DO NOT match"))
        src = "read from the proven rootfs"
    else:
        src = "recorded from the proven rootfs (run fetch-inputs.sh proven-rootfs to re-read)"
        rep.add("proven firmware files", SKIP, ", ".join(PROVEN_FW_LISTING), "",
                "the proven rootfs image is a local-only input and was not given "
                "(fetch-inputs.sh, PROVEN_ROOTFS): the proven firmware is taken from "
                "its recorded size, version and sha256 instead of being re-read")

    def resolve(base: str, name: str) -> Optional[Dict[str, object]]:
        p = os.path.join(base, "brcm", name)
        if not os.path.lexists(p):
            return None
        tgt = os.path.realpath(p)
        with open(tgt, "rb") as f:
            data = f.read()
        link = os.path.relpath(tgt, base) if os.path.islink(p) else None
        return {"data": data, "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data), "link": link}

    # firmware binary
    nb = resolve(fw_new, "brcmfmac43362-sdio.%s.bin" % bn) or resolve(fw_new, "brcmfmac43362-sdio.bin")
    pb = PROVEN_FW["brcmfmac43362-sdio.bin"]
    if nb is None:
        rep.add("firmware brcmfmac43362-sdio.bin", RISK, "", "missing",
                "firmware-brcm80211 does not provide it")
    else:
        ver, build = fw_version(nb["data"])
        same = nb["sha256"] == pb["sha256"]
        rep.add("firmware brcmfmac43362-sdio.bin", PASS if same else RISK,
                "brcmfmac43362-sdio.bin, %d bytes, version %s, sha256 %s... (armbian-firmware; %s)"
                % (pb["size"], pb["version"], pb["sha256"][:12], src),
                "brcmfmac43362-sdio.bin%s, %d bytes, version %s (%s), sha256 %s... "
                "(firmware-brcm80211)" % (" -> " + nb["link"] if nb["link"] else "",
                                          nb["size"], ver, build, nb["sha256"][:12]),
                "" if same else
                "a different firmware build than the one the WiFi was proven with "
                "(AP6210 vendor build 5.90.195.89 from 2013 vs. the Cypress build in "
                "linux-firmware). Expected to work (it is the upstream firmware for "
                "this chip), but unproven on these boards. Fallback: install the "
                "proven file as brcm/brcmfmac43362-sdio.%s.bin, which brcmfmac tries "
                "first" % bn,
                key="brcmfmac43362-sdio.bin",
                facts=(str(pb["sha256"]), str(nb["sha256"]), str(nb["link"] or "")))
    # NVRAM
    board_txt = "brcmfmac43362-sdio.%s.txt" % bn
    nt = resolve(fw_new, board_txt)
    nt_name = board_txt
    if nt is None:
        nt, nt_name = resolve(fw_new, "brcmfmac43362-sdio.txt"), "brcmfmac43362-sdio.txt"
    pt = PROVEN_FW["brcmfmac43362-sdio.txt"]
    if nt is None:
        rep.add("NVRAM", RISK, "brcmfmac43362-sdio.txt", "missing",
                "no NVRAM file for this board in firmware-brcm80211")
    else:
        digest, count, mac = nvram_params(nt["data"])
        if nt["sha256"] == pt["sha256"]:
            st, note = PASS, "identical file"
        elif digest == pt["params_sha256"]:
            st = DRIFT
            note = ("same %d parameters as the proven file (AP6210 NVRAM); only the "
                    "placeholder macaddr differs (%s -> %s), which matters only if the "
                    "chip has no MAC in its OTP: then wlan0's MAC, and DHCP leases "
                    "tied to it, change" % (count, pt["macaddr"], mac))
        else:
            st, note = RISK, "different NVRAM parameters"
        rep.add("NVRAM", st,
                "brcmfmac43362-sdio.txt (generic; no board-specific file on the proven "
                "rootfs), %d bytes" % pt["size"],
                "%s, %d bytes (firmware-brcm80211)" % (nt_name, nt["size"]), note)
    clm_new = resolve(fw_new, "brcmfmac43362-sdio.clm_blob")
    rep.add("CLM blob", PASS if clm_new is None else DRIFT, "none", "none" if clm_new is None
            else "present", "optional for the 43362 (BRCMF_FW_REQF_OPTIONAL)")


# ---------------------------------------------------------------------------
# 7. Peripheral summary

PERIPHERALS = [
    ("NAND (root storage)", [NFC], ["nand"], True),
    ("Ethernet (gmac, RTL8211E)", ["/soc/ethernet@1c50000"], ["eth"], False),
    ("WiFi (mmc3, AP6210 brcmfmac, pwrseq)", ["/soc/mmc@1c12000", "/pwrseq"], ["wifi"], False),
    ("SATA (ahci)", ["/soc/sata@1c18000"], ["sata"], False),
    ("USB (otg, ehci0/1, ohci0/1, phy)",
     ["/soc/usb@1c13000", "/soc/phy@1c13400", "/soc/usb@1c14000", "/soc/usb@1c14400",
      "/soc/usb@1c1c000", "/soc/usb@1c1c400"], ["usb"], False),
    ("AXP209 PMIC and regulators", ["/soc/i2c@1c2ac00/pmic@34"], ["axp"], False),
    ("RTC", ["/soc/rtc@1c20d00"], ["rtc"], False),
    ("LEDs", ["/leds"], ["leds"], False),
    ("I2C buses", ["/soc/i2c@1c2ac00", "/soc/i2c@1c2b000", "/soc/i2c@1c2b400"], ["i2c"], False),
    ("cpufreq (operating points, cpu-supply)", ["/cpus"], ["cpufreq"], False),
    ("Thermal", ["/thermal-zones", "/soc/rtp@1c25000"], ["thermal"], False),
    ("SD card (mmc0)", ["/soc/mmc@1c0f000"], ["sd"], False),
    ("Serial console (uart0)", ["/soc/serial@1c28000"], ["console"], False),
    ("Watchdog / reboot", ["/soc/watchdog@1c20c90"], ["wdt"], False),
]


def summary_section(rep: Report, P: FDT, N: FDT, results: Results) -> None:
    rep.section(
        SUMMARY, "0. Summary per peripheral",
        "Worst status of each peripheral's DT nodes (with their pin groups, "
        "supplies, power sequence and PHY), drivers and kernel options; the "
        "detailed rows follow.")
    for title, roots, groups, nand in PERIPHERALS:
        nodes: Set[str] = set()
        for r in roots:
            for F in (P, N):
                n = F.get(r)
                if n is None:
                    continue
                for x in F.walk(n):
                    nodes.add(x.path)
                    for prop, t in references(F, x):
                        if prop.startswith("pinctrl-") or prop.endswith("-supply") or \
                                prop in ("mmc-pwrseq", "phy-handle", "phys"):
                            nodes.add(t.path)
                            for y in F.walk(t):
                                nodes.add(y.path)
        dt = worst([results.dt.get(p, PASS) for p in nodes])
        drv = worst([results.drv[p][0] for p in nodes if p in results.drv])
        kc = worst([s for g in groups for s in results.kconfig.get(g, [])])
        parts = ["DT %s" % dt, "driver %s" % drv, "config %s" % kc]
        extra = []
        if title.startswith("WiFi"):
            fw = results.fw_status
            parts.append("firmware %s" % fw)
            extra.append(fw)
        if nand or title.startswith("Watchdog"):
            ini = [st for m, st in results.initramfs
                   if (nand and m != "sunxi_wdt") or (not nand and m == "sunxi_wdt")]
            ist = worst(ini)
            parts.append("initramfs %s" % ist)
            extra.append(ist)
        st = worst([dt, drv, kc] + extra)
        drvs = []
        for p in roots:
            if p in results.drv:
                _s, pp, pn = results.drv[p]
                drvs.append((fmt_provider(pp), fmt_provider(pn)))
        rep.add(title, st, "; ".join(d[0] for d in drvs), "; ".join(d[1] for d in drvs),
                ", ".join(parts))


# ---------------------------------------------------------------------------

def check_repo_pins(fetch_sh: str, fetch_inputs_sh: str) -> None:
    """fetch.sh (make check) and fetch-inputs.sh must pin the same Debian
    package, so that both tests look at the same DTB."""
    def pins(path: str, names: Set[str]) -> Dict[str, str]:
        vals = {}
        for line in read_text(path).split("\n"):
            m = re.match(r"^([A-Z0-9_]+)=(\S+)$", line.strip())
            if m and m.group(1) in names:
                vals[m.group(1)] = m.group(2)
        return vals
    a = pins(fetch_sh, {"DEB_KVER", "DEB_SHA256", "DTB_SHA256"})
    b = pins(fetch_inputs_sh, {"DEB_KVER", "DEB_SHA256", "DEB_DTB_SHA256"})
    if "DEB_DTB_SHA256" in b:
        b["DTB_SHA256"] = b.pop("DEB_DTB_SHA256")
    if a != b:
        raise InputError("fetch-inputs.sh and fetch.sh pin different Debian packages:\n"
                         "  %s: %s\n  %s: %s" % (fetch_sh, a, fetch_inputs_sh, b))


def build_report(args: argparse.Namespace) -> Report:
    P, N = FDT(args.proven_dtb), FDT(args.new_dtb)
    KP = Kernel("proven", args.proven_kernel)
    KP_alt = Kernel("proven-alt", args.proven_kernel_alt) if args.proven_kernel_alt else None
    KN = Kernel("new", args.new_kernel)
    results = Results()

    rep = Report()
    dt_section(rep, P, N, results)
    item = "Armbian DTB of 6.18.38 (proven rootfs) vs. 26.5.1"
    if args.armbian_dtb_6_18_38:
        if not args.armbian_dtb:
            raise InputError("--armbian-dtb-6-18-38 needs --armbian-dtb")
        a, b = sha256(args.armbian_dtb), sha256(args.armbian_dtb_6_18_38)
        rep.add(item, PASS if a == b else RISK,
                "26.5.1: sha256 %s..." % a[:12], "26.8.0-trunk.5: sha256 %s..." % b[:12],
                "byte-identical: the proven DTB above is also what the 6.18.38 boots "
                "used (ctnand-write-boot merged the same BSP overlay onto it)"
                if a == b else "the 6.18.38 boots used a different base DTB; "
                "compare it too (PROVEN_DTB)")
    else:
        rep.add(item, SKIP, "", "",
                "the proven rootfs image is a local-only input and was not given "
                "(fetch-inputs.sh, PROVEN_ROOTFS): the DTB that 6.18.38 booted is "
                "not re-read. Recorded result with the image: byte-identical to "
                "the 26.5.1 DTB the proven DTB is rebuilt from")
    pinmux_section(rep, P, N)
    driver_section(rep, P, N, KP, KN, results)
    kconfig_section(rep, KP, KN, KP_alt, results)
    initramfs_section(rep, N, KP, KN, results)
    firmware_section(rep, P, N, args.fw_new, args.fw_proven)
    results.fw_status = worst(r.status for r in rep.sections[-1].rows if r.status != SKIP)
    body = rep.sections
    rep.sections = []
    summary_section(rep, P, N, results)
    rep.sections += body
    return rep


def risk_label(v: risks.Verdict) -> str:
    if v.entry is None:
        return "NEW"
    return "%s, %s" % (v.entry.id, v.state)


def markdown_header(rep: Report, inputs: str, gate: Optional[risks.Gate],
                    accepted_name: str) -> str:
    found = list(rep.rows(RISK))
    header = ("<!-- SPDX-License-Identifier: GPL-2.0-or-later -->\n"
              "# Equivalence report: proven Armbian system vs. new Debian system\n\n"
              "Generated by `make equivalence` (test/equivalence/equivalence.py); "
              "do not edit. Conclusions and the image checklist are in README.md.\n\n"
              "```\n%s```\n\n**Result: %s**\n\n" % (inputs, rep.result_line()))
    if found:
        labels = ["[%s] " % risk_label(v) for v in gate.verdicts] if gate else [""] * len(found)
        header += "REGRESSION-RISK items:\n\n" + "".join(
            "- %s%s: %s\n" % (label, r.item, short(r.note, 200))
            for label, r in zip(labels, found))
    if gate:
        header += "\nAccepted-risk gate (`%s`): %s\n" % (
            accepted_name,
            "**passed**, every REGRESSION-RISK is accepted with its current fingerprint"
            if gate.ok else "**FAILED**, %s" % ", ".join(
                "%s is %s" % (v.found.key, v.state) for v in gate.failed))
    skipped = list(rep.rows(SKIP))
    if skipped:
        header += "\nSKIP (optional local-only input not given):\n\n" + "".join(
            "- %s: %s\n" % (r.item, short(r.note, 200)) for r in skipped)
    return header


def gate_report(rep: Report, gate: Optional[risks.Gate],
                accepted_name: str) -> Tuple[List[str], List[str]]:
    """(lines for stdout, lines for stderr) below the result line."""
    out: List[str] = []
    err: List[str] = []
    found = list(rep.rows(RISK))
    if gate is None:
        out += ["REGRESSION-RISK  %s" % r.key for r in found]
        if found:
            err.append("gate: FAILED: %d REGRESSION-RISK and no accepted-risks file"
                       % len(found))
    else:
        for v in gate.verdicts:
            f = v.found
            if v.state == "accepted" and v.entry:
                out.append("REGRESSION-RISK  accepted as %s  %s" % (v.entry.id, f.key))
                continue
            err.append("REGRESSION-RISK  %s  %s" % (risk_label(v).replace(", ", " "), f.key))
            err += ["    item:    %s" % f.item,
                    "    proven:  %s" % f.proven.replace("\n", "; "),
                    "    new:     %s" % f.new.replace("\n", "; "),
                    "    note:    %s" % f.note]
            if v.entry is None:
                err.append("    not in %s. If the review (README.md, \"Accepting or "
                           "reviewing a risk\") accepts it, add:" % accepted_name)
                err += ["        " + line for line in risks.stanza(f).splitlines()]
            else:
                err.append("    [%s] in %s accepted fingerprint %s, it is %s now: the "
                           "difference itself changed. Review it again; if it is still "
                           "acceptable, update the fingerprint"
                           % (v.entry.id, accepted_name, v.entry.fingerprint, f.fingerprint))
        for a in gate.stale:
            out.append("STALE  [%s] %s: accepted, but the test does not find it any more; "
                       "remove the entry from %s" % (a.id, a.risk, accepted_name))
    out += ["SKIP  %s: %s" % (r.item, r.note) for r in rep.rows(SKIP)]
    if gate is not None:
        n = len(gate.verdicts)
        bad = gate.failed
        if bad:
            err.append("gate: FAILED: %d REGRESSION-RISK, %d accepted, %d new, %d changed (%s)"
                       % (n, n - len(bad), sum(v.state == "NEW" for v in bad),
                          sum(v.state == "CHANGED" for v in bad), accepted_name))
        else:
            out.append("gate: OK: %d REGRESSION-RISK, all accepted in %s"
                       % (n, accepted_name))
    return out, err


def parse_args(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Compare the proven Armbian system with the new Debian system; "
                    "normally run by equivalence.sh (make equivalence).",
        epilog="Exit status: 0 no REGRESSION-RISK or all accepted, 1 a new or "
               "changed REGRESSION-RISK, 2 could not run.")
    ap.add_argument("--proven-dtb", required=True, help="merged proven DTB")
    ap.add_argument("--new-dtb", required=True, help="merged new DTB")
    ap.add_argument("--proven-kernel", required=True, help="cache dir of the proven kernel")
    ap.add_argument("--proven-kernel-alt", help="the other proven kernel, for the config delta")
    ap.add_argument("--new-kernel", required=True, help="cache dir of the new kernel")
    ap.add_argument("--fw-new", required=True, help="firmware tree of firmware-brcm80211")
    ap.add_argument("--fw-proven", help="BCM43362 files read from the proven rootfs")
    ap.add_argument("--armbian-dtb", help="the Armbian DTB the proven DTB was merged from")
    ap.add_argument("--armbian-dtb-6-18-38",
                    help="the Armbian DTB of 6.18.38, read from the proven rootfs")
    ap.add_argument("--inputs", default="", help="text block describing the inputs")
    ap.add_argument("--fetch-sh", required=True, help="../../fetch.sh (pin check)")
    ap.add_argument("--fetch-inputs-sh", required=True, help="fetch-inputs.sh (pin check)")
    ap.add_argument("--accepted-risks", metavar="FILE",
                    help="accepted-risks.ini; without it every REGRESSION-RISK fails")
    ap.add_argument("--out", required=True, help="directory for report.md and report.txt")
    return ap.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    check_repo_pins(args.fetch_sh, args.fetch_inputs_sh)
    accepted = risks.load(args.accepted_risks) if args.accepted_risks else None
    accepted_name = os.path.basename(args.accepted_risks or "")

    rep = build_report(args)
    found = [r.as_risk() for r in rep.rows(RISK)]
    gate = risks.evaluate(found, accepted) if accepted is not None else None

    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "report.md"), "w") as f:
        f.write(rep.markdown(markdown_header(rep, args.inputs, gate, accepted_name)))
    text = rep.text()
    with open(os.path.join(args.out, "report.txt"), "w") as f:
        f.write(args.inputs + text)
    out, err = gate_report(rep, gate, accepted_name)
    sys.stdout.write(text)
    print("\n" + rep.result_line())
    if out:
        print("\n".join(out))
    sys.stdout.flush()
    if err:
        print("\n".join(err), file=sys.stderr)
    return 1 if err else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    try:
        return run(args)
    except (InputError, FdtError, risks.RisksFileError, OSError) as e:
        print("FATAL %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
