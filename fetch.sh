#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
#
# fetch.sh - download the third-party inputs of check-overlay.sh into .cache/.
#
# Everything is pinned and verified: a file by its sha256, the kernel bindings
# by commit id and by a sha256 over the checked-out tree. A second run checks
# what is there and downloads only what is missing or wrong.
#
# usage: fetch.sh [dtb] [bindings] [uboot] [venv]      (default: all four)
#
#   dtb       Debian's sun7i-a20-cubietruck.dtb, out of the linux-image .deb
#   bindings  Documentation/devicetree/bindings of Linux v6.12, for dt-validate
#   uboot     scripts/dtc/libfdt of U-Boot v2023.01 and v2025.04
#   venv      Python venv with dtschema, from requirements-dtschema.txt
#
# Sources: deb.debian.org, github.com/torvalds (or cdn.kernel.org),
# source.denx.de (which redirects to the U-Boot project's GitLab), pypi.org.
# Needs: curl, git, sha256sum, tar, dpkg-deb or ar, python3 with venv,
# and gcc with the Python headers (pylibfdt is built from source).
#
# environment:
#   CTNAND_CACHE   where to put everything (default: .cache next to this script)
#   EQ_CACHE       cache of the equivalence test (default: test/equivalence/.cache);
#                  if it already holds the same DTB, that copy is used

set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
CACHE=${CTNAND_CACHE:-$HERE/.cache}

# --- pins -------------------------------------------------------------------

# The kernel package whose DTB the overlay is tested against. Debian keeps a
# package under debian-security until the next point release moves it to the
# main pool, and drops it from both once it is superseded; then this pin has
# to move to the current kernel (and README.md with it).
DEB_KVER=6.12.121+deb13-armmp
DEB_FILE=linux-image-${DEB_KVER}_6.12.121-1_armhf.deb
DEB_SHA256=ba7f30e021f7ca3c37a73e9208e749ddd90dc80497cecc17877720b5910a08fa
DEB_URLS=(
	"https://deb.debian.org/debian-security/pool/updates/main/l/linux/$DEB_FILE"
	"https://deb.debian.org/debian/pool/main/l/linux/$DEB_FILE"
)
DTB_NAME=sun7i-a20-cubietruck.dtb
DTB_SHA256=6b089a4ba793662329076acdc00299e33866f425c5966d9279bed13c19452b47

# Bindings of the kernel series Debian 13 ships. dtschema is newer than the
# kernel; the checks only compare the merged DTB with the stock one.
LINUX_TAG=v6.12
LINUX_COMMIT=adc218676eef25575469234709c2d87185ca223a
# First choice: a partial fetch from Linus' tree on GitHub, a few MB. The
# git server of kernel.org ignores the blob filter and would send the whole
# tree, so the second choice is the release tarball (148 MB), of which only
# the bindings are unpacked.
LINUX_GIT=https://github.com/torvalds/linux.git
LINUX_TARBALL=linux-${LINUX_TAG#v}.tar.xz
LINUX_TARBALL_URL=https://cdn.kernel.org/pub/linux/kernel/v6.x/$LINUX_TARBALL
LINUX_TARBALL_SHA256=b1a2562be56e42afb3f8489d4c2a7ac472ac23098f1ef1c1e40da601f54625eb
BINDINGS=Documentation/devicetree/bindings
BINDINGS_SHA256=68383412b4495347260ce174bb26830fc4b79daaaadbe39b32a901e75c04084c

# U-Boot: only what test/uboot-fdt-apply.c is compiled against, plus the
# top-level Makefile, from which check-overlay.sh reads the version.
UBOOT_URL=https://source.denx.de/u-boot/u-boot/-/raw
UBOOT_FILES_2023_01="
9257a5930e39454b5167fc5eb6a8f62829f68a0b6c34e4442abaf28072b2f984  Makefile
71c367fbc701556e2ab3f556b12a3662d8e1aa30dbd961ccc2188ca2a3c898cc  scripts/dtc/libfdt/fdt.c
9f27845fd30ab581f41e003ceb81cf86f3c37f99f6e05a7370923901718837a5  scripts/dtc/libfdt/fdt_ro.c
84fc8952d9bcadf5e0e7de475172c34301f6cc896929a8745f0e2bb77c978432  scripts/dtc/libfdt/fdt_rw.c
a26966b2d991b432473f5c7f6740a3db97ae51313da0ad9eba56048d56c06c73  scripts/dtc/libfdt/fdt_wip.c
7365e36cfe78eff0e5d5215e16117605887ce4db698c9698d868db16994df711  scripts/dtc/libfdt/fdt_overlay.c
6eccc76d37f8789c6af9a50d6bfc7cbc5c281edc95ee93100294d6ada039d931  scripts/dtc/libfdt/fdt_strerror.c
b081c490d5cf3d4b856fdf23b1b29b873f0fda87bd7ad121486813dc3c0ac4a9  scripts/dtc/libfdt/fdt_sw.c
8c9c754345ce105bf55f2597173d55a69a557c3854e0eb7ac6b3a87991d4fd93  scripts/dtc/libfdt/fdt_addresses.c
0841a268996ad929ee062303409b9f1bd536c1dfce8516fc121bed3331e41f4e  scripts/dtc/libfdt/fdt.h
7c03a89c45f1fb91c0fdf44eefda4380d72ed8db4fd4d7dd1f73830dc1deffd6  scripts/dtc/libfdt/libfdt.h
273bb264cacd60bb005cfa558bee084558469b9107eaf40d7e1362571ed1bc94  scripts/dtc/libfdt/libfdt_env.h
60b5b50538246a5ec265b52425c89ada993406a4acf35c8c3643be9feb8a2134  scripts/dtc/libfdt/libfdt_internal.h
"
UBOOT_FILES_2025_04="
c868fba80b044382911ce394ae0462a55156a595019dd0f6047a750a23b260cb  Makefile
71c367fbc701556e2ab3f556b12a3662d8e1aa30dbd961ccc2188ca2a3c898cc  scripts/dtc/libfdt/fdt.c
6d7534f83c3f7086b3c14a664a852f07facfdcfe348d83937a094176e8e0925c  scripts/dtc/libfdt/fdt_ro.c
84fc8952d9bcadf5e0e7de475172c34301f6cc896929a8745f0e2bb77c978432  scripts/dtc/libfdt/fdt_rw.c
a26966b2d991b432473f5c7f6740a3db97ae51313da0ad9eba56048d56c06c73  scripts/dtc/libfdt/fdt_wip.c
7365e36cfe78eff0e5d5215e16117605887ce4db698c9698d868db16994df711  scripts/dtc/libfdt/fdt_overlay.c
6eccc76d37f8789c6af9a50d6bfc7cbc5c281edc95ee93100294d6ada039d931  scripts/dtc/libfdt/fdt_strerror.c
b081c490d5cf3d4b856fdf23b1b29b873f0fda87bd7ad121486813dc3c0ac4a9  scripts/dtc/libfdt/fdt_sw.c
8c9c754345ce105bf55f2597173d55a69a557c3854e0eb7ac6b3a87991d4fd93  scripts/dtc/libfdt/fdt_addresses.c
0841a268996ad929ee062303409b9f1bd536c1dfce8516fc121bed3331e41f4e  scripts/dtc/libfdt/fdt.h
cb0e3dc5bcbef11fdaffc4e4aada7821b6f0505c1569aed8f10f9ca724d2ec59  scripts/dtc/libfdt/libfdt.h
273bb264cacd60bb005cfa558bee084558469b9107eaf40d7e1362571ed1bc94  scripts/dtc/libfdt/libfdt_env.h
60b5b50538246a5ec265b52425c89ada993406a4acf35c8c3643be9feb8a2134  scripts/dtc/libfdt/libfdt_internal.h
"

# --- helpers ----------------------------------------------------------------

say() { printf '%s\n' "$*"; }
die() { printf 'fetch.sh: %s\n' "$*" >&2; exit 1; }
need() {
	local tool
	for tool in "$@"; do
		command -v "$tool" >/dev/null || die "$tool not found"
	done
}
sha256_of() { sha256sum "$1" | cut -d' ' -f1; }
# has_sha256 FILE SHA256
has_sha256() { [ -f "$1" ] && [ "$(sha256_of "$1")" = "$2" ]; }
size_of() { du -sh "$1" | cut -f1; }

# download FILE SHA256 URL...: fetch the first URL that works into FILE and
# verify it. A partial download (FILE.part) is resumed. Nothing is sent but
# the request itself.
download() {
	local file=$1 sha=$2 url
	shift 2
	mkdir -p "$(dirname "$file")"
	for url in "$@"; do
		[ -n "${quiet:-}" ] || say "  GET $url"
		if curl --fail --location --silent --show-error --proto '=https' \
			--retry 3 --connect-timeout 30 --continue-at - \
			--output "$file.part" "$url"; then
			if has_sha256 "$file.part" "$sha"; then
				mv "$file.part" "$file"
				return 0
			fi
			say "  sha256 mismatch: expected $sha, got $(sha256_of "$file.part")"
			rm -f "$file.part"
		fi
	done
	die "cannot download $(basename "$file") with sha256 $sha"
}

# tree_sha256 DIR: one sha256 over the names and contents of all files
tree_sha256() {
	(cd "$1" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1)
}

# --- dtb --------------------------------------------------------------------

fetch_dtb() {
	local dir=$CACHE/debian deb member flag shared
	local dtb=$dir/$DTB_NAME path=./usr/lib/linux-image-$DEB_KVER/$DTB_NAME
	say "dtb: $DTB_NAME of linux-image-$DEB_KVER"
	if has_sha256 "$dtb" "$DTB_SHA256"; then
		say "  up to date"
		return
	fi
	# The equivalence test unpacks the same package (test/equivalence/
	# fetch-inputs.sh, same pins): take its copy of the DTB rather than
	# download the package a second time. "make fetch-all" fetches in that order.
	shared=${EQ_CACHE:-$HERE/test/equivalence/.cache}/debian/$DTB_NAME
	if has_sha256 "$shared" "$DTB_SHA256"; then
		mkdir -p "$dir"
		cp "$shared" "$dtb.part"
		mv "$dtb.part" "$dtb"
		say "  copied from $shared (same package, sha256 verified)"
		return
	fi
	need curl tar
	deb=$dir/$DEB_FILE
	has_sha256 "$deb" "$DEB_SHA256" || download "$deb" "$DEB_SHA256" "${DEB_URLS[@]}"
	say "  downloaded $(size_of "$deb")"
	# Only the one DTB is unpacked; nothing from the package is run.
	if command -v dpkg-deb >/dev/null; then
		dpkg-deb --fsys-tarfile "$deb" | tar -xO "$path" >"$dtb.part"
	else
		need ar
		member=$(ar t "$deb" | grep '^data\.tar') || die "no data.tar in $DEB_FILE"
		case $member in
		data.tar.xz) flag=--xz ;;
		data.tar.zst) flag=--zstd ;;
		data.tar.gz) flag=--gzip ;;
		data.tar) flag= ;;
		*) die "unknown compression: $member" ;;
		esac
		# shellcheck disable=SC2086  # $flag is empty for an uncompressed tar
		ar p "$deb" "$member" | tar -xO $flag "$path" >"$dtb.part"
	fi
	has_sha256 "$dtb.part" "$DTB_SHA256" || die "$DTB_NAME: sha256 mismatch after unpacking"
	mv "$dtb.part" "$dtb"
	rm -f "$deb"	# 57 MB, and the DTB is all that is needed from it
	say "  $dtb"
}

# --- bindings ---------------------------------------------------------------

# bindings_from_git DIR: shallow, blob-less fetch of the one commit, then a
# sparse checkout that pulls only the blobs below the bindings directory.
bindings_from_git() {
	local tmp=$1 got
	command -v git >/dev/null || return 1
	say "  git fetch $LINUX_GIT ($LINUX_COMMIT)"
	git init --quiet "$tmp" &&
		git -C "$tmp" remote add origin "$LINUX_GIT" &&
		git -C "$tmp" sparse-checkout set --no-cone "/$BINDINGS/" &&
		git -C "$tmp" fetch --quiet --depth 1 --filter=blob:none origin "$LINUX_COMMIT" &&
		git -C "$tmp" -c advice.detachedHead=false checkout --quiet FETCH_HEAD || return 1
	got=$(git -C "$tmp" rev-parse HEAD)
	[ "$got" = "$LINUX_COMMIT" ] || die "Linux $LINUX_TAG: got commit $got, expected $LINUX_COMMIT"
	say "  downloaded $(size_of "$tmp/.git")"
	rm -rf "$tmp/.git"
}

# bindings_from_tarball DIR
bindings_from_tarball() {
	local tmp=$1 tarball=$CACHE/$LINUX_TARBALL
	need curl tar
	has_sha256 "$tarball" "$LINUX_TARBALL_SHA256" ||
		download "$tarball" "$LINUX_TARBALL_SHA256" "$LINUX_TARBALL_URL"
	say "  downloaded $(size_of "$tarball")"
	mkdir -p "$tmp"
	tar -xJf "$tarball" -C "$tmp" --strip-components=1 "${LINUX_TARBALL%.tar.xz}/$BINDINGS"
	rm -f "$tarball"
}

fetch_bindings() {
	local dir=$CACHE/linux-${LINUX_TAG#v} tmp got
	say "bindings: $BINDINGS of Linux $LINUX_TAG"
	if [ -d "$dir/$BINDINGS" ] && [ "$(tree_sha256 "$dir/$BINDINGS")" = "$BINDINGS_SHA256" ]; then
		say "  up to date"
		return
	fi
	tmp=$dir.tmp
	rm -rf "$tmp" "$dir"
	if ! bindings_from_git "$tmp"; then
		say "  git fetch failed; falling back to the release tarball"
		rm -rf "$tmp"
		bindings_from_tarball "$tmp"
	fi
	# Whichever way they came, the files must be exactly the pinned ones.
	got=$(tree_sha256 "$tmp/$BINDINGS")
	[ "$got" = "$BINDINGS_SHA256" ] || die "bindings: tree sha256 $got, expected $BINDINGS_SHA256"
	mv "$tmp" "$dir"
	say "  $dir/$BINDINGS ($(size_of "$dir"))"
}

# --- uboot ------------------------------------------------------------------

# fetch_uboot_tree VERSION FILE_LIST
fetch_uboot_tree() {
	local ver=$1 dir=$CACHE/u-boot-$1 sha file fetched=0
	local quiet=1	# 13 small files: one line for the tree, not one per file
	say "uboot: libfdt of U-Boot v$ver"
	while read -r sha file; do
		[ -n "$sha" ] || continue
		has_sha256 "$dir/$file" "$sha" && continue
		need curl
		[ $fetched -gt 0 ] || say "  GET $UBOOT_URL/v$ver/{Makefile,scripts/dtc/libfdt/*}"
		download "$dir/$file" "$sha" "$UBOOT_URL/v$ver/$file"
		fetched=$((fetched + 1))
	done <<<"$2"
	if [ $fetched = 0 ]; then say "  up to date"; else say "  $dir ($fetched files, $(size_of "$dir"))"; fi
}

fetch_uboot() {
	fetch_uboot_tree 2023.01 "$UBOOT_FILES_2023_01"
	fetch_uboot_tree 2025.04 "$UBOOT_FILES_2025_04"
}

# --- venv -------------------------------------------------------------------

fetch_venv() {
	local dir=$CACHE/venv req=$HERE/requirements-dtschema.txt stamp swig
	say "venv: dtschema from requirements-dtschema.txt"
	stamp=$(sha256_of "$req")
	if [ -x "$dir/bin/dt-validate" ] && [ "$(cat "$dir/.requirements.sha256" 2>/dev/null)" = "$stamp" ]; then
		say "  up to date"
		return
	fi
	need python3 gcc
	rm -rf "$dir"
	python3 -m venv "$dir" || die "python3 -m venv failed (Debian: python3-venv)"
	# pylibfdt has no wheel for every Python; its build runs swig, which
	# therefore has to be installed first and be on PATH.
	swig=$(grep '^swig==' "$req") || die "no swig pin in $req"
	"$dir/bin/pip" install --quiet --disable-pip-version-check "$swig"
	PATH=$dir/bin:$PATH "$dir/bin/pip" install --quiet --disable-pip-version-check -r "$req" ||
		die "pip install failed (pylibfdt needs gcc and the Python headers; Debian: python3-dev)"
	[ -x "$dir/bin/dt-validate" ] || die "dt-validate was not installed"
	echo "$stamp" >"$dir/.requirements.sha256"
	say "  $dir ($(size_of "$dir"))"
}

# --- main -------------------------------------------------------------------

need sha256sum
[ $# -gt 0 ] || set -- dtb bindings uboot venv
for what in "$@"; do
	case $what in
	dtb | bindings | uboot | venv) ;;
	-h | --help) sed -n '3,/^$/s/^# \{0,1\}//p' "$0"; exit 0 ;;
	*) die "unknown input '$what' (dtb, bindings, uboot, venv)" ;;
	esac
done
mkdir -p "$CACHE"
for what in "$@"; do "fetch_$what"; done
say "done: $CACHE ($(size_of "$CACHE"))"
