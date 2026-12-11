#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
#
# fetch-inputs.sh - download the pinned inputs of the equivalence test into
# .cache/ (next to this script) and reduce them to what the test reads.
#
# usage: fetch-inputs.sh [-h|--help] [INPUT...]
#        (default: all five inputs; the two optional ones are skipped, with
#        the reason, when their local copy is not given)
#
#   debian           linux-image-6.12.121+deb13-armmp (deb.debian.org): the
#                    stock DTB, the kernel config, an index of its modules and
#                    of the drivers built into the kernel image
#   armbian          linux-dtb-current-sunxi and linux-image-current-sunxi
#                    26.5.1 = 6.18.35 (apt.armbian.com): the Armbian DTB under
#                    the proven BSP overlay, config and index as above
#   armbian-6.18.38  optional: linux-image-current-sunxi 26.8.0-trunk.5 =
#                    6.18.38, the kernel the boards ran last. Armbian no
#                    longer serves it, so it comes from a local copy
#                    (ARMBIAN_6_18_38_IMAGE_DEB); without it the test compares
#                    against 6.18.35, whose config differs in AC300_PHY only
#   firmware         firmware-brcm80211 20250410-2 (deb.debian.org,
#                    non-free-firmware): the BCM43362 files Debian installs
#   proven-rootfs    optional: the rootfs image the boards ran
#                    (PROVEN_ROOTFS, ext4, not published): the BCM43362 files
#                    the proven system loaded and the 6.18.38 DTB it booted,
#                    read with debugfs; without it the test uses their
#                    recorded sha256
#
# An optional input that is named on the command line must succeed; left to
# the default it is skipped ("SKIP: reason") and the test reports what
# needed it as SKIP. Exit status: 0 done, 1 an input could not be fetched or
# verified, 2 usage.
#
# Every file is verified by sha256 before it is used: Armbian's pool can
# change a file under the same name, and a mirror may answer with an HTML page.
# Only the needed members are kept; the packages are deleted after unpacking.
# Nothing from a package is executed. Downloads send nothing but the request.
#
# environment (local copies instead of downloads; each is verified against
# the same sha256 as the download):
#   EQ_CACHE                    cache directory (default: .cache next to this script)
#   DEBIAN_IMAGE_DEB            linux-image-6.12.121+deb13-armmp_6.12.121-1_armhf.deb
#   ARMBIAN_DTB_DEB             linux-dtb-current-sunxi_26.5.1_armhf__6.18.35-*.deb
#   ARMBIAN_IMAGE_DEB           linux-image-current-sunxi_26.5.1_armhf__6.18.35-*.deb
#   ARMBIAN_6_18_38_IMAGE_DEB   linux-image-current-sunxi_26.8.0-trunk.5_armhf__6.18.38-*.deb
#   FIRMWARE_DEB                firmware-brcm80211_20250410-2_all.deb
#   PROVEN_ROOTFS               cubietruck-nand-rootfs-v2.1.img (uncompressed)
#
# Needs: curl, sha256sum, tar, dpkg-deb or ar, python3; debugfs (e2fsprogs)
# only for proven-rootfs.

set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
CACHE=${EQ_CACHE:-$HERE/.cache}
PY=(python3 -I)

# --- pins -------------------------------------------------------------------

# Debian: the same package as DEB_* in ../../fetch.sh (equivalence.py checks
# that the two stay in step).
DEB_KVER=6.12.121+deb13-armmp
DEB_FILE=linux-image-${DEB_KVER}_6.12.121-1_armhf.deb
DEB_SHA256=ba7f30e021f7ca3c37a73e9208e749ddd90dc80497cecc17877720b5910a08fa
DEB_URLS=(
	"https://deb.debian.org/debian-security/pool/updates/main/l/linux/$DEB_FILE"
	"https://deb.debian.org/debian/pool/main/l/linux/$DEB_FILE"
)
DEB_DTB_SHA256=6b089a4ba793662329076acdc00299e33866f425c5966d9279bed13c19452b47
DEB_CONFIG_SHA256=55a60b96bd6d409bea82a40de9cba04d0d635dd03303f58f9a506c1118a06af3

# Armbian 26.5.1 (6.18.35): the DTB the proven overlay was applied to, and the
# kernel that first booted the full system from NAND (HANDOFF B.10, B.11).
ARM_URL=https://apt.armbian.com/pool/main/l
ARM_HASH=6.18.35-Sacb7-D05ae-P70ba-C58cb-H1ee3-HK01ba-V014b-B4497-R448a
ARM_KVER=6.18.35-current-sunxi
ARM_DTB_FILE=linux-dtb-current-sunxi_26.5.1_armhf__$ARM_HASH.deb
ARM_DTB_DEB_SHA256=42d15a502e31c7adeecea3cd728cfc31cd69cef222ad791b51b14c5bcd1654a4
ARM_DTB_SHA256=b54a799a49d553295aa8184c3924ba4c762a4275314429c8f39c22de99f3a5ef
ARM_IMAGE_FILE=linux-image-current-sunxi_26.5.1_armhf__$ARM_HASH.deb
ARM_IMAGE_DEB_SHA256=32950d3279e028ec04e45cfd541202a8a05cb4efaec0019f0802bdc2f0e766ce
ARM_CONFIG_SHA256=6cc9171b0d5cd4f55e6939fbb53069795a8533b7dcf51978e989fc9e9bb2b09c

# Armbian 26.8.0-trunk.5 (6.18.38): the kernel of the final proven system
# (HANDOFF B.12, B.13). Gone from beta.armbian.com and apt.armbian.com
# (checked 2026-12-11); the URL is tried anyway, the pin decides.
ARM38_HASH=6.18.38-Se46d-D398d-P916d-C38b8-H1ee3-HK01ba-V014b-B5272-R448a
ARM38_KVER=6.18.38-current-sunxi
ARM38_IMAGE_FILE=linux-image-current-sunxi_26.8.0-trunk.5_armhf__$ARM38_HASH.deb
ARM38_IMAGE_DEB_SHA256=37aac91d8496a6bda9070a66b6f572d81ea339bb080d564a821885391328e6ee
ARM38_CONFIG_SHA256=e29e887bbf9d384c6b45f1e28a3f96b82599c81099799878f0f42e0de5ac005b

# firmware-brcm80211 of Debian 13 (non-free-firmware)
FW_FILE=firmware-brcm80211_20250410-2_all.deb
FW_SHA256=266cc703e2299f5253fd1ff9a1fd625d85a2c8e5a88b1a65fcc190ac384ce3d7
FW_URL=https://deb.debian.org/debian/pool/non-free-firmware/f/firmware-nonfree/$FW_FILE

# The rootfs image of the proven system (deliverables/image-v2.1, SHA256SUMS)
ROOTFS_SHA256=01aade4b2e76b7d9b9346742aa3ce38b83704b3206f8f609411aa18586b4f50c

# --- helpers ----------------------------------------------------------------

usage() { sed -n '3,/^$/s/^# \{0,1\}//p' "$0"; }
say() { printf '%s\n' "$*"; }
die() { printf 'fetch-inputs.sh: %s\n' "$*" >&2; exit 1; }
need() {
	local tool
	for tool in "$@"; do
		command -v "$tool" >/dev/null || die "$tool not found"
	done
}
sha256_of() { sha256sum "$1" | cut -d' ' -f1; }
has_sha256() { [ -f "$1" ] && [ "$(sha256_of "$1")" = "$2" ]; }
size_of() { du -sh "$1" | cut -f1; }

# download FILE SHA256 URL...: first URL whose content has the pinned sha256.
# A connection that breaks off is resumed, up to five times per URL (the
# packages are 40-60 MB, and a mirror may drop the stream); a file that is
# complete but wrong after a resume is fetched once more from the start.
download() {
	local file=$1 sha=$2 url try resumed
	shift 2
	mkdir -p "$(dirname "$file")"
	for url in "$@"; do
		say "  GET $url"
		rm -f "$file.part"
		resumed=0
		for try in 1 2 3 4 5 6; do
			if curl --fail --location --silent --show-error --proto '=https' \
				--retry 3 --connect-timeout 30 --continue-at - \
				--output "$file.part" "$url"; then
				if has_sha256 "$file.part" "$sha"; then
					mv "$file.part" "$file"
					return 0
				fi
				say "  sha256 mismatch (got $(sha256_of "$file.part"), $(stat -c %s "$file.part") bytes)"
				rm -f "$file.part"
				[ "$resumed" = 1 ] || break
				resumed=0
				say "  the download had been resumed; once more from the start"
			elif [ -s "$file.part" ] && [ "$try" -lt 6 ]; then
				say "  interrupted after $(stat -c %s "$file.part") bytes; resuming"
				resumed=1
			else
				break
			fi
		done
		rm -f "$file.part"
	done
	return 1
}

# obtain FILE SHA256 LOCAL URL...: LOCAL (if set) or a download, verified.
obtain() {
	local file=$1 sha=$2 local=$3
	shift 3
	if has_sha256 "$file" "$sha"; then
		return 0
	fi
	if [ -n "$local" ]; then
		[ -f "$local" ] || die "$local: no such file"
		has_sha256 "$local" "$sha" || die "$local: sha256 $(sha256_of "$local"), expected $sha"
		say "  local copy $local"
		mkdir -p "$(dirname "$file")"
		cp "$local" "$file.part" && mv "$file.part" "$file"
		return 0
	fi
	download "$file" "$sha" "$@"
}

# unpack DEB DIR [MEMBER...]: data.tar of DEB below DIR (all, or MEMBERs)
unpack() {
	local deb=$1 dir=$2 member flag
	shift 2
	rm -rf "$dir"
	mkdir -p "$dir"
	if command -v dpkg-deb >/dev/null; then
		dpkg-deb --fsys-tarfile "$deb" | tar -x -C "$dir" --no-same-owner --wildcards "$@"
	else
		need ar
		member=$(ar t "$deb" | grep '^data\.tar') || die "no data.tar in $deb"
		case $member in
		data.tar.xz) flag=--xz ;;
		data.tar.zst) flag=--zstd ;;
		data.tar.gz) flag=--gzip ;;
		data.tar) flag= ;;
		*) die "unknown compression: $member" ;;
		esac
		# shellcheck disable=SC2086  # $flag is empty for an uncompressed tar
		ar p "$deb" "$member" | tar -x $flag -C "$dir" --no-same-owner --wildcards "$@"
	fi
}

# take SRC DEST SHA256: copy one unpacked file into the cache, verified
take() {
	has_sha256 "$1" "$3" || die "$1: sha256 $(sha256_of "$1" 2>/dev/null || echo missing), expected $3"
	cp "$1" "$2.part" && mv "$2.part" "$2"
}

# kernel_inputs NAME DEB KVER CONFIG_SHA256 [DTB_IN_PACKAGE DTB_SHA256]:
# config, module index (modindex.py) and optionally the DTB of one kernel
# package, into $CACHE/NAME/
kernel_inputs() {
	local name=$1 deb=$2 kver=$3 config_sha=$4 out=$CACHE/$1 tmp=$CACHE/$1.unpack
	unpack "$deb" "$tmp"
	mkdir -p "$out"
	take "$tmp/boot/config-$kver" "$out/config" "$config_sha"
	rm -rf "$out/index"
	"${PY[@]}" "$HERE/modindex.py" "$tmp" "$kver" "$out/index.part" || die "modindex.py failed"
	mv "$out/index.part" "$out/index"
	if [ $# -ge 6 ]; then
		take "$tmp/$5" "$out/sun7i-a20-cubietruck.dtb" "$6"
	fi
	echo "$kver" >"$out/kver"
	rm -rf "$tmp"
}

# is_done NAME KEY, mark_done NAME KEY: an input is complete when its stamp
# holds KEY
is_done() { [ "$(cat "$CACHE/$1/.done" 2>/dev/null)" = "$2" ]; }
mark_done() { echo "$2" >"$CACHE/$1/.done"; }

# skip_optional NAME REASON: leave out an optional input. A copy in the cache
# that is no longer complete (made by another modindex.py) goes, so that the
# test never reads an index its code does not match.
skip_optional() {
	if [ -e "$CACHE/$1" ]; then
		rm -rf "${CACHE:?}/$1"
		say "  removed the outdated $CACHE/$1"
	fi
	say "  SKIP: $2"
}

# --- inputs -----------------------------------------------------------------

fetch_debian() {
	local key="$DEB_SHA256 $(sha256_of "$HERE/modindex.py")"
	say "debian: linux-image-$DEB_KVER"
	if is_done debian "$key"; then say "  up to date"; return; fi
	need curl tar
	obtain "$CACHE/dl/$DEB_FILE" "$DEB_SHA256" "${DEBIAN_IMAGE_DEB:-}" "${DEB_URLS[@]}" ||
		die "cannot get $DEB_FILE with sha256 $DEB_SHA256 (Debian drops superseded kernels: move the pin, see README.md)"
	kernel_inputs debian "$CACHE/dl/$DEB_FILE" "$DEB_KVER" "$DEB_CONFIG_SHA256" \
		"usr/lib/linux-image-$DEB_KVER/sun7i-a20-cubietruck.dtb" "$DEB_DTB_SHA256"
	rm -f "$CACHE/dl/$DEB_FILE"
	mark_done debian "$key"
	say "  $CACHE/debian ($(size_of "$CACHE/debian"))"
}

fetch_armbian() {
	local key="$ARM_DTB_DEB_SHA256 $ARM_IMAGE_DEB_SHA256 $(sha256_of "$HERE/modindex.py")"
	local out=$CACHE/armbian-6.18.35 tmp=$CACHE/armbian-dtb.unpack
	say "armbian: linux-dtb + linux-image-current-sunxi 26.5.1 ($ARM_KVER)"
	if is_done armbian-6.18.35 "$key"; then say "  up to date"; return; fi
	need curl tar
	obtain "$CACHE/dl/$ARM_DTB_FILE" "$ARM_DTB_DEB_SHA256" "${ARMBIAN_DTB_DEB:-}" \
		"$ARM_URL/linux-dtb-current-sunxi/$ARM_DTB_FILE" ||
		die "cannot get $ARM_DTB_FILE (set ARMBIAN_DTB_DEB to a local copy)"
	obtain "$CACHE/dl/$ARM_IMAGE_FILE" "$ARM_IMAGE_DEB_SHA256" "${ARMBIAN_IMAGE_DEB:-}" \
		"$ARM_URL/linux-6.18.35/$ARM_IMAGE_FILE" ||
		die "cannot get $ARM_IMAGE_FILE (set ARMBIAN_IMAGE_DEB to a local copy)"
	kernel_inputs armbian-6.18.35 "$CACHE/dl/$ARM_IMAGE_FILE" "$ARM_KVER" "$ARM_CONFIG_SHA256"
	unpack "$CACHE/dl/$ARM_DTB_FILE" "$tmp" "./boot/dtb-$ARM_KVER/sun7i-a20-cubietruck.dtb"
	take "$tmp/boot/dtb-$ARM_KVER/sun7i-a20-cubietruck.dtb" "$out/sun7i-a20-cubietruck.dtb" "$ARM_DTB_SHA256"
	rm -rf "$tmp" "$CACHE/dl/$ARM_DTB_FILE" "$CACHE/dl/$ARM_IMAGE_FILE"
	mark_done armbian-6.18.35 "$key"
	say "  $out ($(size_of "$out"))"
}

fetch_armbian_6_18_38() {
	local key="$ARM38_IMAGE_DEB_SHA256 $(sha256_of "$HERE/modindex.py")"
	say "armbian-6.18.38: linux-image-current-sunxi 26.8.0-trunk.5 ($ARM38_KVER)"
	if is_done armbian-6.18.38 "$key"; then say "  up to date"; return; fi
	if [ "$EXPLICIT" = 0 ] && [ -z "${ARMBIAN_6_18_38_IMAGE_DEB:-}" ]; then
		skip_optional armbian-6.18.38 "Armbian no longer serves this package and no local copy is given (ARMBIAN_6_18_38_IMAGE_DEB); the test compares against $ARM_KVER"
		return
	fi
	need tar
	obtain "$CACHE/dl/$ARM38_IMAGE_FILE" "$ARM38_IMAGE_DEB_SHA256" "${ARMBIAN_6_18_38_IMAGE_DEB:-}" \
		"$ARM_URL/linux-6.18.38/$ARM38_IMAGE_FILE" ||
		die "cannot get $ARM38_IMAGE_FILE: Armbian no longer serves it; set ARMBIAN_6_18_38_IMAGE_DEB to a local copy (sha256 $ARM38_IMAGE_DEB_SHA256)"
	kernel_inputs armbian-6.18.38 "$CACHE/dl/$ARM38_IMAGE_FILE" "$ARM38_KVER" "$ARM38_CONFIG_SHA256"
	rm -f "$CACHE/dl/$ARM38_IMAGE_FILE"
	mark_done armbian-6.18.38 "$key"
	say "  $CACHE/armbian-6.18.38 ($(size_of "$CACHE/armbian-6.18.38"))"
}

fetch_firmware() {
	local out=$CACHE/firmware-debian tmp=$CACHE/firmware.unpack
	say "firmware: $FW_FILE"
	if is_done firmware-debian "$FW_SHA256"; then say "  up to date"; return; fi
	need curl tar
	obtain "$CACHE/dl/$FW_FILE" "$FW_SHA256" "${FIRMWARE_DEB:-}" "$FW_URL" ||
		die "cannot get $FW_FILE with sha256 $FW_SHA256"
	unpack "$CACHE/dl/$FW_FILE" "$tmp" './usr/lib/firmware/brcm/brcmfmac43362*' \
		'./usr/lib/firmware/cypress/cyfmac43362*'
	rm -rf "$out"
	mkdir -p "$out"
	cp -a "$tmp/usr/lib/firmware/." "$out/"
	rm -rf "$tmp" "$CACHE/dl/$FW_FILE"
	mark_done firmware-debian "$FW_SHA256"
	say "  $out ($(find "$out" -name '*43362*' | wc -l) files)"
}

fetch_proven_rootfs() {
	local out=$CACHE/firmware-proven img=${PROVEN_ROOTFS:-} f key="$ROOTFS_SHA256 2"
	local dtb=/boot/dtb-$ARM38_KVER/sun7i-a20-cubietruck.dtb
	say "proven-rootfs: BCM43362 files and the $ARM38_KVER DTB of the proven rootfs"
	if is_done firmware-proven "$key"; then say "  up to date"; return; fi
	if [ -z "$img" ]; then
		[ "$EXPLICIT" = 0 ] || die "set PROVEN_ROOTFS to the proven rootfs image"
		skip_optional firmware-proven "the proven rootfs image is not published and no local copy is given (PROVEN_ROOTFS); the test uses the recorded sha256 of its files"
		return
	fi
	[ -f "$img" ] || die "$img: no such file (PROVEN_ROOTFS)"
	need debugfs
	has_sha256 "$img" "$ROOTFS_SHA256" || die "$img: not the proven rootfs (sha256 $ROOTFS_SHA256)"
	rm -rf "$out"
	mkdir -p "$out/brcm"
	# debugfs opens the image read-only unless -w is given
	for f in brcmfmac43362-sdio.bin brcmfmac43362-sdio.txt; do
		debugfs -R "dump /usr/lib/firmware/brcm/$f $out/brcm/$f" "$img" >/dev/null 2>&1
		[ -s "$out/brcm/$f" ] || die "$img: no /usr/lib/firmware/brcm/$f"
	done
	debugfs -R "ls -p /usr/lib/firmware/brcm" "$img" 2>/dev/null |
		awk -F/ 'NF > 5 && $6 ~ /^brcmfmac43362/ {print $6}' | LC_ALL=C sort >"$out/brcm-43362-listing.txt"
	# the DTB linux-dtb-current-sunxi 26.8.0-trunk.5 installed, which
	# ctnand-write-boot merged with the BSP overlay for the 6.18.38 boots
	debugfs -R "dump $dtb $out/sun7i-a20-cubietruck-$ARM38_KVER.dtb" "$img" >/dev/null 2>&1
	[ -s "$out/sun7i-a20-cubietruck-$ARM38_KVER.dtb" ] || die "$img: no $dtb"
	mark_done firmware-proven "$key"
	say "  $out"
}

# --- main -------------------------------------------------------------------

for what in "$@"; do
	case $what in
	debian | armbian | armbian-6.18.38 | firmware | proven-rootfs) ;;
	-h | --help) usage; exit 0 ;;
	*)
		printf "fetch-inputs.sh: unknown input '%s' (debian, armbian, armbian-6.18.38, firmware, proven-rootfs; -h for help)\n" "$what" >&2
		exit 2
		;;
	esac
done
# EXPLICIT=1: the inputs were named, so an optional one must succeed too
EXPLICIT=1
if [ $# -eq 0 ]; then
	EXPLICIT=0
	set -- debian armbian firmware armbian-6.18.38 proven-rootfs
fi
need sha256sum python3
mkdir -p "$CACHE"
for what in "$@"; do "fetch_${what//[.-]/_}"; done
rmdir "$CACHE/dl" 2>/dev/null || true
say "done: $CACHE ($(size_of "$CACHE"))"
