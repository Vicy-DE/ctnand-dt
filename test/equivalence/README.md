<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
# Equivalence test: proven Armbian system vs. new Debian system

The Cubietruck boards ran a complete system on Armbian: ethernet, WiFi
(brcmfmac), SATA, USB, the AXP209 PMIC, RTC and NAND through the BSP driver.
The new system replaces the hardware description and the kernel. This test
checks, without the board, that every peripheral that worked is still
described and supported, and that the NAND differences are the intended ones.

| | PROVEN | NEW |
|---|---|---|
| DTB | Armbian 26.5.1 `sun7i-a20-cubietruck.dtb` (6.18.35) + BSP NAND overlay = `chain-ct4/sun7i-a20-cubietruck-618-bsp.dtb`, sha256 `c74ab8da…`, rebuilt byte for byte from `proven/nand-bsp.dtso`. The 6.18.38 DTB on the proven rootfs is byte-identical to the 26.5.1 one, so this is also what the 6.18.38 boots used | Debian `sun7i-a20-cubietruck.dtb` of `linux-image-6.12.121+deb13-armmp` + `ctnand.dtbo` (fdtoverlay) |
| Kernel | Armbian `current-sunxi` 6.18.38 (26.8.0-trunk.5); 6.18.35 differs only in `AC300_PHY` | Debian armmp 6.12.121+deb13 |
| NAND stack | BSP `sunxi_nand.ko` → `/dev/nand` → loop → ext4 | mainline `sunxi_nand` → MTD → `mlcguard` → UBI → UBIFS |
| WiFi firmware | `armbian-firmware` 26.8.0-trunk.121 (read from `rootfs-v2.1.img`) | `firmware-brcm80211` 20250410-2 |

## How to run

From the repository root (needs `dtc`, `fdtoverlay`, `python3`, `curl`,
`tar`, `sha256sum`; Python standard library only):

```sh
make -C test/equivalence fetch    # once: pinned inputs into test/equivalence/.cache/
make equivalence                  # compare; writes test/equivalence/build/report.{txt,md}
```

`make fetch-all` fetches the inputs of this test and of `make check` (the
Debian kernel package both need is downloaded once), and `make test` runs
`make check` and then this test. The two tests share no output: `make check`
writes `build/` and `.cache/` in the repository root, this test `build/` and
`.cache/` below `test/equivalence/`.

| Exit status of `make equivalence` | Meaning |
|---|---|
| 0 | no REGRESSION-RISK, or every one is accepted in `accepted-risks.ini` with its current fingerprint |
| non-zero, `equivalence.sh` exit 1 | a REGRESSION-RISK that is **new** or has **changed**; it is named on stderr |
| non-zero, `equivalence.sh` exit 2 | could not run: a tool or an input is missing, or `accepted-risks.ini` is malformed |

A fresh clone works with the downloadable inputs alone. Two inputs exist only
as local copies (the 6.18.38 kernel package, which Armbian no longer serves,
and the proven rootfs image); without them the three rows that need them are
reported as **SKIP** with the reason, never as a failure (see "Inputs").
`make -C test/equivalence report` also copies the report to `REPORT.md`, the
committed full report (every node, driver and option) of the run with all
inputs. This README has the conclusions.

## Result

**317 PASS, 29 INTENDED, 82 DRIFT, 3 REGRESSION-RISK; all three risks are
accepted (R1-R3 below), so the test passes.** These are the counts with all
inputs, as in `REPORT.md`. A fresh clone with the downloadable inputs only
(proven kernel 6.18.35, recorded firmware hashes) gives 314 PASS,
29 INTENDED, 82 DRIFT, the same 3 REGRESSION-RISK and 3 SKIP.

- **Nothing the proven system had is missing.** Every enabled DT node that
  had a driver in Armbian 6.18.38 has one in Debian 6.12.121, and no kernel
  option the proven peripherals used is off.
- **The device trees are identical** apart from the NAND stack (intended),
  three Armbian DT patches and one disabled node. One of the patches is R1.
- **Most drivers moved from built-in to modules** (DRIFT): udev loads them
  by alias from the root file system. What the root itself needs must be in
  the initramfs; that is where R2 comes from.
- **Three differences cannot be shown harmless without the board:** the WiFi
  out-of-band interrupt (R1), the initramfs `zstd` trap (R2) and the WiFi
  firmware build (R3). Each has a mitigation and an owner step in
  `accepted-risks.ini`.

| Peripheral | Proven driver | New driver | Status | Why |
|---|---|---|---|---|
| NAND (root) | BSP `sunxi_nand.ko` (out of tree) | `sunxi_nand` module | **REGRESSION-RISK** | DT, driver, config: INTENDED. initramfs: `zstd` trap (R2) |
| Ethernet (gmac, RTL8211E) | built in | modules | DRIFT | DT identical; stmmac now loaded by udev; PHY driver may be `realtek.ko` instead of Generic PHY (same delays) |
| WiFi (mmc3, brcmfmac, pwrseq) | built-in `sunxi_mmc`, module `pwrseq_simple` | module `sunxi_mmc`, built-in `pwrseq_simple` | **REGRESSION-RISK** | host-wake IRQ (R1), firmware build (R3); the `pwrseq_simple` trap of HANDOFF B.10 is gone |
| SATA | built in | modules | DRIFT | DT identical |
| USB (OTG, EHCI/OHCI ×2, PHY) | built in (musb glue: module) | modules | DRIFT | DT identical |
| AXP209 + regulators | built in | MFD built in, cells modules | DRIFT | DT identical (one disabled `led` node only in 6.18) except `regulator-ramp-delay` on `dcdc2` (vdd-cpu), INTENDED: ctnand.dtbo fragment@2; `i2c-mv64xxx` and `axp20x-regulator` are modules |
| RTC | built in | built in | PASS | |
| LEDs | built in | module | DRIFT | green LED loses Armbian's `mmc0` trigger (cosmetic) |
| I2C | built in | module | DRIFT | `/dev/i2c-*` needs `i2c-dev`, not autoloaded |
| cpufreq | cpufreq-dt (module) | same | DRIFT | same operating points and `cpu-supply`; default governor ondemand → schedutil |
| Thermal | sun4i-ts / sun4i-gpadc (modules) | sun4i-ts | DRIFT | same zone and trips; default governor fair_share → step_wise |
| SD card (mmc0) | built in | module | DRIFT | |
| Serial console | built in | built in | PASS | |
| Watchdog / reboot | built in | module | DRIFT | only restart handler of the A20; in the initramfs with MODULES=most, not with dep |

## The accepted risks

| ID | Risk | Mitigation | Owner step |
|---|---|---|---|
| R1 | Debian's DTB keeps the WiFi out-of-band interrupt (PH10) that Armbian's DTB removed | bench cold-boot test; fallback: the kernel hook generates a merged DTB with the properties deleted (`fdtput -d`), because an overlay cannot delete properties | bench test |
| R2 | Debian's `ubifs.ko` needs the `zstd` crypto module, which initramfs-tools does not add: the root would not mount | the ctnand-boot initramfs hook adds `zstd`, `ubi`, `ubifs`, `deflate`, plus `sunxi_wdt` (the only reboot handler of the A20, which `MODULES=dep` misses) | packaging |
| R3 | Debian ships the Cypress firmware 5.90.254 instead of the proven AP6210 build 5.90.195.89 | bench test; fallback: install the proven blob under the board-specific name | bench test |

### R1. WiFi: out-of-band host-wake interrupt (DT)

| | proven DT | new DT |
|---|---|---|
| `/soc/mmc@1c12000/wifi@1` | no `interrupts` | `interrupt-parent = <&pio>; interrupts = <7 10 IRQ_TYPE_LEVEL_LOW>; interrupt-names = "host-wake";` (PH10) |

Armbian applies `arm-dts-sun7i-a20-cubietruck-disable-oob-irq-brcm-wifi`
(Hans de Goede, Debian bug #908438): the proven WiFi always ran with SDIO
in-band interrupts. Debian's DTB is upstream's, which passes the host-wake
line to brcmfmac (`brcmf_of_probe()` takes the first interrupt). The failure
the patch worked around (`brcmf_sdio_bus_rxctl: resumed on timeout`,
`dongle is not responding: err=-110`, cured only by a power cycle) was fixed
upstream by 8c8e60fb86a9 ("brcmfmac: sdio: Fix OOB interrupt initialization
on brcm43362", 5.6); 6.12 has it (`bcmsdh.c` routes the 43362's GPIO to the
SDIO core), and Debian closed the bug with that fix. So it should work, but
it is not what was proven. An overlay cannot delete properties, so
`ctnand.dtbo` cannot restore the proven state. Options:

- **Keep it and test it:** cold-boot the board ten times; each time
  `dmesg | grep -E 'brcmf|err=-110'` must show no timeout and `wlan0` must
  associate; `grep brcmf_oob_intr /proc/interrupts` shows the OOB IRQ counting.
- **Fallback, reproduce the proven state:** the kernel hook generates a
  merged DTB (`fdtoverlay`) and deletes the three properties from it
  (`fdtput -d merged.dtb /soc/mmc@1c12000/wifi@1 interrupts interrupt-parent interrupt-names`);
  the board then boots that DTB, i.e. extlinux `fdt` instead of `fdtdir` +
  `fdtoverlays`. That changes the boot design of the top-level README ("How
  Linux uses it").

### R2. initramfs: `zstd` is not added for UBIFS

Debian's kernel has `UBIFS_FS_ZSTD=y` and `CRYPTO_ZSTD=m`.
`ubifs_compressors_init()` allocates every compiled-in compressor when
`ubifs.ko` loads and fails the load if one is missing ("UBIFS error: cannot
initialize compressor zstd"). initramfs-tools 0.148.4 adds only `deflate zlib
lzo` as hidden dependencies of `ubifs` (`hidden_dep_add_modules`), so an
initramfs that contains `ubifs` but not `zstd.ko` cannot mount the root.
The proven kernel had all of it built in. Mitigation: the ctnand-boot
initramfs hook adds `zstd` explicitly, together with `ubi`, `ubifs`,
`deflate` and `sunxi_wdt` (checklist below). `deflate` (+ `zlib_deflate`)
would also be added by initramfs-tools once `ubifs` is in; `lzo` is built in.

### R3. WiFi firmware binary

| | proven (armbian-firmware) | new (firmware-brcm80211) |
|---|---|---|
| `brcm/brcmfmac43362-sdio.bin` | 219557 bytes, sha256 `5783fd90…`, version 5.90.195.89 (2013, AP6210 vendor build) | symlink → `cypress/cyfmac43362-sdio.bin`, 202623 bytes, sha256 `24e9c2eb…`, version 5.90.254 (2019) |
| NVRAM | `brcmfmac43362-sdio.txt` (generic; no board file on the rootfs) | `brcmfmac43362-sdio.cubietech,cubietruck.txt` |

The NVRAM is the same AP6210 file (40 identical parameters); only the
placeholder `macaddr` differs (DRIFT: it matters only if the module has no
MAC in its OTP; then wlan0's MAC changes). The firmware is a different
build: the upstream one for this chip, expected to work, not proven here.
Fallback without touching Debian's files: install the proven binary as
`/lib/firmware/brcm/brcmfmac43362-sdio.cubietech,cubietruck.bin`
(firmware-brcm80211 does not ship that name, and brcmfmac tries it first).

## Accepting or reviewing a risk

`accepted-risks.ini` is the reviewed list of risks the project has decided to
carry. One section per risk:

```ini
[R1]
risk        = dt:/soc/mmc@1c12000/wifi@1
fingerprint = 4080431b6db78274
reason      = why the two systems differ
mitigation  = what makes it acceptable, and the fallback
owner       = the step that settles it: bench test or packaging
```

`risk` is the key of the report row and `fingerprint` the digest of what was
compared; the test prints both. All five keys are required; values may
continue on indented lines, comments are whole lines starting with `#`. The
fingerprint is the first 16 hex digits of a sha256 over the risk key and the
compared values of the row (its Proven and New columns; for the firmware the
two sha256 and the link target). It changes when the difference itself
changes, not when an explanation is reworded, and it is the same with and
without the optional inputs.

For every REGRESSION-RISK row the test then decides:

| State | Condition | Effect |
|---|---|---|
| accepted | an entry has the row's key and fingerprint | listed, exit 0 |
| **CHANGED** | an entry has the key, the fingerprint differs | exit 1; both fingerprints and the current values are printed |
| **NEW** | no entry has the key | exit 1; the row and a ready-made entry are printed |
| STALE | an entry whose risk is not found any more | reported, exit 0; remove the entry |

**To review a NEW risk:** read the row (`build/report.md` has the proven and
the new value and the explanation). If it is a real regression, fix the DT,
the overlay or the image. If the difference is harmless and can be shown so
from the inputs, explain it in `equivalence.py` (`KNOWN_PROPS`,
`KNOWN_NODES`, `KCONFIG_NOTES`), which makes it DRIFT. Only if it can neither
be fixed nor be shown harmless without the board, accept it: copy the printed
entry into `accepted-risks.ini`, give it the next ID and write reason,
mitigation and owner step; commit that together with the updated `REPORT.md`
(`make -C test/equivalence report`), so the acceptance is reviewed like code.

**To review a CHANGED risk:** the difference is no longer the one that was
accepted (for example a new Debian DTB changed the interrupt, or the
firmware package changed the blob). Check that reason and mitigation still
hold, correct them, and only then replace the fingerprint.

**To close a risk:** when its owner step is done (bench test passed, hook
packaged and verified on the board), record that in the entry's mitigation,
or remove the cause; an entry is deleted once the test no longer finds the
risk (STALE). `ACCEPTED_RISKS= make equivalence` (empty) runs without the
file: every REGRESSION-RISK fails, as before the gate existed.

## Debian image checklist

**Packages** (Debian 13; `non-free-firmware` in the APT sources):

- `linux-image-armmp` (6.12.121+deb13 or later; rerun this test with the
  new DTB, see "Inputs"), `initramfs-tools`, `u-boot-menu`,
  `device-tree-compiler` (kernel hook: fdtoverlay, fdtput)
- `firmware-brcm80211` (BCM43362 firmware and Cubietruck NVRAM),
  `wireless-regdb` (the proven rootfs had 2026.02.04-1~deb13u1),
  `wpasupplicant` (the proven system used `wpa_supplicant@wlan0` + networkd)
- `mtd-utils` (ubiattach, ubinfo, nandwrite for maintenance)
- ctnand's own: `mlcguard` and `ctnand-readretry` modules for the exact
  kernel version, `ctnand.dtbo` in `/boot/dtbo/` (top-level README)

**Kernel command line:**
`console=ttyS0,115200 ubi.mtd=rootfs root=ubi0:rootfs rootfstype=ubifs`.
initramfs-tools turns `ubi.mtd=` into `modprobe ubi mtd=rootfs`
(`scripts/local`), after `wait_for_udev`; `rootfstype=` is required because
`blkid` cannot probe a UBI volume.

**initramfs** (`/etc/initramfs-tools/`):

| What | Where | Why |
|---|---|---|
| `MODULES=most` | `initramfs.conf` (Debian's default) | `dep` needs the board's sysfs, and leaves out `sunxi_wdt` (risk of a hung reboot) and everything but `ubifs` |
| `sunxi_nand` | `modules` (added and loaded) | NAND controller; not in any default set |
| `ofpart` | `modules` | partition parser; also requested by mtdpart.c as `fixed-partitions` |
| `ctnand_rr`, `mlcguard` (defaults `lower=rootfs-raw name=rootfs pool_blocks=128`) | `modules`, after `sunxi_nand` | read-retry; mlcguard creates MTD `rootfs` for UBI |
| wait for MTD `rootfs` | a `scripts/local-top/` script polling `/sys/class/mtd/*/name` | `local_mount_root` runs local-top, then `modprobe ubi mtd=rootfs`, which fails if mlcguard has not exposed `rootfs` yet (mlcguard README: "An initramfs must wait for the exposed device before it attaches UBI") |
| `zstd ubi ubifs deflate sunxi_wdt` | the ctnand-boot hook in `hooks/`: `manual_add_modules zstd ubi ubifs deflate sunxi_wdt` | `zstd`: R2, the root does not mount without it. `ubi`, `ubifs`: **not** in `modules`, because a `ubi` loaded there has no `mtd=`, and the later `modprobe ubi mtd=rootfs` does nothing. `sunxi_wdt`: the only restart handler of the A20, missing with `MODULES=dep`; udev loads it from its `of:` alias |

Not needed in the initramfs (udev loads them from the root by alias):
`sunxi_mmc`, `brcmfmac`, `brcmutil`, `cfg80211`, `rfkill`, `dwmac_sunxi`,
`stmmac(_platform)`, `libphy`, `phylink`, `pcs_xpcs`, `of_mdio`, `realtek`,
`ahci_sunxi`, USB host/OTG, AXP cells; `pwrseq_simple` is built in.

Check the result: `lsinitramfs /boot/initrd.img-$KVER | grep -E
'sunxi_nand|ofpart|mlcguard|ctnand_rr|/ubi\.ko|ubifs|crypto/(zstd|deflate)|sunxi_wdt'`.

**Firmware the kernel will request** (board type = first root compatible,
`cubietech,cubietruck`):

| Request | Provided by firmware-brcm80211 |
|---|---|
| `brcm/brcmfmac43362-sdio.cubietech,cubietruck.bin` | no → falls back to `brcm/brcmfmac43362-sdio.bin` → `cypress/cyfmac43362-sdio.bin` |
| `brcm/brcmfmac43362-sdio.cubietech,cubietruck.txt` | yes (NVRAM) |
| `brcm/brcmfmac43362-sdio.cubietech,cubietruck.clm_blob`, `brcm/brcmfmac43362-sdio.clm_blob` | no; optional |
| `regulatory.db` (cfg80211) | `wireless-regdb` |

**First boot on the board** (the bench tests; what this test cannot show):

1. WiFi: ten cold boots, `wlan0` associates each time, no `err=-110` (R1
   and R3); `dmesg | grep 'Firmware: BCM43362'` shows version 5.90.254.
2. Ethernet: link and DHCP on `end0`; `readlink /sys/class/net/end0/phydev/driver`
   shows which PHY driver bound (`RTL8211E Gigabit Ethernet` or `Generic PHY`).
3. The root mounts from NAND (R2), and `reboot` from the running system and
   from the initramfs shell (`break=premount`) restarts the board.
4. SATA disk, USB storage on all ports, `hwclock -r`, `cat
   /sys/class/thermal/thermal_zone0/temp`, `cpufreq-info` (or
   `/sys/devices/system/cpu/cpu0/cpufreq/`), `/sys/class/power_supply/*`.

## Inputs (`make fetch`)

`fetch-inputs.sh` downloads into `.cache/`, verifies every file by sha256
(Armbian's pool can change a file under the same name; a mirror may answer
with an HTML page), keeps only what the test reads (DTB, config, a module
index from `modindex.py`, the BCM43362 files; 4.6 MB) and deletes the
packages. Nothing from a package is executed. `make distclean` removes it.
The Debian package is the one `../../fetch.sh` uses for `make check`; that
script copies the DTB from this cache when it is there (`make fetch-all`).

| Input | Pin | Source | Local copy instead |
|---|---|---|---|
| `linux-image-6.12.121+deb13-armmp_6.12.121-1_armhf.deb` | sha256 `ba7f30e0…` (same as `../../fetch.sh`; checked) | deb.debian.org | `DEBIAN_IMAGE_DEB` |
| `linux-dtb-current-sunxi_26.5.1_armhf__6.18.35-…deb` | sha256 `42d15a50…`, DTB `b54a799a…` | apt.armbian.com | `ARMBIAN_DTB_DEB` |
| `linux-image-current-sunxi_26.5.1_armhf__6.18.35-…deb` | sha256 `32950d32…` | apt.armbian.com | `ARMBIAN_IMAGE_DEB` |
| `linux-image-current-sunxi_26.8.0-trunk.5_armhf__6.18.38-…deb` | sha256 `37aac91d…` | no longer served (checked 2026-12-11) | `ARMBIAN_6_18_38_IMAGE_DEB` (optional) |
| `firmware-brcm80211_20250410-2_all.deb` | sha256 `266cc703…` | deb.debian.org | `FIRMWARE_DEB` |
| proven rootfs `cubietruck-nand-rootfs-v2.1.img` | sha256 `01aade4b…` | deliverables/image-v2.1 | `PROVEN_ROOTFS` (optional; BCM43362 files and `/boot/dtb-6.18.38-current-sunxi/sun7i-a20-cubietruck.dtb`, read with debugfs, read-only) |

The first four downloads are all a fresh clone needs. The proven DTB is
not downloaded: it is merged from the 26.5.1 DTB and the committed
`proven/nand-bsp.dtbo`, and must come out byte for byte as the DTB the boards
booted (sha256 `c74ab8da…`); `equivalence.sh` also rebuilds the overlay from
`proven/nand-bsp.dtso` and says whether this host's `dtc` reproduces it.

The two optional inputs cannot be downloaded. Without them `make fetch`
prints `SKIP:` and the reason for each, and the test reports three SKIP rows
instead of three PASS rows:

| SKIP row | Needs | Stand-in |
|---|---|---|
| config 6.18.35 → 6.18.38 | `ARMBIAN_6_18_38_IMAGE_DEB` | the proven kernel of the run is 6.18.35 (the two configs differ in `AC300_PHY` only) |
| Armbian DTB of 6.18.38 vs. 26.5.1 | `PROVEN_ROOTFS` | none needed: recorded as byte-identical |
| proven firmware files | `PROVEN_ROOTFS` | their recorded size, version and sha256 |

The classification of every other row is the same, and so are the three
risks and their fingerprints. Naming an optional input on the command line
(`./fetch-inputs.sh proven-rootfs`) makes it mandatory. With the local
copies of the project:

```sh
make -C test/equivalence fetch \
    ARMBIAN_6_18_38_IMAGE_DEB=.../armbian/li-26.8.deb \
    PROVEN_ROOTFS=.../images/rootfs-v2.1.img
```

`equivalence.sh` takes `STOCK_DTB` (test another Debian DTB, e.g. of a new
kernel), `OVERLAY` (another overlay) and `PROVEN_DTB` (the board's merged DTB
instead of the rebuild; must match the pin) and `ACCEPTED_RISKS` (another
list of accepted risks). It writes only `build/`; `./equivalence.sh -h` and
`./fetch-inputs.sh -h` list everything.


## Details: device tree

- **Identical apart from NAND, three Armbian DT patches and one disabled
  node.** 177 enabled
  nodes in the new DT; every one that exists in both is property-identical
  (phandles compared by target path) except:
  - NAND controller (INTENDED): compatible `allwinner,sun7i-a20-nand-bsp` →
    `allwinner,sun4i-a10-nand`, BSP pin groups → `ctnand-*` groups, new
    `nand@0` with the partitions.
  - `wifi@1` host-wake IRQ: R1.
  - `/aliases/serial2` (Armbian `add-alias-uart2`): DRIFT. uart2 carries the
    Bluetooth as a serdev child; no tty name is used.
  - `/leds/led-3` `linux,default-trigger = "mmc0"` (Armbian
    `green-LED-mmc0-default-trigger`): DRIFT, cosmetic.
  - `pmic@34/led` exists only in 6.18, disabled: DRIFT.
  - 44 pin groups exist only in the 6.18 DT, referenced by no enabled node:
    DRIFT. `__symbols__` only in Armbian's (`-@`): DRIFT.
- **Regulators and voltages, AXP209 subnodes, cpu operating points,
  cpu-supply, thermal zone and trips, gmac (`rgmii-id`, PHY at address 1),
  ahci (`ahci-5v`), usb/ohci/ehci/otg (vbus supplies, `usb0_vbus_power-supply`),
  rtc, leds, i2c, mmc3 with `mmc-pwrseq` and `vmmc-supply`, Bluetooth:**
  identical (REPORT.md section 1).

### NAND pinmux

| Pins | Proven DT (BSP overlay) | BSP driver | New DT (ctnand.dtbo) | Status |
|---|---|---|---|---|
| PC0 NWE, PC1 NALE, PC2 NCLE, PC5 NRE#, PC8–PC15 NDQ0–7, PC16 NWP | `nand-pins-bsp`, nand0 | PC0–PC15 → 2 | `ctnand-pins`, nand0 | PASS |
| PC4 NCE0 | `nand-cs0-bsp`, nand0 | → 2 | `ctnand-cs0-pin`, nand0 | PASS |
| PC6 NRB0 | `nand-rb0-bsp`, nand0 | → 2 | `ctnand-rb0-pin`, nand0 | PASS |
| PC3 NCE1, PC7 NRB1 | — | → 2 | — | INTENDED |
| PC17–PC22 NCE2–7, PC24 NDQS | — | — | — | PASS |

The new overlay muxes exactly the pins of the BSP overlay, with the same
function (`nand0` = mux 2 on port C). The BSP driver additionally wrote
0x22222222 to PC_CFG0 (0x01c20848) and PC_CFG1 (0x01c2084c), i.e. PC0–PC15
to function 2, which adds PC3 (NCE1) and PC7 (NRB1); it never touched
PC_CFG2, so PC16 (WP#) came from the DT group in both systems. PC3/PC7 are
the second chip select and ready/busy line; the H27UCG8T2ATR is driven as one
chip on CE0/RB0 (`nand@0`: `reg = <0>`, `allwinner,rb = <0>`), so mainline
`sunxi_nand` never uses them. In both systems U-Boot 2023.01's
`board_nand_init()` → `nand_pinmux_setup()` has already muxed PC0–PC22 and
PC24 to NAND before the kernel starts, and Linux pinctrl leaves unclaimed pins
alone. `mmc2-pins` overlaps PC6–PC11 but `mmc@1c11000` is disabled in both.

## Details: kernel configuration

y = built in, m = module, n = off (all rows: REPORT.md section 4).

| Peripheral | Options (proven → new) | Status |
|---|---|---|
| NAND / root | `MTD_NAND_SUNXI` m → m, `MTD_RAW_NAND` m → y, `MTD_OF_PARTS` y → m, `MTD_UBI` y → m, `UBIFS_FS` y → m, `CRYPTO_ZSTD`/`CRYPTO_DEFLATE` y → m, `MTD_CMDLINE_PARTS` y → n, `OF_OVERLAY` y → n, `EXT4_FS`/`BLK_DEV_LOOP` y → m | INTENDED |
| Ethernet | `STMMAC_ETH`, `DWMAC_SUNXI`, `PHYLIB`, `PHYLINK`, `OF_MDIO` y → m; `REALTEK_PHY` m → m | DRIFT |
| WiFi | `MMC_SUNXI` y → m, `PWRSEQ_SIMPLE` m → y, `BRCMFMAC`/`BRCMUTIL`/`CFG80211`/`RFKILL` m → m, `BRCMFMAC_SDIO` y → y, `FW_LOADER_USER_HELPER(_FALLBACK)` y → n | DRIFT |
| SATA | `ATA`, `SATA_AHCI_PLATFORM`, `AHCI_SUNXI`, `SCSI`, `BLK_DEV_SD` y → m | DRIFT |
| USB | `USB`, `USB_EHCI_HCD(_PLATFORM)`, `USB_OHCI_HCD(_PLATFORM)`, `USB_MUSB_HDRC`, `PHY_SUN4I_USB`, `USB_STORAGE` y → m; `USB_MUSB_SUNXI` m → m | DRIFT |
| AXP209 | `MFD_AXP20X(_I2C)` y → y; `I2C_MV64XXX`, `REGULATOR_AXP20X`, `INPUT_AXP20X_PEK` y → m; `AXP20X_POWER`, `BATTERY_AXP20X`, `AXP20X_ADC` m → m | DRIFT |
| RTC | `RTC_DRV_SUNXI` y → y | PASS |
| LEDs | `LEDS_GPIO` y → m | DRIFT |
| cpufreq | `CPUFREQ_DT` m → m; default governor ondemand → schedutil | DRIFT |
| Thermal | `THERMAL_OF`, `CPU_THERMAL` y → y; `TOUCHSCREEN_SUN4I` m → m; `SUN4I_GPADC` m → n; default governor fair_share → step_wise | DRIFT |
| Watchdog | `SUNXI_WATCHDOG` y → m | DRIFT |

What Armbian had and Debian lacks, and whether the proven system relied on it:

- **Built-in drivers** (stmmac, sunxi-mmc, AHCI, USB, i2c-mv64xxx, AXP
  regulators, leds-gpio, sunxi_wdt, UBI/UBIFS): all exist as modules with the
  `of:` aliases udev needs; none of them is on the new root path except
  UBI/UBIFS (initramfs below). `sunxi_wdt` is the only restart handler of the
  A20 (U-Boot's PSCI has no SYSTEM_RESET), so a `reboot` or `panic=N` before
  it is loaded hangs the board.
- **`OF_OVERLAY`**: not relied on; the proven overlay was merged offline
  with fdtoverlay too.
- **`SUN4I_GPADC`/`MFD_SUN4I_GPADC`**: in the proven kernel this driver and
  `sun4i-ts` both match the rtp node (udev loads both); in the new one
  `sun4i-ts` alone drives it and provides the cpu-thermal sensor.
- **`ARM_ALLWINNER_SUN50I_CPUFREQ_NVMEM`**: H6 only.
- **`FW_LOADER_USER_HELPER(_FALLBACK)`**: not relied on; the firmware was
  read from `/lib/firmware` directly.
- **Armbian DT patches**: the host-wake removal (R1), uart2 alias and
  LED trigger (DRIFT). Armbian's driver patches cannot be seen in the
  binaries; this test compares DTs, options and drivers, not code.
- **PHY driver** (DRIFT): the proven stmmac was built in and probed before
  the root file system existed, so HANDOFF B.10 saw "Generic PHY". In Debian
  stmmac is a module loaded from the root, so udev can load `realtek.ko`
  first. For `phy-mode = "rgmii-id"` (both DTs) it turns the RTL8211E's
  TX and RX delays on, which the working proven link implies the straps did
  already.

## Method

- **DT**: `fdt.py` reads both DTBs, renders every property with phandles
  replaced by the path of their target (using the provider's `#*-cells`),
  and compares every node enabled in either tree. `phandle` properties are
  ignored. Each known difference is listed with its explanation in
  `KNOWN_PROPS`/`KNOWN_NODES` of `equivalence.py`; anything else that is not
  NAND is a REGRESSION-RISK, so a new Debian DTB cannot slip a change
  through. Pin groups that only one DT defines are reported as DRIFT only
  if no enabled node references them.
- **Drivers**: `modindex.py` decompresses the kernel image (xz/gzip) and
  collects the compatible strings of all `of_device_id` tables (128-byte,
  NUL-padded fields), and reads `.modinfo` of every module (aliases,
  dependencies, firmware). A node's driver is the first of its compatibles
  that a built-in table or a module alias matches; brcmfmac is matched by
  its SDIO id (`sdio:c*v02D0dA962*`).
- **initramfs**: the NAND controller's DT suppliers (clocks, DMA, pinctrl,
  interrupt parents, recursively) are mapped to drivers; together with the
  partition parser, UBI, UBIFS, UBIFS's compressors and the watchdog, and
  their `depends`. `MODULES=most` is modelled by the directory list of
  initramfs-tools 0.148.4 `auto_add_modules()`, its `ubifs` hidden
  dependencies included.
- **Gate**: `risks.py` compares the REGRESSION-RISK rows with
  `accepted-risks.ini` by key and fingerprint ("Accepting or reviewing a
  risk").
- **Not covered**: kernel code changes (Armbian's driver patches), run-time
  behaviour, anything that needs the board.

## Files

| File | What |
|---|---|
| `Makefile` | `equivalence`, `fetch`, `report`, `clean`, `distclean` |
| `fetch-inputs.sh` | pinned inputs into `.cache/` |
| `modindex.py` | module and built-in driver index of a kernel package |
| `equivalence.sh` | builds both merged DTBs, runs `equivalence.py` |
| `equivalence.py` | the comparison and its explanations |
| `fdt.py` | DTB reader |
| `risks.py` | the accepted-risk gate: keys, fingerprints, verdicts |
| `accepted-risks.ini` | the reviewed list of accepted risks (R1-R3) |
| `proven/nand-bsp.dtso`, `proven/nand-bsp.dtbo` | the BSP overlay the boards ran with (source from sunxi-nand-bsp-port 3d16067, and the blob `dtc -@` built from it) |
| `REPORT.md` | generated full report of the last `make report` |

The repository's `make check` does not read the code or the outputs here;
`fetch.sh` only takes Debian's DTB from `.cache/` when it is already there.

## License

GPL-2.0-or-later, like the rest of the repository.
