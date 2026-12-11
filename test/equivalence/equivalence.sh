#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
#
# equivalence.sh - build the two merged DTBs and run equivalence.py.
#
# usage: equivalence.sh [-h|--help]
#
# PROVEN = Armbian 26.5.1 sun7i-a20-cubietruck.dtb + proven/nand-bsp.dtbo,
#          checked byte for byte against the DTB the boards booted (sha256
#          below); kernel 6.18.38 if fetched, else 6.18.35.
# NEW    = Debian 6.12.121 sun7i-a20-cubietruck.dtb + ../../ctnand.dtbo
#          (the committed overlay), kernel 6.12.121+deb13-armmp.
#
# Reads .cache/ (fetch-inputs.sh), writes build/ next to this script only.
# Inputs that only exist as local copies (the 6.18.38 kernel package, the
# proven rootfs image) are optional: what needs them is reported as SKIP.
#
# Exit status:
#   0  no REGRESSION-RISK, or every one is accepted in accepted-risks.ini
#      with its current fingerprint
#   1  a REGRESSION-RISK that is new or has changed (named on stderr)
#   2  could not run (a tool or an input is missing, accepted-risks.ini is
#      malformed)
#
# environment:
#   EQ_CACHE        cache directory (default: .cache next to this script)
#   STOCK_DTB       Debian DTB to test instead of the pinned one, e.g. the DTB
#                   of a newer Debian kernel (the kernel config stays the
#                   pinned one)
#   OVERLAY         overlay to test instead of ../../ctnand.dtbo
#   PROVEN_DTB      the proven merged DTB itself (e.g. the board's copy)
#                   instead of rebuilding it; must have the pinned sha256
#   ACCEPTED_RISKS  file of accepted risks (default: accepted-risks.ini next
#                   to this script); set it to the empty string to make every
#                   REGRESSION-RISK fail

set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
CACHE=${EQ_CACHE:-$HERE/.cache}
OUT=$HERE/build
ACCEPTED=${ACCEPTED_RISKS-$HERE/accepted-risks.ini}

# The proven DTB: what chain-ct4/sun7i-a20-cubietruck-618-bsp.dtb holds, and
# the BSP overlay it was merged from (HANDOFF B.7).
PROVEN_DTB_SHA256=c74ab8da5c0f647f7a1d0f7819d3503e15a033bef3d673b8aec8195e8b50c7aa
BSP_DTBO_SHA256=9a52735040f29f1cb1380917cc2bc3e0b4cc999e8af287fdf04ae0c66ab96524

usage() { sed -n '3,/^$/s/^# \{0,1\}//p' "$0"; }
die() { printf 'FATAL %s\n' "$*" >&2; exit 2; }
sha256_of() { sha256sum "$1" | cut -d' ' -f1; }
rel() { printf '%s' "${1#"$REPO"/}"; }

case ${1:-} in
-h | --help) usage; exit 0 ;;
'') ;;
*) usage >&2; die "unexpected argument '$1'" ;;
esac

for tool in dtc fdtoverlay python3 sha256sum; do
	command -v "$tool" >/dev/null || die "$tool not found (Debian: device-tree-compiler, python3)"
done

STOCK=${STOCK_DTB:-$CACHE/debian/sun7i-a20-cubietruck.dtb}
OVL=${OVERLAY:-$REPO/ctnand.dtbo}
ARM35=$CACHE/armbian-6.18.35
ARM38=$CACHE/armbian-6.18.38
FW_PROVEN=$CACHE/firmware-proven
missing=()
for f in "$STOCK" "$OVL" "$CACHE/debian/config" "$CACHE/debian/index/modules.tsv" \
	"$ARM35/config" "$ARM35/index/modules.tsv" "$ARM35/sun7i-a20-cubietruck.dtb" \
	"$CACHE/firmware-debian/brcm" "$HERE/proven/nand-bsp.dtbo"; do
	[ -e "$f" ] || missing+=("$f")
done
if [ ${#missing[@]} -gt 0 ]; then
	printf 'missing input: %s\n' "${missing[@]}" >&2
	die "run 'make fetch' (./fetch-inputs.sh) first"
fi
[ -z "$ACCEPTED" ] || [ -f "$ACCEPTED" ] || die "$ACCEPTED: no such file (ACCEPTED_RISKS)"

mkdir -p "$OUT"

# --- proven DTB -------------------------------------------------------------

if [ -n "${PROVEN_DTB:-}" ]; then
	[ -f "$PROVEN_DTB" ] || die "$PROVEN_DTB: no such file (PROVEN_DTB)"
	[ "$(sha256_of "$PROVEN_DTB")" = "$PROVEN_DTB_SHA256" ] ||
		die "$PROVEN_DTB: not the proven DTB (sha256 $PROVEN_DTB_SHA256)"
	cp "$PROVEN_DTB" "$OUT/proven.dtb"
	proven_how="given: $PROVEN_DTB"
else
	# The overlay that was on the boards is committed (proven/nand-bsp.dtbo),
	# so the merge does not depend on what this host's dtc makes of the
	# source; that dtc reproduces it from proven/nand-bsp.dtso is checked,
	# and reported, but a dtc that orders the blob differently is no error.
	[ "$(sha256_of "$HERE/proven/nand-bsp.dtbo")" = "$BSP_DTBO_SHA256" ] ||
		die "proven/nand-bsp.dtbo: not the proven overlay (sha256 $BSP_DTBO_SHA256)"
	dtc -q -@ -I dts -O dtb -o "$OUT/nand-bsp.dtbo" "$HERE/proven/nand-bsp.dtso" ||
		die "dtc failed on proven/nand-bsp.dtso"
	if [ "$(sha256_of "$OUT/nand-bsp.dtbo")" = "$BSP_DTBO_SHA256" ]; then
		dtbo_how="rebuilt byte for byte from proven/nand-bsp.dtso with dtc -@"
	else
		dtbo_how="this dtc ($(dtc --version)) builds proven/nand-bsp.dtso differently: not rebuilt"
		printf 'note: %s; using the committed proven/nand-bsp.dtbo\n' "$dtbo_how" >&2
	fi
	fdtoverlay -i "$ARM35/sun7i-a20-cubietruck.dtb" -o "$OUT/proven.dtb" \
		"$HERE/proven/nand-bsp.dtbo" || die "fdtoverlay failed for the proven DTB"
	got=$(sha256_of "$OUT/proven.dtb")
	[ "$got" = "$PROVEN_DTB_SHA256" ] ||
		die "merged proven DTB has sha256 $got, expected $PROVEN_DTB_SHA256" \
			"(another fdtoverlay may lay the DTB out differently: pass the board's" \
			"DTB as PROVEN_DTB)"
	proven_how="merged: Armbian 26.5.1 DTB + proven/nand-bsp.dtbo (sha256 $BSP_DTBO_SHA256; $dtbo_how)"
fi

# --- new DTB ----------------------------------------------------------------

fdtoverlay -i "$STOCK" -o "$OUT/new.dtb" "$OVL" || die "fdtoverlay failed for the new DTB"

# --- optional inputs --------------------------------------------------------

opts=()
if [ -e "$ARM38/index/modules.tsv" ]; then
	pk=$ARM38
	opts+=(--proven-kernel-alt "$ARM35")
else
	pk=$ARM35
fi
fw_how="recorded sha256 (proven rootfs image not given)"
if [ -e "$FW_PROVEN/brcm-43362-listing.txt" ]; then
	opts+=(--fw-proven "$FW_PROVEN")
	fw_how="read from the proven rootfs image"
fi
dtb38=$FW_PROVEN/sun7i-a20-cubietruck-6.18.38-current-sunxi.dtb
if [ -e "$dtb38" ]; then
	opts+=(--armbian-dtb-6-18-38 "$dtb38" --armbian-dtb "$ARM35/sun7i-a20-cubietruck.dtb")
fi
[ -z "$ACCEPTED" ] || opts+=(--accepted-risks "$ACCEPTED")

inputs="proven DTB  $(sha256_of "$OUT/proven.dtb")  $proven_how
new DTB     $(sha256_of "$OUT/new.dtb")  $(rel "$STOCK") (sha256 $(sha256_of "$STOCK")) + $(rel "$OVL") (sha256 $(sha256_of "$OVL"))
proven kernel  $(cat "$pk/kver")  config sha256 $(sha256_of "$pk/config")
new kernel     $(cat "$CACHE/debian/kver")  config sha256 $(sha256_of "$CACHE/debian/config")
proven image   $(cat "$pk/index/image.txt")
new image      $(cat "$CACHE/debian/index/image.txt")
firmware    new: firmware-brcm80211 20250410-2; proven: $fw_how
"

rc=0
python3 -I "$HERE/equivalence.py" \
	--proven-dtb "$OUT/proven.dtb" --new-dtb "$OUT/new.dtb" \
	--proven-kernel "$pk" --new-kernel "$CACHE/debian" \
	--fw-new "$CACHE/firmware-debian" "${opts[@]}" \
	--inputs "$inputs" --fetch-sh "$REPO/fetch.sh" \
	--fetch-inputs-sh "$HERE/fetch-inputs.sh" --out "$OUT" || rc=$?
exit "$rc"
