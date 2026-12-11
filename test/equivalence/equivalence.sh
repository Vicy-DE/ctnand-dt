#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
#
# equivalence.sh - build the two merged DTBs and run equivalence.py.
#
# PROVEN = Armbian 26.5.1 sun7i-a20-cubietruck.dtb + proven/nand-bsp.dtso
#          (built with dtc -@), checked byte for byte against the DTB the
#          boards booted (sha256 below); kernel 6.18.38 if fetched, else 6.18.35.
# NEW    = Debian 6.12.121 sun7i-a20-cubietruck.dtb + ../../ctnand.dtbo
#          (the committed overlay), kernel 6.12.121+deb13-armmp.
#
# Reads .cache/ (fetch-inputs.sh), writes build/ only. Exit status: 0 no
# REGRESSION-RISK, 1 at least one, 2 could not run (an input is missing).
#
# environment:
#   EQ_CACHE    cache directory (default: .cache next to this script)
#   STOCK_DTB   Debian DTB to test instead of the pinned one, e.g. the DTB of
#               a newer Debian kernel (the kernel config stays the pinned one)
#   OVERLAY     overlay to test instead of ../../ctnand.dtbo
#   PROVEN_DTB  the proven merged DTB itself (e.g. the board's copy) instead
#               of rebuilding it; must have the pinned sha256

set -uo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
CACHE=${EQ_CACHE:-$HERE/.cache}
OUT=$HERE/build

# The proven DTB: what chain-ct4/sun7i-a20-cubietruck-618-bsp.dtb holds, and
# the BSP overlay it was merged from (HANDOFF B.7).
PROVEN_DTB_SHA256=c74ab8da5c0f647f7a1d0f7819d3503e15a033bef3d673b8aec8195e8b50c7aa
BSP_DTBO_SHA256=9a52735040f29f1cb1380917cc2bc3e0b4cc999e8af287fdf04ae0c66ab96524

die() { printf 'FATAL %s\n' "$*" >&2; exit 2; }
sha256_of() { sha256sum "$1" | cut -d' ' -f1; }
for tool in dtc fdtoverlay python3 sha256sum; do
	command -v "$tool" >/dev/null || die "$tool not found (Debian: device-tree-compiler, python3)"
done

missing=()
STOCK=${STOCK_DTB:-$CACHE/debian/sun7i-a20-cubietruck.dtb}
OVL=${OVERLAY:-$REPO/ctnand.dtbo}
for f in "$STOCK" "$OVL" "$CACHE/debian/config" "$CACHE/debian/index/modules.tsv" \
	"$CACHE/armbian-6.18.35/config" "$CACHE/armbian-6.18.35/index/modules.tsv" \
	"$CACHE/armbian-6.18.35/sun7i-a20-cubietruck.dtb" "$CACHE/firmware-debian/brcm"; do
	[ -e "$f" ] || missing+=("$f")
done
if [ ${#missing[@]} -gt 0 ]; then
	printf 'missing input: %s\n' "${missing[@]}" >&2
	die "run 'make fetch' (./fetch-inputs.sh) first"
fi

mkdir -p "$OUT"
if [ -n "${PROVEN_DTB:-}" ]; then
	[ "$(sha256_of "$PROVEN_DTB")" = "$PROVEN_DTB_SHA256" ] ||
		die "$PROVEN_DTB: not the proven DTB (sha256 $PROVEN_DTB_SHA256)"
	cp "$PROVEN_DTB" "$OUT/proven.dtb"
	proven_how="given: $PROVEN_DTB"
else
	dtc -q -@ -I dts -O dtb -o "$OUT/nand-bsp.dtbo" "$HERE/proven/nand-bsp.dtso" ||
		die "dtc failed on proven/nand-bsp.dtso"
	fdtoverlay -i "$CACHE/armbian-6.18.35/sun7i-a20-cubietruck.dtb" -o "$OUT/proven.dtb" \
		"$OUT/nand-bsp.dtbo" || die "fdtoverlay failed for the proven DTB"
	got=$(sha256_of "$OUT/proven.dtb")
	if [ "$got" != "$PROVEN_DTB_SHA256" ]; then
		die "rebuilt proven DTB has sha256 $got, expected $PROVEN_DTB_SHA256" \
			"(nand-bsp.dtbo: $(sha256_of "$OUT/nand-bsp.dtbo"), pinned $BSP_DTBO_SHA256;" \
			"a different dtc may order the overlay differently: pass the board's DTB as PROVEN_DTB)"
	fi
	proven_how="rebuilt: Armbian 26.5.1 DTB + proven/nand-bsp.dtso (dtc -@, sha256 $(sha256_of "$OUT/nand-bsp.dtbo"))"
fi
fdtoverlay -i "$STOCK" -o "$OUT/new.dtb" "$OVL" || die "fdtoverlay failed for the new DTB"

if [ -e "$CACHE/armbian-6.18.38/index/modules.tsv" ]; then
	pk=$CACHE/armbian-6.18.38
	alt=(--proven-kernel-alt "$CACHE/armbian-6.18.35")
else
	pk=$CACHE/armbian-6.18.35
	alt=()
fi
fwp=()
[ -e "$CACHE/firmware-proven/brcm-43362-listing.txt" ] && fwp=(--fw-proven "$CACHE/firmware-proven")
dtb38=()
f38=$CACHE/firmware-proven/sun7i-a20-cubietruck-6.18.38-current-sunxi.dtb
[ -e "$f38" ] && dtb38=(--armbian-dtb-6-18-38 "$f38" --armbian-dtb "$CACHE/armbian-6.18.35/sun7i-a20-cubietruck.dtb")

rel() { printf '%s' "${1#"$REPO"/}"; }
inputs="proven DTB  $(sha256_of "$OUT/proven.dtb")  $proven_how
new DTB     $(sha256_of "$OUT/new.dtb")  $(rel "$STOCK") (sha256 $(sha256_of "$STOCK")) + $(rel "$OVL") (sha256 $(sha256_of "$OVL"))
proven kernel  $(cat "$pk/kver")  config sha256 $(sha256_of "$pk/config")
new kernel     $(cat "$CACHE/debian/kver")  config sha256 $(sha256_of "$CACHE/debian/config")
proven image   $(cat "$pk/index/image.txt")
new image      $(cat "$CACHE/debian/index/image.txt")
firmware    new: firmware-brcm80211 20250410-2; proven: $(if [ ${#fwp[@]} -gt 0 ]; then echo "read from the proven rootfs image"; else echo "recorded sha256 (proven rootfs image not given)"; fi)
"

python3 -I "$HERE/equivalence.py" \
	--proven-dtb "$OUT/proven.dtb" --new-dtb "$OUT/new.dtb" \
	--proven-kernel "$pk" "${alt[@]}" --new-kernel "$CACHE/debian" \
	--fw-new "$CACHE/firmware-debian" "${fwp[@]}" "${dtb38[@]}" \
	--inputs "$inputs" --fetch-sh "$REPO/fetch.sh" \
	--fetch-inputs-sh "$HERE/fetch-inputs.sh" --out "$OUT"
