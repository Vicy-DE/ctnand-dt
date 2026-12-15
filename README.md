# ctnand-dt: NAND flash layout and device-tree overlay for the Cubietruck

This repository makes the raw NAND of the Cubietruck (Allwinner A20, SK Hynix
H27UCG8T2ATR-BC, 8 GiB MLC) usable with Debian 13's unmodified kernel (6.12,
`armmp`) and its unmodified `sun7i-a20-cubietruck.dtb`. It holds two things:

- **One flash layout** (`layout.json`) that Linux, U-Boot and the installer
  tools share. A generator validates it and derives everything else from it,
  so the three can never disagree about where a partition starts.
- **One device-tree overlay** (`ctnand.dtbo`) that enables the NAND controller
  and declares the partitions. Debian's DTB leaves the controller disabled.
  The same overlay gives the CPU supply a voltage ramp delay
  ([below](#cpu-supply-ramp-delay-fragment2)).

Storage stack: stock `sunxi_nand` (BCH 40 bit/1 KiB, scrambling) → raw MTD
partitions → `mlcguard` on `rootfs-raw` (pool of 128 blocks; the rest becomes
MTD `rootfs`) → UBI → UBIFS root. U-Boot reads `/boot` from the same UBI,
read-only.

Everything here runs on a build host. Nothing needs the board, root rights or
a kernel module.

```sh
make fetch    # once: pinned test inputs into .cache/ (about 85 MB of downloads)
make check    # every test of the overlay; exit status 0 = all passed
```

A second test compares the resulting Debian system (DTB + overlay, kernel
configuration, drivers, initramfs, WiFi firmware) with the Armbian system the
boards are proven with: `make equivalence`, or `make test` for both
([Equivalence with the proven system](#equivalence-with-the-proven-system-make-equivalence)).

ctnand-dt is one part of
[cubietruck-nand](https://github.com/Vicy-DE/cubietruck-nand). The design
documents cited below as `designs/…` are in that repository.

| File | What |
|---|---|
| `layout.json` | **Source of truth**: geometry, ECC, partitions, mlcguard pool and UBI region, BBT, U-Boot names |
| `gen-layout.py` | Validates `layout.json` and writes `generated/` (Python standard library only) |
| `generated/ctnand-partitions.dtsi` | The `partitions` node, `/include/`d by `ctnand.dtso` |
| `generated/uboot-mtdparts.config` | U-Boot defconfig fragment: `CONFIG_MTDIDS_DEFAULT`, `CONFIG_MTDPARTS_DEFAULT` |
| `generated/ctnand-layout.sh` | Shell constants (`CTNAND_*`) for the installer and tools |
| `generated/LAYOUT.md` | The layout as tables |
| `ctnand.dtso` / `ctnand.dtbo` | The overlay, source and committed build |
| `Makefile` | `make` regenerates and rebuilds, `make fetch` downloads the test inputs, `make check` runs the tests; `make fetch-all`, `make equivalence` and `make test` include the equivalence test |
| `fetch.sh` | Downloads the pinned third-party test inputs into `.cache/` and verifies them |
| `check-overlay.sh` | All tests (below) |
| `test/uboot-fdt-apply.c` | Applies the overlay with U-Boot's own libfdt, as `sysboot` does |
| `requirements-dtschema.txt` | Pinned Python packages for the `dt-validate` step |
| `test/equivalence/` | Equivalence test against the proven Armbian system: scripts, `accepted-risks.ini`, [README](test/equivalence/README.md), [full report](test/equivalence/REPORT.md) |

## Flash layout

Erase blocks are 2 MiB; block ranges are inclusive. The tables are copied from
[generated/LAYOUT.md](generated/LAYOUT.md); `make check` fails if they drift.

| Blocks | Offset | Size | Linux MTD | Linux | U-Boot | Content |
| --- | --- | --- | --- | --- | --- | --- |
| 0-3 | 0x0 | 8 MiB | `spl` | rw | `spl` | SPL in BROM boot0 format |
| 4-7 | 0x800000 | 8 MiB | `uboot` | rw | `uboot` | U-Boot proper, copies at blocks 4 and 6 |
| 8-11 | 0x1000000 | 8 MiB | `bootenv` | rw | `bootenv` | reserved for the bootloader |
| 12-35 | 0x1800000 | 48 MiB | `boot-a` | rw | `boot-a` | fallback FIT (kernel + initrd + DTB) |
| 36-59 | 0x4800000 | 48 MiB | `boot-b` | rw | `boot-b` | fallback FIT, previous known-good |
| 60-4091 | 0x7800000 | 8064 MiB | `rootfs-raw` | rw | split: `rootfs-pool` + `rootfs` | mlcguard pool + UBI (next table) |
| 4092-4095 | 0x1ff800000 | 8 MiB | none | - | none | on-flash bad-block table (main + mirror), no partition |

Inside `rootfs-raw` (mlcguard `lower=rootfs-raw`, `pool_blocks=128`, `unit_pages=2`: UBI's minimum I/O unit is 16384 bytes):

| Blocks | Offset | Offset in `rootfs-raw` | Size | PEBs | Linux | U-Boot | Content |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 60-187 | 0x7800000 | 0x0 | 256 MiB | 128 | mlcguard pool | `rootfs-pool` | mlcguard backup pool |
| 188-4091 | 0x17800000 | 0x10000000 | 7808 MiB | 3904 | MTD `rootfs` (mlcguard) | `rootfs` | UBI, volume "rootfs" |

Why it looks like this:

- **`rootfs-raw` versus `rootfs`.** UBI refuses to attach to an MLC partition.
  `mlcguard` binds to `rootfs-raw`, keeps its first 128 blocks as a backup
  pool against paired-page corruption, and exposes the rest as the MTD device
  `rootfs`, which UBI accepts. Linux therefore sees one partition; U-Boot has
  no mlcguard and gets the same bytes as two partitions (`rootfs-pool` and
  `rootfs`), so that it can attach UBI exactly where the UBI region starts.
- **`unit_pages=2`: UBI's minimum I/O unit is two flash pages (16384 bytes).**
  Measured on the chip on 2026-12-12: its pages come in couples (2j, 2j+1),
  the two halves of one word line, and the first page of an upper couple
  cannot be read until the second one is programmed. `mlcguard` therefore
  programs couples as a whole and reports the couple as the page size of
  `rootfs`; UBI's VID header is at 16384 and LEB data starts at 32768.
  **U-Boot sees 8192-byte pages on its `rootfs` partition and so expects the
  VID header at 8192: it can attach this UBI only once it uses the same
  minimum I/O unit** (`CTNAND_UBI_MIN_IO` in `generated/ctnand-layout.sh`).
  Until then its `ubi part rootfs` fails and it boots the FIT slots.
- **The last four blocks are in no partition.** The NAND core keeps the
  on-flash bad-block table there and looks for it there whatever the
  partitions say. A partition covering them would hand the table to UBI.
- **Every partition is read-only in U-Boot**, including the ones Linux may
  write. U-Boot has no protection against paired-page damage, so it must never
  write; a read-only partition also makes `ubi part rootfs` attach read-only.
  The "Linux" column above and U-Boot's flags are two separate sets (next
  section).

## Boot-chain partitions: writable from Linux

**Decision: in the Linux overlay `spl` and `uboot` are writable, guarded by
tooling.** Only one program is meant to write them, `ctnand-bootchain` (not
part of this repository, not written yet). The partition nodes carry no
`read-only` property.

Why:

- **Boot blocks age and the BROM cannot cope with that.** The BROM reads the
  SPL without read-retry and cannot be changed, so the margin has to be kept
  in the stored data: a monthly job counts the bit errors of every boot-block
  copy and rewrites a block before it becomes unreadable
  (`designs/03-uboot-design.md` §5.4). Read-only partitions would let it
  measure the decay but not repair it.
- **U-Boot updates come through apt.** `ctnand-bootchain install` writes new
  SPL and U-Boot copies from the running system (design 03 §8). With
  read-only partitions every update would need a boot with another device
  tree, by FEL or USB.
- **There is no way around the flag.** It cannot be lifted at run time, and
  Debian's kernel has `CONFIG_MTD_PARTITIONED_MASTER` off, so there is no
  whole-chip MTD device either.
- **The writer is built for it.** It finds partitions by name, takes the lock
  `/run/lock/ctnand-mtd`, verifies every copy after writing, and never
  rewrites a copy unless another verified copy exists (16 SPL copies in 4
  blocks, 2 to 4 U-Boot copies). A power cut during an update leaves a
  bootable mix of old and new.

**Remaining risk: the kernel no longer protects the boot chain.** Any process
running as root can erase or overwrite `spl` and `uboot`, on purpose or by
mistake: a `flash_erase` or `nandwrite` on the wrong `/dev/mtdN`, a script that
assumes MTD numbers from another board, a bug in our own tools. The redundant
copies limit the damage of a partial mistake (one block, one copy); erasing a
whole partition does not leave a bootable copy, and the board then needs FEL
recovery over USB. What reduces the risk is convention, not enforcement: look
MTD devices up by name, never by number, and leave these two partitions to
`ctnand-bootchain`.

### Two separate flag sets

| Who | Where it is stated in `layout.json` | Boot chain | Everything else |
|---|---|---|---|
| Linux (overlay, `CTNAND_PART_*_READ_ONLY`, tables) | `linux.boot_chain_read_only` for the partitions listed in `linux.boot_chain`; `read_only` of each other partition | writable | writable |
| U-Boot (`mtdparts`) | `uboot.all_read_only`, which must be `true` | read-only | read-only |

U-Boot never writes NAND in this design, so the generator does not look at
the Linux flags when it writes `generated/uboot-mtdparts.config`: every entry
is `ro`, and `"all_read_only": false` is rejected. `make check` verifies that
the file is byte-identical for both settings of the Linux switch.

### Going back to read-only

One line in `layout.json`, then regenerate:

```json
"boot_chain_read_only": true
```

```sh
make          # rewrites generated/ and ctnand.dtbo
make check    # names the two table rows of this README that need the new value
```

The effect is `read-only;` in the `spl` and `uboot` partition nodes,
`CTNAND_PART_SPL_READ_ONLY=1` and `CTNAND_PART_UBOOT_READ_ONLY=1`, and "ro" in
the tables. The kernel then refuses to open the two partitions for writing or
to erase them; reading, and so verifying, still works. What is lost is listed
under "Why" above. A boot-chain partition cannot carry a `read_only` of its
own: one fact in two places would sooner or later disagree.

`make check` tests both settings on every run, whichever one is committed: the
committed one must reproduce the committed files byte for byte, the other one
goes through the whole overlay test suite, and the two merged device trees
must differ in exactly the two `read-only` properties. `ctnand-bootchain`
should test `CTNAND_PART_SPL_READ_ONLY` and `CTNAND_PART_UBOOT_READ_ONLY`
first and say what is wrong, rather than fail with `EACCES`.

## The overlay

- **`target-path` only.** Debian's DTB has no `__symbols__`, so the overlay
  cannot name base labels. It references only its own labels, resolved through
  `__local_fixups__`; it is built without `-@`.
- **Pin groups.** `sun7i-a20.dtsi` defines no NAND pin groups, so the overlay
  adds `ctnand-pins` (PC0 NWE, PC1 NALE, PC2 NCLE, PC5 NRE#, PC8–PC15 NDQ0–7,
  PC16 NWP), `ctnand-cs0-pin` (PC4 NCE0) and `ctnand-rb0-pin` (PC6 NRB0), all
  function `nand0`. Own names, so they can never merge into a future base
  group. PC16 is included because U-Boot (`nand_pinmux_setup()`) and the BSP
  (`nand_wp`) mux it too. PC24 (NDQS) is only for DDR NAND and is left out.
  The base group `mmc2-pins` shares PC6 and PC8–PC11; its user `mmc@1c11000`
  stays disabled (checked).
- **DMA.** Nothing to add. The base NFC node already has
  `dmas = <&dma SUN4I_DMA_DEDICATED 3>` and `dma-names = "rxtx"`, which is what
  the 6.12 driver requests (`dma_request_chan(dev, "rxtx")`). If the channel is
  missing the driver warns and falls back to PIO. No `resets` on the A20.
- **Chip `nand@0`.** `reg = <0>` (CE0), `allwinner,rb = <0>` (RB0),
  `nand-ecc-strength = <40>`, `nand-ecc-step-size = <1024>`,
  `nand-on-flash-bbt`, and `nand-ecc-engine` pointing to the controller. In the
  6.12 bindings `nand-ecc-mode` is `deprecated`; `nand-ecc-engine = <&nfc>` is
  its replacement for on-host ECC. Without base labels the overlay gets the
  controller's phandle by labelling the fragment's `__overlay__` node; libfdt
  copies that `phandle` into the base node on merge. The kernel would choose
  on-host ECC without the property too (`sunxi_nand_chip_init()` defaults to
  it), and U-Boot's driver reads only `nand-ecc-mode` and also defaults to
  hardware ECC. No `nand-ecc-maximize`: the strength is pinned so U-Boot reads
  the same format (on this chip maximize would also give 40).
- **Partitions.** `compatible = "fixed-partitions"`, 2 address and 2 size
  cells (`rootfs-raw` is larger than 4 GiB). No partition is `read-only`
  (previous section). No `slc-mode` anywhere.
- **Partition order.** libfdt's overlay merge (fdtoverlay and U-Boot alike)
  puts each new node in front of the siblings added before it. The generated
  fragment therefore lists the partitions in reverse, so that the merged DTB
  and Linux's MTD numbering follow flash order: `mtd0` = `spl` … `mtd5` =
  `rootfs-raw`, then `mlcguard`'s `rootfs`. Tools should still look MTDs up by
  name (`CTNAND_PART_*_NAME`, `/sys/class/mtd/*/name`).

### CPU supply ramp delay (fragment@2)

`fragment@2` sets `regulator-ramp-delay = <1000>` (µV/µs) on
`/soc/i2c@1c2ac00/pmic@34/regulators/dcdc2`. That node is the AXP209's DCDC2,
`vdd-cpu`, and the `cpu-supply` of `cpu@0`.

**The problem it addresses.** Debian's DTB, like Armbian's, gives `vdd-cpu`
no ramp delay. AXP209 register 0x25 therefore stays 0x00 and
`regulator_set_voltage_time()` returns 0. When scaling up, cpufreq-dt raises
the voltage and switches the clock with no wait between the two. On the
bench (both cores loaded, NAND idle), a governor switching between two
frequencies stopped the board silently whenever the voltage step was 200 mV
or more: 312↔960 MHz (1.0↔1.4 V) after about 0.3 M transitions, 528↔960
(300 mV) after about 0.09 M, 720↔960 (200 mV) after about 0.4 M. 864↔960
(100 mV) ran 9.5 M transitions without a stop, and 912↔960 (same voltage)
17.1 M. With this fragment, 312↔960 ran 2.86 M transitions without a stop.

**What the property does in Linux 6.12** (6.12.121, Debian's kernel):

- `axp20x_set_ramp_delay()` (`drivers/regulator/axp20x-regulator.c`) is
  called once, at regulator registration. It writes bits 2 and 0 of
  register 0x25: bit 2 = 1 turns the DCDC2 ramp control on, and bit 0
  selects the rate (0 = 1.6 mV/µs, 1 = 0.8 mV/µs). It picks the slowest of
  the two rates that is at least the requested value: 1–800 gives 0.8,
  801–1600 gives 1.6. A value above 1600 returns `-EINVAL`, which fails the
  registration of every AXP209 regulator, so `make check` rejects it.
  1000 gives 1.6 mV/µs, and register 0x25 reads 0x04.
- After every voltage change, the regulator core sleeps
  ⌈|ΔV| / 1000⌉ µs (`_regulator_set_voltage_time()`,
  `_regulator_do_set_voltage()`): 400 µs for 1.0 → 1.4 V, against a nominal
  hardware ramp of 250 µs (16 steps of 25 mV every 15.625 µs). The margin
  covers the phase of the step timer, the settling of the output and the
  tolerance of the PMIC's oscillator. With 1600 the wait would equal the
  nominal ramp exactly.
- No `regulator-settling-time-up-us`. 6.12 uses a settling time only when
  no ramp delay is set, so one next to a ramp delay would be ignored
  without a message. The margin is therefore in the ramp value.
- The OPP core adds the same time to cpufreq-dt's transition latency
  (`dev_pm_opp_get_max_volt_latency()`, over all OPPs: 1.0 to 1.4 V).
  `cpuinfo_transition_latency` rises from 244144 to 644144 ns, and
  schedutil's default `rate_limit_us` from 366 to 966.

**Datasheet.** The AXP209 datasheet v1.0 (REG 25H) states the opposite
polarity for bit 2 (0 = on). The kernel and U-Boot treat 1 as on, and U-Boot
records the datasheet as wrong for the matching LDO3 bit. The 400 µs wait
covers a 1.0 → 1.4 V change under either reading.

## How Linux uses it

Debian's kernel has `CONFIG_OF_OVERLAY` off. The overlay must be applied
before the kernel starts, by U-Boot or by merging it into a DTB.

1. **extlinux via `u-boot-menu` (primary boot path).** Install the overlay as
   `/boot/dtbo/ctnand.dtbo` and set in `/etc/default/u-boot`:

   ```sh
   U_BOOT_FDT_OVERLAYS="ctnand.dtbo"
   # U_BOOT_FDT_OVERLAYS_DIR stays at its default /boot/dtbo
   ```

   `u-boot-update` (u-boot-menu 4.2.4, trixie; read from the package) then
   writes `fdtdir /usr/lib/linux-image-<version>/` and
   `fdtoverlays /boot/dtbo/ctnand.dtbo` into every label (with `/boot` on the
   root filesystem).

   > **Pitfall: `u-boot-update` silently drops the `fdtoverlays` line when the
   > `.dtbo` file is missing.** It prints nothing and exits 0. The next boot
   > then starts a kernel whose device tree has no NAND, and with the root
   > filesystem on NAND it ends in the initramfs shell.

   The packaging hook that runs after `u-boot-update` must therefore check
   the result and not the input: every boot entry of the generated
   `extlinux.conf` has to carry the overlay. A sketch of that check:

   ```sh
   conf=/boot/extlinux/extlinux.conf
   labels=$(grep -c '^label[[:space:]]' "$conf")
   with_overlay=$(grep -c '^[[:space:]]*fdtoverlays[[:space:]].*/ctnand\.dtbo' "$conf")
   if [ "$labels" -eq 0 ] || [ "$labels" -ne "$with_overlay" ]; then
       echo "ctnand: $conf: $with_overlay of $labels boot entries load ctnand.dtbo" >&2
       exit 1
   fi
   ```

   The same hook should apply the overlay to the DTB of the kernel being
   installed (`fdtoverlay`, or `check-overlay.sh NEW.dtb` on a build host),
   because U-Boot treats an overlay that does not apply as a warning, not as
   an error (next section).
2. **Merged DTB (fallback FIT slots, tests).**

   ```sh
   fdtoverlay -i /usr/lib/linux-image-$KVER/sun7i-a20-cubietruck.dtb \
              -o ctnand-$KVER.dtb ctnand.dtbo
   fdtput -t s ctnand-$KVER.dtb /chosen bootargs "$CMDLINE"   # FIT path only
   ```

   The overlay does not set `/chosen/bootargs`; the command line comes from
   extlinux `append` or from the FIT builder.

Kernel side: the initramfs needs `sunxi_nand`, `ofpart` (Debian has
`CONFIG_MTD_OF_PARTS=m`; it is loaded through its `fixed-partitions` alias),
`mlcguard`, `ubi` and `ubifs`. Command line: `ubi.mtd=rootfs` (mlcguard's
device, not `rootfs-raw`). Constants for tools: `. generated/ctnand-layout.sh`.

## How U-Boot uses it

- **Same overlay, U-Boot's libfdt.** `sysboot` loads the DTB from `fdtdir`,
  gives it 8 KiB of headroom (`fdt_shrink_to_minimum(fdt, 8192)`) and calls
  `fdt_overlay_apply()` for each `fdtoverlays` entry (needs
  `CONFIG_OF_LIBFDT_OVERLAY` and `fdtoverlay_addr_r`). The overlay uses 1097 of
  those 8192 bytes. A failed overlay only prints a message; the kernel would
  then boot without NAND, which is why the kernel hook tests every new DTB.
- **U-Boot's own NAND access** does not use this overlay: its control DT
  enables the NFC (patch P1 of `designs/03-uboot-design.md`), and its
  partitions come from `generated/uboot-mtdparts.config`. There `rootfs-raw` is
  split into `rootfs-pool` (blocks 60–187) and `rootfs` (blocks 188–4091,
  offset 0x17800000, size 0x1e8000000), because U-Boot has no mlcguard and has
  to attach UBI exactly at the UBI region. Every entry is `ro`, so
  `ubi part rootfs` attaches read-only. The BBT blocks are in no partition.

## Changing the layout

```sh
$EDITOR layout.json     # block ranges AND the stated hex offsets/sizes
make                    # ./gen-layout.py, then dtc; refuses inconsistent input
make check              # or ./check-overlay.sh [STOCK_DTB]
```

Commit `layout.json`, `generated/` and `ctnand.dtbo` together; `make check`
fails if any of them is stale. Needed on the host for `make`: `python3`,
`make` and `device-tree-compiler` (`dtc`). The tests need more (next section).

In `layout.json` the block numbers are authoritative. Offsets and sizes are
stated again in bytes, because bytes are what the device tree and U-Boot show,
and the generator refuses the file when the two disagree. It rejects, with a
message that names the field:

- partitions that overlap, leave a gap, do not start at block 0, reach past
  the chip or into the bad-block table; byte values that are not block-aligned
  or do not match their blocks;
- a pool or UBI region that does not tile `rootfs-raw` exactly, a pool that
  leaves no room for UBI, an mlcguard partition that is missing or read-only;
- ECC values the sunxi engine cannot do or that do not fit the OOB area, and
  `maximize`;
- names that are not safe as DT label, shell variable and `mtdparts` entry, or
  that clash;
- a boot-chain partition with a `read_only` of its own, a boot chain naming
  no or unknown partitions, and a writable U-Boot;
- missing, mistyped, unknown and duplicate keys. Unknown keys are errors so
  that a misspelt switch is never silently ignored; keys starting with `_`
  are comments.

Exit status of `gen-layout.py`: 0 ok, 1 `generated/` is stale (`--check`),
2 layout rejected. Nothing is written for a rejected layout.

## Tests: `make fetch`, then `make check`

Needed on the host (Debian package names): `make`, `gcc`, `python3`,
`python3-venv`, `python3-dev`, `device-tree-compiler` (`dtc`, `fdtoverlay`,
`fdtget`, `fdtput`), `curl`, `git`, and `dpkg` or `binutils`.

### `make fetch`

The tests compare the overlay with third-party files that are not in this
repository. `make fetch` (`./fetch.sh`) downloads them once into `.cache/`,
which git ignores:

| Input | Pinned to | Source | Download | Kept in `.cache/` |
|---|---|---|---|---|
| Debian's `sun7i-a20-cubietruck.dtb` | `linux-image-6.12.121+deb13-armmp` 6.12.121-1; sha256 of the package and of the DTB | deb.debian.org | 57 MB | 28 KB |
| Kernel DT bindings | Linux v6.12; commit id and a sha256 over the tree | github.com/torvalds/linux, as a shallow, blob-less, sparse fetch | 18 MB | 28 MB |
| U-Boot libfdt | v2023.01 and v2025.04; sha256 of each of the 13 files per version | source.denx.de | 0.5 MB | 0.5 MB |
| dtschema venv | `requirements-dtschema.txt` (exact versions) | pypi.org | about 10 MB | 27 MB |

If the git fetch of the bindings fails, `fetch.sh` falls back to the v6.12
release tarball from cdn.kernel.org (148 MB, sha256-pinned) and unpacks only
the bindings. source.denx.de redirects to the U-Boot project's GitLab.

Every download is checked before it is used, and only the one DTB is unpacked
from the Debian package. A second run verifies what is there and downloads
only what is missing or wrong; `./fetch.sh dtb` (or `bindings`, `uboot`,
`venv`) fetches one input alone. pylibfdt is built from source, which is why
`gcc` and the Python headers are needed. `make distclean` removes `.cache/`.

Debian removes a kernel package from its mirrors once a newer one replaces
it. When `make fetch` can no longer find the pinned package, move the pin in
`fetch.sh` to the current trixie kernel, or pass your own DTB to `make check`.

### `make check`

`make check` runs `./check-overlay.sh`, downloads nothing and writes only to
`build/`. Each check prints `PASS` or `FAIL`; the last line gives the totals.
Exit status: 0 all passed, 1 at least one failed, 2 could not run.

Nothing is skipped. If an input is missing, the run stops before the first
check with exit status 2, lists what is missing and says `run 'make fetch'`.
To use your own copies instead of `.cache/`:

| Variable | Meaning | Default |
|---|---|---|
| `STOCK_DTB` | Debian DTB to test against (with `./check-overlay.sh`: the first argument) | `.cache/debian/sun7i-a20-cubietruck.dtb` |
| `KSRC` | kernel tree; only `Documentation/devicetree/bindings` is read | `.cache/linux-6.12` |
| `UBOOT_TREES` | U-Boot trees, separated by spaces; only `scripts/dtc/libfdt` and `Makefile` are read | `.cache/u-boot-2023.01 .cache/u-boot-2025.04` |
| `DTSCHEMA_VENV` | Python venv with dtschema | `.cache/venv` |
| `CTNAND_CACHE` | the cache directory, for `fetch.sh` too | `.cache` |

For example, to test the DTB of a new Debian kernel before installing it:

```sh
make check STOCK_DTB=/usr/lib/linux-image-$KVER/sun7i-a20-cubietruck.dtb
```

What is checked:

1. `gen-layout.py --check`: layout valid, `generated/` up to date. 42 broken
   layouts, one per rule above, must each be rejected with the expected
   message, and nothing may be written for them.
2. `dtc` builds `ctnand.dtso` without any warning and without `-@`; the result
   equals the committed `ctnand.dtbo`.
3. Overlay structure: only `fragment@0`, `fragment@1`, `fragment@2`,
   `__local_fixups__`; each fragment has `target-path` and nothing else; every
   target exists as a node in the DTB.
4. `fdtoverlay` applies it. A harness built against the libfdt of U-Boot
   2023.01 and of U-Boot 2025.04 applies it within sysboot's 8 KiB, and the
   result is identical to `fdtoverlay`'s. The U-Boot trees are only read.
5. Every expected property, read with `fdtget` from the merged DTB: controller,
   pin groups (exact pins, function, no extra properties; pins shared with
   base groups only if their users are disabled), chip (exact property set),
   each partition (label, `reg`, `read-only` exactly where `layout.json` says),
   node order. The CPU supply `dcdc2`: `regulator-ramp-delay` = 1000, absent
   in the stock DTB, the node is `cpu@0`'s `cpu-supply`, exact property set,
   no settling time, a value `axp20x` accepts (1..1600). From the merged DTB,
   the register 0x25 value the board must show (0x04) and its
   `cpuinfo_transition_latency` (644144 ns).
6. Coverage, read back from the merged DTB: block-aligned, starting at 0,
   contiguous, no overlap, ending where the BBT starts, partitions + BBT =
   chip size, UBI region = block 188 at 0x17800000, 0x1e8000000 bytes, 3904
   blocks, ending with `rootfs-raw`.
7. U-Boot `mtdparts` against the DTB: every entry `ro`, the five boot
   partitions identical, pool + `rootfs` tile `rootfs-raw`, same total.
8. No `slc-mode` anywhere; with exactly the intended additions undone, the
   merged DTB decompiles identically to the stock DTB.
9. `dt-validate` against the 6.12 bindings: the merged DTB
   adds no message to those of the stock DTB, and none mentions the NAND,
   pin or `dcdc2` nodes. The stock DTB has two pre-existing messages (`cpu@0/1
   clock-latency`).
10. Both settings of `linux.boot_chain_read_only`: steps 2 to 9 again for the
    setting that is not committed, the comparison described in the section on
    the switch, and U-Boot's `mtdparts` unchanged by it with every entry `ro`.
11. The layout tables in this README equal `generated/LAYOUT.md`.

The first run builds `build/processed-schema.json` from the bindings (about
30 s); later runs take about 15 s.

## Equivalence with the proven system: `make equivalence`

`make check` shows that the overlay is correct. The equivalence test in
[test/equivalence/](test/equivalence/README.md) asks the other question: is
the new system (Debian 6.12.121 armmp DTB + `ctnand.dtbo`, Debian's kernel
configuration and firmware) equivalent to the proven one (Armbian 6.18 DTB +
BSP NAND overlay, Armbian 6.18.38) for every peripheral that worked? It needs
neither the board nor root rights and loads no module.

```sh
make fetch-all      # once: inputs of both tests; the Debian kernel package is downloaded once
make test           # make check, then make equivalence
```

Each row of its report is PASS, INTENDED (the NAND stack), DRIFT (differs
without effect) or REGRESSION-RISK. Result: **317 PASS, 29 INTENDED,
82 DRIFT, 3 REGRESSION-RISK**, all three accepted:

| ID | Risk | Settled by |
|---|---|---|
| R1 | Debian's DTB keeps the WiFi out-of-band interrupt (PH10) that Armbian's removed | bench cold-boot test; fallback: hook-generated merged DTB with the property deleted |
| R2 | `ubifs.ko` needs the `zstd` crypto module, which initramfs-tools does not add | packaging: the ctnand-boot initramfs hook adds `zstd`, `ubi`, `ubifs`, `deflate`, `sunxi_wdt` |
| R3 | Cypress WiFi firmware 5.90.254 instead of the proven AP6210 5.90.195.89 | bench test; fallback: the proven blob under the board-specific name |

`make equivalence` exits 0 while every REGRESSION-RISK it finds is listed in
`test/equivalence/accepted-risks.ini` with its current fingerprint, and
non-zero on a new or changed one, so it can gate a new Debian kernel, DTB or
overlay. The two tests are independent: `make check` writes `build/` and
`.cache/` here, the equivalence test only below `test/equivalence/`. Its
README has the conclusions, the Debian image checklist (packages, initramfs
modules, firmware) and how to accept or review a risk.

## Open items

1. **`ctnand-bootchain` does not exist yet.** The decision to leave `spl` and
   `uboot` writable relies on its safeguards (section "Boot-chain partitions").
   Until it exists nothing should write these two partitions from Linux.
2. **`designs/03-uboot-design.md` §3.3 still has the old U-Boot `mtdparts`** (`8064m(rootfs)ro`
   at block 60 and an `8m(bbt)ro` partition). Replace it with
   `generated/uboot-mtdparts.config`; the `bbt` partition is gone on purpose.
3. **NWP (PC16)** is muxed to the NFC, as U-Boot and the BSP do. That the NFC
   keeps WP# inactive is inferred from both of them writing successfully, not
   measured.
4. **The `nand-ecc-engine` phandle** is created by the overlay. If a future
   Debian DTB gives the NFC node a phandle (for example by building with `-@`),
   host libfdt ≥ 1.7 keeps the existing one and U-Boot's libfdt overwrites it.
   Both are harmless while nothing else in the base references the NFC;
   `check-overlay.sh NEW.dtb` covers it.
5. **`mtdids` name** `nand0=sunxi-nand.0` comes from `designs/03-uboot-design.md`; check it on
   the board (`mtdparts` in U-Boot) once the U-Boot build exists.
6. **Not run on hardware or in an emulator.** QEMU does not model the A20 NFC.
7. **dt-validate uses dtschema 2026.12**, newer than the kernel; older
   releases do not run on Python 3.14 (see `requirements-dtschema.txt`).

## License

GPL-2.0-or-later; every source file carries an SPDX identifier. `layout.json`
cannot carry one (JSON has no comments) and is under the same license.
