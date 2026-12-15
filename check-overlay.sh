#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
#
# check-overlay.sh - verify layout.json, its generated files and ctnand.dtbo
# against Debian's unmodified sun7i-a20-cubietruck.dtb.
#
# Runs entirely on the build host: no board, no root, no kernel module.
# Writes only to build/. The third-party inputs (Debian's DTB, kernel
# bindings, U-Boot's libfdt, dtschema) come from .cache/, which fetch.sh
# fills. See usage() below, or run with -h.

# No -e on purpose: a failed check is counted and the run continues, so that
# one run shows every problem.
set -uo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
CACHE=${CTNAND_CACHE:-$HERE/.cache}

usage() {
	cat <<EOF
usage: ${0##*/} [-h] [STOCK_DTB]

  STOCK_DTB      Debian's sun7i-a20-cubietruck.dtb to test against
                 (default: .cache/debian/sun7i-a20-cubietruck.dtb, the DTB of
                 linux-image-6.12.121+deb13-armmp)

environment:
  KSRC           kernel tree whose Documentation/devicetree/bindings
                 dt-validate uses (default: .cache/linux-6.12)
  UBOOT_TREES    U-Boot source trees whose scripts/dtc/libfdt is used,
                 separated by spaces
                 (default: .cache/u-boot-2023.01 .cache/u-boot-2025.04)
  DTSCHEMA_VENV  Python venv with dtschema (default: .cache/venv)
  CTNAND_CACHE   the cache directory itself (default: .cache)

"make fetch" (./fetch.sh) downloads all defaults. Every input is required:
nothing is skipped.

Exit status: 0 every check passed, 1 at least one failed, 2 could not run
(an input or a tool is missing).
EOF
}

case ${1:-} in
-h | --help) usage; exit 0 ;;
-*) usage >&2; exit 2 ;;
esac
[ $# -le 1 ] || { usage >&2; exit 2; }

STOCK=${1:-$CACHE/debian/sun7i-a20-cubietruck.dtb}
KSRC=${KSRC:-$CACHE/linux-6.12}
VENV=${DTSCHEMA_VENV:-$CACHE/venv}
if [ -n "${UBOOT_TREES:-}" ]; then
	read -r -a uboot_trees <<<"$UBOOT_TREES"
else
	uboot_trees=("$CACHE/u-boot-2023.01" "$CACHE/u-boot-2025.04")
fi
OUT=$HERE/build
GEN=(python3 -I "$HERE/gen-layout.py")

# Node paths in the merged DTB.
NFC=/soc/nand-controller@1c03000
PIO=/soc/pinctrl@1c20800
CHIP=$NFC/nand@0
PARTS=$CHIP/partitions
# vdd-cpu: the AXP209's DCDC2, cpu-supply of cpu@0 (fragment@2)
DCDC2=/soc/i2c@1c2ac00/pmic@34/regulators/dcdc2
CPU0=/cpus/cpu@0

# fragment@2: regulator-ramp-delay of vdd-cpu, in uV/us. axp20x_set_ramp_delay()
# (Linux 6.12) programs the slowest of the AXP209's two rates (1600, 800) that
# is at least this value and rejects anything above 1600 with -EINVAL, which
# fails the registration of every AXP209 regulator. The regulator core waits
# |dV| / VDD_CPU_RAMP us after each voltage change.
VDD_CPU_RAMP=1000
# what the board must show with it: AXP209 register 0x25 (bit 2 ramp control
# on, bit 0 = 0: 1.6 mV/us) and cpuinfo_transition_latency in ns
# (clock-latency 244144 + 400 us for 1.0 -> 1.4 V)
VDD_CPU_REG25=0x04
VDD_CPU_LATENCY_NS=644144

# linux.boot_chain of layout.json: the partitions that the switch
# linux.boot_chain_read_only governs (README.md, "Boot-chain partitions:
# writable from Linux"). Both settings of the switch are tested. Set in main().
BOOTCHAIN_PARTS=""

# ---------------------------------------------------------------------------
# reporting

passed=0 failed=0
ctx=""	# prefix for the checks of a non-default setting, e.g. "[spl/uboot rw] "
pass() { printf 'PASS  %s%s\n' "$ctx" "$*"; passed=$((passed + 1)); }
fail() { printf 'FAIL  %s%s\n' "$ctx" "$*"; failed=$((failed + 1)); }
note() { printf '      %s\n' "$*"; }
die()  { printf 'FATAL %s\n' "$*" >&2; exit 2; }
section() { printf '\n== %s%s\n' "$ctx" "$*"; }
# expect DESCRIPTION EXPECTED ACTUAL
expect() {
	if [ "$2" = "$3" ]; then pass "$1"; else fail "$1: expected '$2', got '$3'"; fi
}
# rel PATH: PATH relative to this directory, for messages
rel() { printf '%s' "${1#"$HERE"/}"; }

# ---------------------------------------------------------------------------
# device-tree helpers; DTB defaults to the merged DTB of the current suite

MERGED=""
# get TYPE NODE PROP [DTB]: property value, or <absent>
get() { fdtget -t "$1" "${4:-$MERGED}" "$2" "$3" 2>/dev/null || echo "<absent>"; }
# props NODE [DTB]: property names of NODE, sorted (libfdt merges reorder them)
props() { fdtget -p "${2:-$MERGED}" "$1" 2>/dev/null | LC_ALL=C sort | tr '\n' ' ' | sed 's/ $//'; }
# subnodes NODE [DTB]: names of the child nodes, in DTB order
subnodes() { fdtget -l "${2:-$MERGED}" "$1" 2>/dev/null | tr '\n' ' ' | sed 's/ $//'; }
# phandle NODE [DTB]
phandle() { get x "$1" phandle "${2:-}"; }
hex() { printf '%x' "$1"; }
# reg_cells OFFSET SIZE: the four cells of a 2+2-cell reg, as fdtget -t x prints them
reg_cells() {
	printf '%x %x %x %x' $(($1 >> 32)) $(($1 & 0xffffffff)) $(($2 >> 32)) $(($2 & 0xffffffff))
}
# decompile DTB: sorted dts on stdout, so that two DTBs compare by content
decompile() { dtc -I dtb -O dts -s "$1" 2>/dev/null; }
# all_nodes DTB [NODE]: every node path below NODE
all_nodes() {
	local n=${2:-/} c
	echo "$n"
	for c in $(fdtget -l "$1" "$n"); do all_nodes "$1" "${n%/}/$c"; done
}

# ---------------------------------------------------------------------------
# generator: validation, and rejection of broken layouts

# expect_rejected NAME MESSAGE: gen-layout.py must refuse build/bad-NAME.json
# with exit status 2 and an error that contains MESSAGE.
expect_rejected() {
	local name=$1 message=$2 rc
	"${GEN[@]}" --layout "$OUT/bad-$name.json" --outdir "$OUT/bad-out" --check \
		>/dev/null 2>"$OUT/bad-$name.log"
	rc=$?
	if [ $rc -eq 2 ] && grep -qF -- "$message" "$OUT/bad-$name.log"; then
		pass "generator rejects $name ('$message')"
	else
		fail "generator did not reject $name with '$message' (rc $rc, see build/bad-$name.log)"
	fi
}

# reject NAME MESSAGE PYTHON: PYTHON mutates the parsed layout.json (dict d);
# the result must be rejected.
reject() {
	python3 -I - "$HERE/layout.json" "$OUT/bad-$1.json" "$3" <<-'EOF' || die "cannot derive bad-$1.json"
	import json, sys
	with open(sys.argv[1]) as f:
	    d = json.load(f)
	exec(sys.argv[3])
	with open(sys.argv[2], "w") as f:
	    json.dump(d, f, indent=1)
	EOF
	expect_rejected "$1" "$2"
}

# reject_text NAME MESSAGE TEXT: TEXT is the whole file (for what json.dump cannot express).
reject_text() {
	printf '%s\n' "$3" >"$OUT/bad-$1.json"
	expect_rejected "$1" "$2"
}

check_generator() {
	section "layout.json and generated files"

	if "${GEN[@]}" --check 2>"$OUT/gen-check.log"; then
		pass "layout.json validates; generated/ is up to date"
	else
		fail "gen-layout.py --check (see build/gen-check.log)"
		sed 's/^/      /' "$OUT/gen-check.log" | head -n 20
	fi

	# Geometry of the partitions. Indices: 0 spl, 1 uboot, 2 bootenv, 3 boot-a,
	# 4 boot-b, 5 rootfs-raw.
	reject overlap       "overlaps"                 'd["partitions"][4]["first_block"] = 35; d["partitions"][4]["offset"] = "0x4600000"; d["partitions"][4]["size"] = "0x3200000"'
	reject gap           "gap between"              'd["partitions"][2]["last_block"] = 10; d["partitions"][2]["size"] = "0x600000"'
	reject bbt-covered   "covers bad-block-table"   'd["partitions"][5]["last_block"] = 4093; d["partitions"][5]["size"] = "0x1f8400000"'
	reject start-not-0   "must start at block 0"    'd["partitions"][0]["first_block"] = 1; d["partitions"][0]["offset"] = "0x200000"; d["partitions"][0]["size"] = "0x600000"'
	reject beyond-chip   "not inside 0-4095"        'd["partitions"][5]["last_block"] = 4096; d["partitions"][5]["size"] = "0x1fa000000"'
	reject inverted      "block range 11-8"         'd["partitions"][2]["first_block"] = 11; d["partitions"][2]["last_block"] = 8'
	reject size-mismatch "boot-a: size 0x3200000 does not match blocks" 'd["partitions"][3]["size"] = "0x3200000"'
	reject part-unaligned "boot-a: offset 0x1800800 is not a multiple" 'd["partitions"][3]["offset"] = "0x1800800"'
	reject no-partitions "the list is empty"        'd["partitions"] = []'
	reject bbt-moved     "bbt: must be the last 4 blocks" 'd["bbt"]["first_block"] = 4088; d["bbt"]["last_block"] = 4091; d["bbt"]["offset"] = "0x1ff000000"'
	reject chip-size     "chip: size"               'd["chip"]["size"] = "0x100000000"'
	reject chip-zero     "chip.blocks: must be greater than 0" 'd["chip"]["blocks"] = 0'

	# Names: they become DT labels, shell variables and mtdparts entries.
	reject duplicate-name "partition names not unique" 'd["partitions"][4]["name"] = "boot-a"'
	reject bad-name       "use only a-z, 0-9"       'd["partitions"][2]["name"] = "Boot Env"'
	reject name-clash     "clashes with a partition label" 'd["mlcguard"]["name"] = "rootfs-raw"'
	reject comment-end    "without '*/'"            'd["partitions"][2]["content"] = "reserved */ for the bootloader"'

	# mlcguard pool and UBI region must tile the lower partition.
	reject ubi-offset    "mlcguard.ubi: offset"     'd["mlcguard"]["ubi"]["offset"] = "0x17600000"'
	reject ubi-unaligned "mlcguard.ubi: offset 0x17800800 is not a multiple" 'd["mlcguard"]["ubi"]["offset"] = "0x17800800"'
	reject ubi-in-lower  "offset_in_lower must be"  'd["mlcguard"]["ubi"]["offset_in_lower"] = "0x10200000"'
	reject ubi-short     "mlcguard.ubi: must be blocks 188-4091" 'd["mlcguard"]["ubi"]["last_block"] = 4090; d["mlcguard"]["ubi"]["size"] = "0x1e7e00000"'
	reject pool-size     "mlcguard.pool: must be"   'd["mlcguard"]["pool_blocks"] = 127'
	reject pool-too-big  "pool_blocks 4032 must be 1..4031" 'd["mlcguard"]["pool_blocks"] = 4032'
	reject pool-zero     "pool_blocks 0 must be 1..4031" 'd["mlcguard"]["pool_blocks"] = 0'
	reject unit-zero     "unit_pages 0 must be 1..8" 'd["mlcguard"]["unit_pages"] = 0'
	reject unit-odd      "unit_pages 3 must be 1..8" 'd["mlcguard"]["unit_pages"] = 3'
	reject unit-big      "unit_pages 16 must be 1..8" 'd["mlcguard"]["unit_pages"] = 16'
	reject unit-missing  "unit_pages" 'del d["mlcguard"]["unit_pages"]'
	reject lower-unknown "is not a partition"       'd["mlcguard"]["lower"] = "rootfs"'
	reject lower-read-only "read_only must be false" 'd["partitions"][5]["read_only"] = True'

	# ECC: what the sunxi engine and U-Boot can agree on.
	reject ecc-maximize  "maximize must be false"   'd["ecc"]["maximize"] = True'
	reject ecc-strength  "strength 41 not one of"   'd["ecc"]["strength"] = 41'
	reject ecc-bytes     "ecc_bytes_per_step should be 70" 'd["ecc"]["ecc_bytes_per_step"] = 72'
	reject ecc-oob       "needs 928 OOB bytes"      'd["ecc"]["strength"] = 64; d["ecc"]["ecc_bytes_per_step"] = 112'
	reject ecc-no-bbt    "on_flash_bbt must be true" 'd["ecc"]["on_flash_bbt"] = False'

	# Write protection: one switch for Linux's boot chain, none for U-Boot.
	reject bootchain-own-flag "its flag is linux.boot_chain_read_only" 'd["partitions"][0]["read_only"] = True'
	reject bootchain-unknown  "linux.boot_chain: 'boot' is not a partition" 'd["linux"]["boot_chain"] = ["spl", "uboot", "boot"]'
	reject bootchain-empty    "expected a non-empty list of partition names" 'd["linux"]["boot_chain"] = []'
	reject bootchain-type     "linux.boot_chain_read_only: expected true or false" 'd["linux"]["boot_chain_read_only"] = "no"'
	reject uboot-writable     "uboot.all_read_only must be true" 'd["uboot"]["all_read_only"] = False'

	# Structure: missing, mistyped, unknown and duplicate keys.
	reject missing-key   "partitions[2].read_only: missing key" 'del d["partitions"][2]["read_only"]'
	reject wrong-type    "partitions[2].read_only: expected true or false" 'd["partitions"][2]["read_only"] = "yes"'
	reject bad-number    "chip.page_size: expected an integer" 'd["chip"]["page_size"] = "8k"'
	reject unknown-key   "partitions[0].writable: unknown key" 'd["partitions"][0]["writable"] = True'
	reject_text duplicate-key "duplicate key 'read_only'" '{"partitions": [{"name": "bootenv", "read_only": true, "read_only": false}]}'
	reject_text not-json      "bad-not-json.json:"       '{"id": "ctnand-mlc-1",'
	reject_text not-an-object "expected an object"       '[]'

	if [ -e "$OUT/bad-out" ]; then
		fail "the generator wrote output for a rejected layout (build/bad-out)"
	else
		pass "the generator writes nothing for a rejected layout"
	fi
}

# ---------------------------------------------------------------------------
# U-Boot libfdt harnesses, built once and used by every suite

harness_names=() harness_bins=()

# uboot_version TREE: e.g. 2025.04
uboot_version() {
	sed -n -e 's/^VERSION = //p' -e 's/^PATCHLEVEL = //p' "$1/Makefile" 2>/dev/null |
		head -n 2 | paste -sd. -
}

build_harnesses() {
	local tree lib id name bin c ok
	section "U-Boot libfdt harness"
	for tree in "${uboot_trees[@]}"; do
		lib=$tree/scripts/dtc/libfdt
		id=$(basename "$tree")
		name="U-Boot $(uboot_version "$tree") libfdt ($id)"
		bin=$OUT/uboot-fdt-apply-$id
		mkdir -p "$OUT/obj-$id"
		ok=1
		# U-Boot's sources are compiled as they are (-w); only the harness
		# itself has to be warning-free.
		for c in fdt fdt_ro fdt_rw fdt_wip fdt_overlay fdt_strerror fdt_sw fdt_addresses; do
			gcc -O2 -w -I"$lib" -c -o "$OUT/obj-$id/$c.o" "$lib/$c.c" || ok=0
		done
		gcc -O2 -Wall -Wextra -Werror -I"$lib" -o "$bin" "$HERE/test/uboot-fdt-apply.c" \
			"$OUT/obj-$id"/*.o || ok=0
		if [ $ok = 1 ]; then
			note "built $(rel "$bin") from $lib"
			harness_names+=("$name")
			harness_bins+=("$bin")
		else
			fail "$name: harness does not build"
		fi
	done
}

# ---------------------------------------------------------------------------
# overlay suite
#
# overlay_suite SRC OUTDIR: build SRC/ctnand.dtso (which includes
# SRC/generated/ctnand-partitions.dtsi), apply it to the stock DTB and check
# the result against SRC/generated/ctnand-layout.sh and SRC/layout.json.
# Leaves OUTDIR/ctnand.dtbo, OUTDIR/merged.dtb and OUTDIR/merged.dts behind.
overlay_suite() {
	local src=$1 out=$2
	local dtbo=$out/ctnand.dtbo
	local f t g p n u pp ph i bin name used
	MERGED=$out/merged.dtb
	mkdir -p "$out"
	# shellcheck source=generated/ctnand-layout.sh
	. "$src/generated/ctnand-layout.sh"

	# -----------------------------------------------------------------------
	section "build"

	if dtc -I dts -O dtb -o "$dtbo" "$src/ctnand.dtso" 2>"$out/dtc.log"; then
		if [ -s "$out/dtc.log" ]; then
			fail "dtc printed warnings:"; sed 's/^/      /' "$out/dtc.log"
		else
			pass "dtc builds ctnand.dtso without warnings (no -@)"
		fi
	else
		sed 's/^/      /' "$out/dtc.log"
		fail "dtc cannot build $(rel "$src/ctnand.dtso"); skipping the checks that need it"
		return
	fi
	if [ "$src" = "$HERE" ]; then
		if cmp -s "$dtbo" "$HERE/ctnand.dtbo"; then
			pass "committed ctnand.dtbo matches ctnand.dtso"
		else
			fail "committed ctnand.dtbo is stale; rebuild it with 'make' (README.md)"
		fi
	fi

	# -----------------------------------------------------------------------
	section "overlay structure"

	expect "top-level nodes: three fragments + local fixups only (no __fixups__, no __symbols__)" \
		"fragment@0 fragment@1 fragment@2 __local_fixups__" "$(subnodes / "$dtbo")"
	for f in fragment@0 fragment@1 fragment@2; do
		expect "$f: target-path only" "target-path" "$(props "/$f" "$dtbo")"
		t=$(get s "/$f" target-path "$dtbo")
		# the node, not a property of it: dcdc2 has no compatible
		if fdtget -p "$STOCK" "$t" >/dev/null 2>&1; then
			pass "$f: target $t exists in the stock DTB"
		else
			fail "$f: target $t missing in the stock DTB"
		fi
	done
	expect "stock DTB has no __symbols__ (why target-path is required)" "<absent>" \
		"$(fdtget -l "$STOCK" /__symbols__ >/dev/null 2>&1 && echo present || echo '<absent>')"

	# -----------------------------------------------------------------------
	section "apply"

	if fdtoverlay -i "$STOCK" -o "$MERGED" "$dtbo" 2>"$out/fdtoverlay.log"; then
		pass "fdtoverlay applies ctnand.dtbo to the stock DTB"
	else
		sed 's/^/      /' "$out/fdtoverlay.log"
		fail "fdtoverlay cannot apply ctnand.dtbo; skipping the checks that need the merged DTB"
		return
	fi
	decompile "$MERGED" >"$out/merged.dts"

	# The same with U-Boot's own libfdt, inside the headroom that sysboot gives.
	for i in "${!harness_bins[@]}"; do
		bin=${harness_bins[$i]} name=${harness_names[$i]}
		if used=$("$bin" "$STOCK" "$dtbo" "$out/merged-uboot-$i.dtb" 2>&1); then
			pass "$name applies it with sysboot's 8 KiB headroom; $used"
			if cmp -s <(decompile "$out/merged-uboot-$i.dtb") "$out/merged.dts"; then
				pass "$name result is identical to fdtoverlay's"
			else
				fail "$name result differs from fdtoverlay's"
			fi
		else
			fail "$name: $used"
		fi
	done

	# -----------------------------------------------------------------------
	section "controller $NFC"

	expect "compatible (unchanged)" "allwinner,sun4i-a10-nand" "$(get s "$NFC" compatible)"
	expect "status" "okay" "$(get s "$NFC" status)"
	expect "pinctrl-names" "default" "$(get s "$NFC" pinctrl-names)"
	expect "pinctrl-0 -> ctnand-pins, ctnand-cs0-pin, ctnand-rb0-pin" \
		"$(phandle "$PIO/ctnand-pins") $(phandle "$PIO/ctnand-cs0-pin") $(phandle "$PIO/ctnand-rb0-pin")" \
		"$(get x "$NFC" pinctrl-0)"
	expect "#address-cells" "1" "$(get u "$NFC" '#address-cells')"
	expect "#size-cells" "0" "$(get u "$NFC" '#size-cells')"
	expect "clock-names (from the base)" "ahb mod" "$(get s "$NFC" clock-names)"
	expect "dmas unchanged from the base" "$(get x "$NFC" dmas "$STOCK")" "$(get x "$NFC" dmas)"
	expect "dmas -> dma-controller@1c02000, dedicated DRQ 3" \
		"$(phandle /soc/dma-controller@1c02000) 1 3" "$(get x "$NFC" dmas)"
	expect "dma-names" "rxtx" "$(get s "$NFC" dma-names)"
	expect "only child node is nand@0" "nand@0" "$(subnodes "$NFC")"

	section "pin groups under $PIO"

	expect "ctnand-pins: pins" "PC0 PC1 PC2 PC5 PC8 PC9 PC10 PC11 PC12 PC13 PC14 PC15 PC16" \
		"$(get s "$PIO/ctnand-pins" pins)"
	expect "ctnand-cs0-pin: pins (NCE0)" "PC4" "$(get s "$PIO/ctnand-cs0-pin" pins)"
	expect "ctnand-rb0-pin: pins (NRB0)" "PC6" "$(get s "$PIO/ctnand-rb0-pin" pins)"
	for g in ctnand-pins ctnand-cs0-pin ctnand-rb0-pin; do
		expect "$g: function" "nand0" "$(get s "$PIO/$g" function)"
		expect "$g: properties" "function phandle pins" "$(props "$PIO/$g")"
	done
	# A pin of ours may also sit in a base pin group, but only if every node
	# that selects that group stays disabled: two enabled users of one pin
	# would fight over its mux.
	local ours shared users nodes
	ours=" $(get s "$PIO/ctnand-pins" pins) PC4 PC6 "
	nodes=$(all_nodes "$STOCK")
	for g in $(subnodes "$PIO" "$STOCK"); do
		shared=""
		for p in $(get s "$PIO/$g" pins "$STOCK"); do
			case $ours in *" $p "*) shared="$shared $p" ;; esac
		done
		[ -n "$shared" ] || continue
		ph=$(phandle "$PIO/$g")
		users=""
		for n in $nodes; do
			for pp in $(fdtget -p "$STOCK" "$n" | grep '^pinctrl-[0-9]'); do
				case " $(get x "$n" "$pp" "$STOCK") " in *" $ph "*) users="$users $n" ;; esac
			done
		done
		for u in $users; do
			expect "pins$shared also in base group $g: its user $u stays disabled" \
				"disabled" "$(get s "$u" status)"
		done
	done

	section "chip $CHIP"

	expect "reg (CE0)" "0" "$(get u "$CHIP" reg)"
	expect "allwinner,rb (RB0)" "0" "$(get u "$CHIP" allwinner,rb)"
	expect "nand-ecc-engine -> the controller (on-host ECC)" "$(phandle "$NFC")" \
		"$(get x "$CHIP" nand-ecc-engine)"
	expect "nand-ecc-strength" "$CTNAND_ECC_STRENGTH" "$(get u "$CHIP" nand-ecc-strength)"
	expect "nand-ecc-step-size" "$CTNAND_ECC_STEP_SIZE" "$(get u "$CHIP" nand-ecc-step-size)"
	expect "nand-on-flash-bbt present and empty" "" "$(get x "$CHIP" nand-on-flash-bbt)"
	expect "exact property set (no nand-ecc-maximize, no nand-ecc-mode)" \
		"allwinner,rb nand-ecc-engine nand-ecc-step-size nand-ecc-strength nand-on-flash-bbt reg" \
		"$(props "$CHIP")"
	expect "only child node is partitions" "partitions" "$(subnodes "$CHIP")"

	section "CPU supply $DCDC2"

	local ramp hw stock_props
	ramp=$(get u "$DCDC2" regulator-ramp-delay)
	expect "regulator-ramp-delay (uV/us)" "$VDD_CPU_RAMP" "$ramp"
	expect "regulator-ramp-delay absent in the stock DTB (added, not overridden)" "<absent>" \
		"$(get u "$DCDC2" regulator-ramp-delay "$STOCK")"
	expect "regulator-name (unchanged)" "vdd-cpu" "$(get s "$DCDC2" regulator-name)"
	expect "dcdc2 is the cpu-supply of $CPU0" "$(phandle "$DCDC2")" "$(get x "$CPU0" cpu-supply)"
	stock_props=$( (fdtget -p "$STOCK" "$DCDC2"; echo regulator-ramp-delay) | LC_ALL=C sort |
		tr '\n' ' ' | sed 's/ $//')
	expect "properties: the stock ones + regulator-ramp-delay" "$stock_props" "$(props "$DCDC2")"
	# 6.12 waits a settling time only when no ramp delay is set
	# (_regulator_set_voltage_time()): one next to it would be ignored.
	expect "no regulator-settling-time-* (6.12 ignores it next to a ramp delay)" "" \
		"$(props "$DCDC2" | tr ' ' '\n' | grep '^regulator-settling-time' | paste -sd' ' -)"
	# axp20x_set_ramp_delay(): 1..800 -> 800, 801..1600 -> 1600, else -EINVAL
	local ops lat
	ops=$(get u "$CPU0" operating-points)
	lat=$(get u "$CPU0" clock-latency)
	if ! [[ $ramp =~ ^[0-9]+$ ]]; then
		fail "no regulator-ramp-delay on dcdc2: reg 0x25 and the transition latency stay as they are"
	elif ((ramp < 1 || ramp > 1600)); then
		fail "axp20x rejects regulator-ramp-delay $ramp (must be 1..1600): no AXP209 regulator would register"
	else
		if ((ramp > 800)); then hw=1600; else hw=800; fi
		pass "axp20x accepts $ramp uV/us (1..1600): hardware ramp $hw uV/us"
		expect "AXP209 reg 0x25 after boot (bit 2 ramp on, bit 0 rate)" "$VDD_CPU_REG25" \
			"$(printf '0x%02x' $((0x04 | (hw == 800))))"
		# OPP v1 table of cpu@0: max - min voltage over all OPPs, and
		# clock-latency; cpufreq-dt's transition latency =
		# clock-latency + ceil(dV / ramp) us.
		if [ "$ops" != "<absent>" ] && [ "$lat" != "<absent>" ]; then
			expect "cpuinfo_transition_latency on the board (ns)" "$VDD_CPU_LATENCY_NS" \
				"$(awk -v r="$ramp" -v l="$lat" '{ min = $2; max = $2
					for (i = 2; i <= NF; i += 2) { if ($i < min) min = $i; if ($i > max) max = $i }
					printf "%d", l + int((max - min + r - 1) / r) * 1000 }' <<<"$ops")"
		else
			fail "$CPU0: no operating-points or clock-latency to compute the transition latency from"
		fi
	fi

	section "partitions $PARTS"

	expect "compatible" "fixed-partitions" "$(get s "$PARTS" compatible)"
	expect "#address-cells" "2" "$(get u "$PARTS" '#address-cells')"
	expect "#size-cells" "2" "$(get u "$PARTS" '#size-cells')"
	local v off size ro node want want_nodes=""
	for name in $CTNAND_PARTITIONS; do
		v=CTNAND_PART_${name^^}
		v=${v//-/_}
		off=${v}_OFFSET size=${v}_SIZE ro=${v}_READ_ONLY
		off=${!off} size=${!size} ro=${!ro}
		node=partition@$(hex "$off")
		want_nodes="$want_nodes $node"
		expect "$node: label" "$name" "$(get s "$PARTS/$node" label)"
		expect "$node: reg" "$(reg_cells "$off" "$size")" "$(get x "$PARTS/$node" reg)"
		if [ "$ro" = 1 ]; then want="label read-only reg"; else want="label reg"; fi
		expect "$node: properties" "$want" "$(props "$PARTS/$node")"
	done
	expect "merged partition nodes in flash order (Linux: mtd0 = spl)" "${want_nodes# }" \
		"$(subnodes "$PARTS")"
	# Write protection, checked against layout.json itself rather than
	# against the generator's own shell constants.
	local json_ro dtb_ro=""
	json_ro=$(python3 -I -c 'import json, sys
with open(sys.argv[1]) as f:
    d = json.load(f)
chain = d["linux"]["boot_chain"]
print(" ".join(p["name"] for p in d["partitions"] if
               (d["linux"]["boot_chain_read_only"] if p["name"] in chain else p["read_only"])))' \
		"$src/layout.json")
	for node in $(subnodes "$PARTS"); do
		case " $(props "$PARTS/$node") " in
		*" read-only "*) dtb_ro="$dtb_ro $(get s "$PARTS/$node" label)" ;;
		esac
	done
	dtb_ro=${dtb_ro# }
	expect "read-only partitions in the DTB = read_only partitions in layout.json" \
		"${json_ro:-none}" "${dtb_ro:-none}"

	section "coverage, from the merged DTB"

	# Read every partition back from the DTB, sort by offset (independent of node
	# order), then check alignment, overlap, gaps, BBT and totals.
	local end=0 total=0 ok=1 bs=$CTNAND_BLOCK_SIZE label oh ol sh sl lower_off=0 lower_end=0
	for node in $(subnodes "$PARTS"); do
		read -r oh ol sh sl <<<"$(get x "$PARTS/$node" reg)"
		echo "$(((0x$oh << 32) | 0x$ol)) $(((0x$sh << 32) | 0x$sl)) $(get s "$PARTS/$node" label)"
	done | sort -n >"$out/partitions.txt"
	while read -r off size label; do
		if ((off % bs || size % bs)); then
			fail "$label: not aligned to $bs-byte blocks"; ok=0
		fi
		if ((off < end)); then
			fail "$label (0x$(hex "$off")) overlaps the previous partition (ends 0x$(hex "$end"))"; ok=0
		elif ((off > end)); then
			fail "gap before $label: 0x$(hex "$end")-0x$(hex "$off")"; ok=0
		fi
		if ((off + size > CTNAND_BBT_OFFSET)); then
			fail "$label reaches into the BBT blocks $CTNAND_BBT_FIRST_BLOCK-$CTNAND_BBT_LAST_BLOCK"; ok=0
		fi
		end=$((off + size)) total=$((total + size))
		if [ "$label" = "$CTNAND_MLCGUARD_LOWER" ]; then lower_off=$off lower_end=$end; fi
	done <"$out/partitions.txt"
	[ $ok = 1 ] && pass "partitions start at 0, are block-aligned, contiguous and do not overlap"
	expect "last partition ends where the BBT starts (block $CTNAND_BBT_FIRST_BLOCK)" \
		"$(hex "$CTNAND_BBT_OFFSET")" "$(hex "$end")"
	expect "BBT is the last $CTNAND_BBT_BLOCKS blocks of the chip" \
		"$(hex "$CTNAND_CHIP_SIZE")" "$(hex $((CTNAND_BBT_OFFSET + CTNAND_BBT_SIZE)))"
	expect "partitions + BBT = chip size" "$(hex "$CTNAND_CHIP_SIZE")" \
		"$(hex $((total + CTNAND_BBT_SIZE)))"
	expect "UBI region = $CTNAND_MLCGUARD_LOWER + pool_blocks ($CTNAND_MLCGUARD_POOL_BLOCKS) blocks" \
		"$(hex $((lower_off + CTNAND_MLCGUARD_POOL_BLOCKS * bs)))" "$(hex "$CTNAND_UBI_OFFSET")"
	# Literal numbers on purpose: the bootloader design hard-codes where UBI
	# starts, so a layout change that moves it must be a conscious one.
	expect "UBI region = block 188 at 0x17800000" "188 17800000" \
		"$((CTNAND_UBI_OFFSET / bs)) $(hex "$CTNAND_UBI_OFFSET")"
	expect "UBI region ends with $CTNAND_MLCGUARD_LOWER; size 0x1e8000000 (3904 blocks)" \
		"$(hex "$lower_end") 1e8000000 3904" \
		"$(hex $((CTNAND_UBI_OFFSET + CTNAND_UBI_SIZE))) $(hex "$CTNAND_UBI_SIZE") $((CTNAND_UBI_SIZE / bs))"

	section "U-Boot mtdparts vs. the DTB"

	expect "mtdids" "nand0=sunxi-nand.0" "$CTNAND_UBOOT_MTDIDS"
	# Every entry: read-only; DT partitions identical; pool + UBI region tile the lower partition.
	local ub_ok=1 ub_total=0 e entries
	IFS=, read -r -a entries <<<"${CTNAND_UBOOT_MTDPARTS#*:}"
	for e in "${entries[@]}"; do
		if ! [[ $e =~ ^([0-9]+)m@(0x[0-9a-f]+)\(([a-z0-9-]+)\)ro$ ]]; then
			fail "mtdparts entry '$e' is not <N>m@<offset>(<name>)ro"; ub_ok=0; continue
		fi
		size=$((BASH_REMATCH[1] << 20)) off=$((BASH_REMATCH[2])) name=${BASH_REMATCH[3]}
		ub_total=$((ub_total + size))
		case $name in
		"$CTNAND_UBI_MTD")
			[ "$off $size" = "$((CTNAND_UBI_OFFSET)) $((CTNAND_UBI_SIZE))" ] ||
				{ fail "U-Boot $name is not the UBI region"; ub_ok=0; } ;;
		"$CTNAND_MLCGUARD_LOWER")
			fail "U-Boot must not have $name (it splits it)"; ub_ok=0 ;;
		*)
			node=$PARTS/partition@$(hex "$off")
			if [ "$(get s "$node" label)" = "$name" ]; then
				expect "U-Boot $name = DT $name" "$(get x "$node" reg)" "$(reg_cells "$off" "$size")"
			elif ((off == CTNAND_POOL_OFFSET && size == CTNAND_POOL_SIZE)); then
				pass "U-Boot $name = mlcguard pool (blocks $CTNAND_POOL_FIRST_BLOCK-$CTNAND_POOL_LAST_BLOCK)"
			else
				fail "U-Boot $name (0x$(hex "$off")+0x$(hex "$size")) matches no DT partition"; ub_ok=0
			fi ;;
		esac
	done
	[ $ub_ok = 1 ] && pass "U-Boot: every entry read-only; UBI partition '$CTNAND_UBI_MTD' at block $CTNAND_UBI_FIRST_BLOCK"
	expect "U-Boot partitions cover the same bytes as the DT partitions" "$(hex "$total")" \
		"$(hex "$ub_total")"

	# -----------------------------------------------------------------------
	section "nothing else"

	for f in "$dtbo" "$MERGED"; do
		n=$(dtc -I dtb -O dts "$f" 2>/dev/null | grep -c 'slc-mode')
		expect "no slc-mode in $(basename "$f")" "0" "$n"
	done
	# Undo exactly what the overlay is meant to add; the rest must equal the stock DTB.
	cp "$MERGED" "$out/reverted.dtb"
	fdtput -r "$out/reverted.dtb" "$CHIP" "$PIO/ctnand-pins" "$PIO/ctnand-cs0-pin" "$PIO/ctnand-rb0-pin"
	for p in pinctrl-names pinctrl-0 phandle; do
		fdtput -d "$out/reverted.dtb" "$NFC" "$p" 2>/dev/null
	done
	fdtput -t s "$out/reverted.dtb" "$NFC" status "$(get s "$NFC" status "$STOCK")"
	fdtput -d "$out/reverted.dtb" "$DCDC2" regulator-ramp-delay 2>/dev/null
	if diff -u <(decompile "$STOCK") <(decompile "$out/reverted.dtb") >"$out/collateral.diff"; then
		pass "no other node or property of the stock DTB is changed"
	else
		fail "the overlay changes more than intended (see $(rel "$out/collateral.diff"))"
	fi

	# -----------------------------------------------------------------------
	section "dt-validate against the kernel's bindings"

	# The processed schema takes about 30 s to build; it is shared by all
	# suites and rebuilt only when the kernel tree or the dtschema version changes.
	local schema=$OUT/processed-schema.json stamp
	stamp="$KSRC $("$VENV/bin/pip" freeze 2>/dev/null | grep -i '^dtschema==')"
	if [ ! -s "$schema" ] || [ "$(cat "$schema.stamp" 2>/dev/null)" != "$stamp" ]; then
		"$VENV/bin/dt-mk-schema" -j "$KSRC/Documentation/devicetree/bindings" \
			>"$schema" 2>"$OUT/dt-mk-schema.log" && echo "$stamp" >"$schema.stamp"
	fi
	if [ ! -s "$schema" ]; then
		fail "dt-mk-schema failed (see build/dt-mk-schema.log)"
		return
	fi
	note "schema: $KSRC bindings, ${stamp##* }"
	# The stock DTB has schema messages of its own. Validate both DTBs under
	# a common name so that the two reports compare line by line; only a
	# difference is ours.
	cp "$STOCK" "$out/stock.dtb"
	for t in stock merged; do
		(cd "$out" && "$VENV/bin/dt-validate" -s "$schema" "$t.dtb" 2>&1) |
			sed "s/$t\.dtb:/DTB:/g" >"$out/validate-$t.log"
	done
	if diff "$out/validate-stock.log" "$out/validate-merged.log" >"$out/validate.diff"; then
		pass "merged DTB adds no schema errors ($(grep -c '^DTB:' "$out/validate-stock.log") pre-existing in the stock DTB, none in our nodes)"
	else
		fail "dt-validate reports new errors (see $(rel "$out/validate.diff"))"
		sed 's/^/      /' "$out/validate.diff"
	fi
	if grep -qE 'nand|ctnand|partition|dcdc2|ramp' "$out/validate-merged.log"; then
		fail "dt-validate mentions the NAND nodes or dcdc2 (see $(rel "$out/validate-merged.log"))"
	else
		pass "dt-validate: controller, chip, partitions, pin groups and dcdc2 are clean"
	fi
}

# ---------------------------------------------------------------------------
# the switch linux.boot_chain_read_only, both settings
#
# For "ro" and "rw": derive a layout with the switch set accordingly,
# generate from it and build the overlay. The setting that
# equals the committed layout must reproduce the committed files byte for
# byte; it is already covered by the main suite. The other one gets the whole
# overlay suite again.

# derive_setting SETTING DIR
derive_setting() {
	mkdir -p "$2"
	python3 -I - "$HERE/layout.json" "$2/layout.json" "$1" <<-'EOF' || return 1
	import json, sys
	src, dst, setting = sys.argv[1:4]
	with open(src) as f:
	    d = json.load(f)
	d["linux"]["boot_chain_read_only"] = setting == "ro"   # the one line
	with open(dst, "w") as f:
	    json.dump(d, f, indent=1)
	EOF
	"${GEN[@]}" --layout "$2/layout.json" --outdir "$2/generated" >/dev/null 2>"$2/gen.log" || return 1
	cp "$HERE/ctnand.dtso" "$2/ctnand.dtso"
}

check_settings() {
	local s dir
	local -A dts=()	# setting -> decompiled merged DTB
	for s in ro rw; do
		dir=$OUT/setting-$s
		rm -rf "$dir"
		ctx="[${BOOTCHAIN_PARTS// //} $s] "
		if ! derive_setting "$s" "$dir"; then
			section "boot_chain_read_only switch"
			fail "cannot generate the layout (see $(rel "$dir/gen.log"))"
			continue
		fi
		if diff -r "$HERE/generated" "$dir/generated" >/dev/null; then
			# the committed setting
			ctx=""
			section "boot_chain_read_only switch: ${BOOTCHAIN_PARTS// //} $s is the committed setting"
			pass "layout.json with ${BOOTCHAIN_PARTS// //} $s regenerates generated/ byte for byte"
			if dtc -I dts -O dtb -o "$dir/ctnand.dtbo" "$dir/ctnand.dtso" 2>/dev/null &&
				cmp -s "$dir/ctnand.dtbo" "$HERE/ctnand.dtbo"; then
				pass "and rebuilds the committed ctnand.dtbo byte for byte"
			else
				fail "ctnand.dtbo built for ${BOOTCHAIN_PARTS// //} $s differs from the committed one"
			fi
			dts[$s]=$OUT/merged.dts
		else
			overlay_suite "$dir" "$dir/build"
			dts[$s]=$dir/build/merged.dts
		fi
	done
	ctx=""

	section "boot_chain_read_only switch: the two settings compared"
	if [ ! -s "${dts[ro]:-}" ] || [ ! -s "${dts[rw]:-}" ]; then
		fail "one of the two settings produced no merged DTB"
		return
	fi
	# One "read-only;" per boot-chain partition, present for ro and absent
	# for rw, and not a single other difference in the merged DTB.
	local n=0
	for s in $BOOTCHAIN_PARTS; do n=$((n + 1)); done
	expect "merged DTBs differ only by 'read-only' on ${BOOTCHAIN_PARTS// / and }" \
		"$n <read-only;" \
		"$(diff "${dts[ro]}" "${dts[rw]}" | grep '^[<>]' | tr -d ' \t' | sort | uniq -c | sed 's/^ *//' | paste -sd, -)"
	# U-Boot never writes NAND in this design, whatever Linux is allowed to do:
	# the Linux switch must not reach U-Boot's partition flags.
	if cmp -s "$OUT/setting-ro/generated/uboot-mtdparts.config" \
		"$OUT/setting-rw/generated/uboot-mtdparts.config" &&
		cmp -s "$OUT/setting-rw/generated/uboot-mtdparts.config" \
			"$HERE/generated/uboot-mtdparts.config"; then
		pass "U-Boot mtdparts are byte-identical for both settings (the Linux switch does not reach U-Boot)"
	else
		fail "U-Boot mtdparts depend on linux.boot_chain_read_only"
	fi
	local rw_entries
	rw_entries=$(sed -n 's/^CONFIG_MTDPARTS_DEFAULT="[^:]*:\(.*\)"$/\1/p' \
		"$HERE/generated/uboot-mtdparts.config" | tr ',' '\n' | grep -cv ')ro$')
	expect "U-Boot mtdparts: entries without 'ro'" "0" "$rw_entries"
	expect "ctnand-layout.sh: READ_ONLY=1 on $n partitions for ro, on none for rw" "$n 0" \
		"$(grep -c '_READ_ONLY=1$' "$OUT/setting-ro/generated/ctnand-layout.sh") $(grep -c '_READ_ONLY=1$' "$OUT/setting-rw/generated/ctnand-layout.sh")"
}

# ---------------------------------------------------------------------------
# README.md shows the layout table; it must not drift from the generated one.

check_readme() {
	section "README.md"
	local missing=0 line
	while IFS= read -r line; do
		grep -qxF -- "$line" "$HERE/README.md" || { missing=$((missing + 1)); note "missing: $line"; }
	done < <(grep '^|' "$HERE/generated/LAYOUT.md")
	expect "README.md contains every table row of generated/LAYOUT.md" "0" "$missing"
}

# ---------------------------------------------------------------------------

# preflight: every tool and every input must be there before the first check
# runs. A missing input is not a failed check and not a skipped one: the run
# stops with exit status 2 and says how to get it.
preflight() {
	local tool tree missing=()
	for tool in python3 dtc fdtoverlay fdtget fdtput gcc; do
		command -v "$tool" >/dev/null ||
			die "$tool not found (Debian: python3, device-tree-compiler, gcc)"
	done
	[ -r "$HERE/generated/ctnand-layout.sh" ] || die "generated/ is missing; run 'make'"

	[ -r "$STOCK" ] || missing+=("stock DTB: $STOCK")
	[ -d "$KSRC/Documentation/devicetree/bindings" ] ||
		missing+=("kernel bindings (KSRC): $KSRC/Documentation/devicetree/bindings")
	[ ${#uboot_trees[@]} -gt 0 ] || missing+=("U-Boot trees (UBOOT_TREES): none given")
	for tree in "${uboot_trees[@]}"; do
		[ -r "$tree/scripts/dtc/libfdt/fdt_overlay.c" ] ||
			missing+=("U-Boot libfdt (UBOOT_TREES): $tree/scripts/dtc/libfdt")
	done
	[ -x "$VENV/bin/dt-validate" ] && [ -x "$VENV/bin/dt-mk-schema" ] ||
		missing+=("dtschema venv (DTSCHEMA_VENV): $VENV/bin/dt-validate")
	if [ ${#missing[@]} -gt 0 ]; then
		{
			echo "FATAL missing test input:"
			printf '        %s\n' "${missing[@]}"
			echo "      run 'make fetch' to download the defaults into .cache/,"
			echo "      or point the variables at your own copies (${0##*/} -h)"
		} >&2
		exit 2
	fi
}

main() {
	preflight
	BOOTCHAIN_PARTS=$(python3 -I -c 'import json, sys
with open(sys.argv[1]) as f:
    print(" ".join(json.load(f)["linux"]["boot_chain"]))' "$HERE/layout.json") &&
		[ -n "$BOOTCHAIN_PARTS" ] || die "cannot read linux.boot_chain from layout.json"
	mkdir -p "$OUT"
	rm -rf "$OUT"/bad-*

	echo "stock DTB: $STOCK"
	echo "sha256:    $(sha256sum "$STOCK" | cut -d' ' -f1)"

	check_generator
	build_harnesses
	overlay_suite "$HERE" "$OUT"
	check_settings
	check_readme

	echo
	if [ $failed -eq 0 ]; then
		echo "ALL CHECKS PASSED ($passed passed, 0 failed, 0 skipped)"
	else
		echo "$failed CHECK(S) FAILED ($passed passed, 0 skipped)"
		exit 1
	fi
}

main
