#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""modindex.py - index the modules and built-in drivers of a kernel package.

usage: modindex.py ROOT KVER OUTDIR

ROOT is an unpacked linux-image package (dpkg-deb -x), KVER its kernel
release. Writes small text files to OUTDIR, so that the 50-150 MB package can
be deleted afterwards:

  modules.tsv        name, path, depends, firmware, softdep  (one module per line)
  aliases.tsv        name, alias                             (of: and plain aliases)
  builtin.txt        built-in modules (modules.builtin)
  builtin-aliases.tsv name, alias of built-in modules (modules.builtin.modinfo;
                     empty for kernels that do not record them)
  image-ofids.txt    compatible strings of every of_device_id table found in
                     the decompressed kernel image (built-in drivers)
  image.txt          how the image was decompressed, for the record

Nothing is executed and nothing is loaded: .ko files are read as ELF data.
Python standard library only. Exit status: 0 done, 1 the package cannot be
indexed (message on stderr), 2 usage.
"""

from __future__ import annotations

import gzip
import lzma
import os
import re
import struct
import sys
import zlib
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

try:
    from compression import zstd as _zstd      # Python >= 3.14
except ImportError:                            # pragma: no cover
    _zstd = None

KO_SUFFIX = re.compile(r"\.ko(\.(xz|gz|zst))?$")


class PackageError(Exception):
    """The package cannot be indexed; the message says why."""


def read_ko(path: str) -> bytes:
    """The (decompressed) ELF data of one module file."""
    with open(path, "rb") as f:
        data = f.read()
    try:
        if path.endswith(".xz"):
            data = lzma.decompress(data)
        elif path.endswith(".gz"):
            data = gzip.decompress(data)
        elif path.endswith(".zst"):
            if _zstd is None:
                raise PackageError("%s: zstd-compressed modules need Python >= 3.14 "
                                  "(compression.zstd)" % path)
            data = _zstd.decompress(data)
    except (lzma.LZMAError, OSError, EOFError, zlib.error) as e:
        raise PackageError("%s: cannot decompress (%s)" % (path, e)) from e
    return data


def elf_section(data: bytes, wanted: str) -> bytes:
    """Contents of the ELF section named wanted, b"" if there is none."""
    if data[:4] != b"\x7fELF":
        raise ValueError("not ELF")
    is64 = data[4] == 2
    end = "<" if data[5] == 1 else ">"
    if is64:
        shoff, = struct.unpack_from(end + "Q", data, 0x28)
        shentsize, shnum, shstrndx = struct.unpack_from(end + "HHH", data, 0x3A)
        fmt = end + "IIQQQQIIQQ"
    else:
        shoff, = struct.unpack_from(end + "I", data, 0x20)
        shentsize, shnum, shstrndx = struct.unpack_from(end + "HHH", data, 0x2E)
        fmt = end + "IIIIIIIIII"
    off_i, size_i = 4, 5        # sh_offset, sh_size in both layouts
    hdrs = [struct.unpack_from(fmt, data, shoff + i * shentsize) for i in range(shnum)]
    strtab = hdrs[shstrndx]
    names = data[strtab[off_i]:strtab[off_i] + strtab[size_i]]
    for h in hdrs:
        n = names[h[0]:names.index(b"\0", h[0])].decode()
        if n == wanted:
            return data[h[off_i]:h[off_i] + h[size_i]]
    return b""


def modinfo(data: bytes) -> Dict[str, List[str]]:
    """The key=value items of a module's .modinfo section."""
    out: Dict[str, List[str]] = {}
    for item in elf_section(data, ".modinfo").split(b"\0"):
        if b"=" in item:
            k, v = item.split(b"=", 1)
            out.setdefault(k.decode(), []).append(v.decode(errors="replace"))
    return out


def modname(path: str) -> str:
    return KO_SUFFIX.sub("", os.path.basename(path)).replace("-", "_")


# --- kernel image -----------------------------------------------------------

def decompress_image(blob: bytes) -> Tuple[bytes, str]:
    """Return (Image, method) for an ARM zImage (or an uncompressed Image)."""
    tries = []
    for magic, method in ((b"\xfd7zXZ\x00", "xz"), (b"\x1f\x8b\x08", "gzip"),
                          (b"\x28\xb5\x2f\xfd", "zstd"),
                          (b"\x5d\x00\x00", "lzma")):
        start = 0
        while True:
            pos = blob.find(magic, start)
            if pos < 0:
                break
            start = pos + 1
            try:
                if method == "xz":
                    out = lzma.LZMADecompressor(lzma.FORMAT_XZ).decompress(blob[pos:])
                elif method == "lzma":
                    out = lzma.LZMADecompressor(lzma.FORMAT_ALONE).decompress(blob[pos:])
                elif method == "gzip":
                    out = zlib.decompressobj(31).decompress(blob[pos:])
                else:
                    if _zstd is None:
                        continue
                    out = _zstd.ZstdDecompressor().decompress(blob[pos:])
            except Exception:   # a magic number inside other data: try the next
                continue
            if len(out) > 1 << 20:
                tries.append((len(out), out, "%s at offset %#x" % (method, pos)))
                break
    if not tries:
        raise PackageError("no compressed kernel found in the image (supported: "
                          "xz, gzip, lzma%s)" % (", zstd" if _zstd else
                                                 "; zstd needs Python >= 3.14"))
    tries.sort(key=lambda t: -t[0])
    return tries[0][1], tries[0][2]


OFID = re.compile(rb"[A-Za-z0-9][\x21-\x7e]{0,126}\x00")


def of_ids(image: bytes) -> Set[str]:
    """Compatible fields of struct of_device_id: char compatible[128] at a
    4-byte aligned offset, the string NUL-padded to the full 128 bytes."""
    found = set()
    for m in OFID.finditer(image):
        p = m.start()
        if p % 4 or p == 0 or image[p - 1] != 0:
            continue
        tail = image[m.end():p + 128]
        if len(tail) != p + 128 - m.end() or tail.strip(b"\0"):
            continue
        s = m.group()[:-1].decode()
        if "," in s or "-" in s:
            found.add(s)
    return found


# --- the package ------------------------------------------------------------

def find_moddir(root: str, kver: str) -> str:
    for cand in ("lib/modules", "usr/lib/modules"):
        d = os.path.join(root, cand, kver)
        if os.path.isdir(os.path.join(d, "kernel")):
            return d
    raise PackageError("no modules for %s below %s (expected "
                      "[usr/]lib/modules/%s/kernel)" % (kver, root, kver))


def first_existing(paths: Iterable[str]) -> Optional[str]:
    for p in paths:
        if os.path.exists(p):
            return p
    return None


def index_modules(moddir: str) -> Tuple[List[Tuple[str, ...]], List[Tuple[str, str]]]:
    """(modules.tsv rows, aliases.tsv rows), both sorted."""
    mods: List[Tuple[str, ...]] = []
    aliases: List[Tuple[str, str]] = []
    for dirpath, _dirs, files in os.walk(moddir):
        for fn in files:
            if not KO_SUFFIX.search(fn):
                continue
            path = os.path.join(dirpath, fn)
            try:
                info = modinfo(read_ko(path))
            except (ValueError, struct.error, IndexError) as e:
                raise PackageError("%s: not a kernel module (%s)" % (path, e)) from e
            name = modname(path)
            depends = ",".join(info.get("depends", [])).split(",")
            mods.append((name, os.path.relpath(path, moddir),
                         ",".join(x.replace("-", "_") for x in depends if x),
                         ";".join(info.get("firmware", [])),
                         ";".join(info.get("softdep", []))))
            aliases.extend((name, a) for a in info.get("alias", []))
    mods.sort()
    aliases.sort()
    return mods, aliases


def read_builtin(path: Optional[str]) -> List[str]:
    """Module names of modules.builtin."""
    if path is None:
        return []
    with open(path) as f:
        return sorted(modname(line.strip()) for line in f if line.strip())


def read_builtin_aliases(path: Optional[str]) -> List[Tuple[str, str]]:
    """(module, alias) of modules.builtin.modinfo."""
    out = []
    if path is not None:
        with open(path, "rb") as f:
            for raw in f.read().split(b"\0"):
                m = re.match(r"([^.=]+)\.alias=(.*)", raw.decode(errors="replace"))
                if m:
                    out.append((m.group(1).replace("-", "_"), m.group(2)))
    return sorted(out)


def write_lines(path: str, lines: Iterable[str]) -> None:
    with open(path, "w") as f:
        f.write("".join(line + "\n" for line in lines))


def build_index(root: str, kver: str, out: str) -> str:
    """Write the index of the package unpacked at root; returns a summary."""
    moddir = find_moddir(root, kver)
    image_dir = os.path.join(root, "usr/lib/linux-image-" + kver)
    vmlinuz = first_existing([os.path.join(root, "boot/vmlinuz-" + kver),
                              os.path.join(image_dir, "vmlinuz")])
    if vmlinuz is None:
        raise PackageError("no vmlinuz-%s in %s" % (kver, root))
    os.makedirs(out, exist_ok=True)

    mods, aliases = index_modules(moddir)
    write_lines(os.path.join(out, "modules.tsv"), ("\t".join(m) for m in mods))
    write_lines(os.path.join(out, "aliases.tsv"), ("\t".join(a) for a in aliases))

    builtin = read_builtin(first_existing(
        os.path.join(d, "modules.builtin") for d in (moddir, image_dir)))
    write_lines(os.path.join(out, "builtin.txt"), builtin)
    balias = read_builtin_aliases(first_existing(
        os.path.join(d, "modules.builtin.modinfo") for d in (moddir, image_dir)))
    write_lines(os.path.join(out, "builtin-aliases.tsv"), ("\t".join(a) for a in balias))

    with open(vmlinuz, "rb") as f:
        image, how = decompress_image(f.read())
    ids = of_ids(image)
    write_lines(os.path.join(out, "image-ofids.txt"), sorted(ids))
    write_lines(os.path.join(out, "image.txt"), [
        "vmlinuz-%s: %s, %d bytes decompressed, %d of_device_id compatibles"
        % (kver, how, len(image), len(ids))])
    return ("%s: %d modules, %d aliases, %d built-in, %d image compatibles (%s)"
            % (kver, len(mods), len(aliases), len(builtin), len(ids), how))


def main(argv: Sequence[str]) -> int:
    if len(argv) == 2 and argv[1] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    if len(argv) != 4:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        print("modindex: " + build_index(*argv[1:]))
    except (PackageError, OSError) as e:
        print("modindex.py: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
