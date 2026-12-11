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
Python standard library only.
"""

import gzip
import lzma
import os
import re
import struct
import sys
import zlib

try:
    from compression import zstd as _zstd      # Python >= 3.14
except ImportError:                            # pragma: no cover
    _zstd = None


def read_ko(path):
    with open(path, "rb") as f:
        data = f.read()
    if path.endswith(".xz"):
        data = lzma.decompress(data)
    elif path.endswith(".gz"):
        data = gzip.decompress(data)
    elif path.endswith(".zst"):
        if _zstd is None:
            raise SystemExit("modindex.py: %s: zstd needs Python >= 3.14" % path)
        data = _zstd.decompress(data)
    return data


def elf_section(data, wanted):
    if data[:4] != b"\x7fELF":
        raise ValueError("not ELF")
    is64 = data[4] == 2
    end = "<" if data[5] == 1 else ">"
    if is64:
        shoff, = struct.unpack_from(end + "Q", data, 0x28)
        shentsize, shnum, shstrndx = struct.unpack_from(end + "HHH", data, 0x3A)
        fmt, off_i, size_i = end + "IIQQQQIIQQ", 4, 5
    else:
        shoff, = struct.unpack_from(end + "I", data, 0x20)
        shentsize, shnum, shstrndx = struct.unpack_from(end + "HHH", data, 0x2E)
        fmt, off_i, size_i = end + "IIIIIIIIII", 4, 5
    hdrs = [struct.unpack_from(fmt, data, shoff + i * shentsize) for i in range(shnum)]
    strtab = hdrs[shstrndx]
    names = data[strtab[off_i]:strtab[off_i] + strtab[size_i]]
    for h in hdrs:
        n = names[h[0]:names.index(b"\0", h[0])].decode()
        if n == wanted:
            return data[h[off_i]:h[off_i] + h[size_i]]
    return b""


def modinfo(data):
    out = {}
    for item in elf_section(data, ".modinfo").split(b"\0"):
        if b"=" in item:
            k, v = item.split(b"=", 1)
            out.setdefault(k.decode(), []).append(v.decode(errors="replace"))
    return out


def modname(path):
    base = os.path.basename(path)
    base = re.sub(r"\.ko(\.(xz|gz|zst))?$", "", base)
    return base.replace("-", "_")


# --- kernel image -----------------------------------------------------------

def decompress_image(blob):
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
            except Exception:
                continue
            if len(out) > 1 << 20:
                tries.append((len(out), out, "%s at offset %#x" % (method, pos)))
                break
    if not tries:
        raise SystemExit("modindex.py: no compressed kernel found in the image "
                         "(supported: xz, gzip, zstd, lzma)")
    tries.sort(key=lambda t: -t[0])
    return tries[0][1], tries[0][2]


OFID = re.compile(rb"[A-Za-z0-9][\x21-\x7e]{0,126}\x00")


def of_ids(image):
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


def main():
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    root, kver, out = sys.argv[1:]
    moddir = None
    for cand in ("lib/modules", "usr/lib/modules"):
        d = os.path.join(root, cand, kver)
        if os.path.isdir(os.path.join(d, "kernel")):
            moddir = d
            break
    if moddir is None:
        raise SystemExit("modindex.py: no modules for %s below %s" % (kver, root))
    os.makedirs(out, exist_ok=True)

    mods, aliases = [], []
    for dirpath, _dirs, files in os.walk(moddir):
        for fn in files:
            if not re.search(r"\.ko(\.(xz|gz|zst))?$", fn):
                continue
            path = os.path.join(dirpath, fn)
            info = modinfo(read_ko(path))
            name = modname(path)
            rel = os.path.relpath(path, moddir)
            mods.append((name, rel, ",".join(x.replace("-", "_") for x in ",".join(info.get("depends", [])).split(",") if x),
                         ";".join(info.get("firmware", [])),
                         ";".join(info.get("softdep", []))))
            for a in info.get("alias", []):
                aliases.append((name, a))
    mods.sort()
    aliases.sort()
    with open(os.path.join(out, "modules.tsv"), "w") as f:
        for m in mods:
            f.write("\t".join(m) + "\n")
    with open(os.path.join(out, "aliases.tsv"), "w") as f:
        for a in aliases:
            f.write("\t".join(a) + "\n")

    def first(*names):
        for n in names:
            for base in (moddir, os.path.join(root, "usr/lib/linux-image-" + kver)):
                p = os.path.join(base, n)
                if os.path.exists(p):
                    return p
        return None

    builtin = []
    p = first("modules.builtin")
    if p:
        with open(p) as f:
            builtin = sorted(modname(l.strip()) for l in f if l.strip())
    with open(os.path.join(out, "builtin.txt"), "w") as f:
        f.write("".join(b + "\n" for b in builtin))

    balias = []
    p = first("modules.builtin.modinfo")
    if p:
        with open(p, "rb") as f:
            for item in f.read().split(b"\0"):
                item = item.decode(errors="replace")
                m = re.match(r"([^.=]+)\.alias=(.*)", item)
                if m:
                    balias.append((m.group(1).replace("-", "_"), m.group(2)))
    with open(os.path.join(out, "builtin-aliases.tsv"), "w") as f:
        for a in sorted(balias):
            f.write("\t".join(a) + "\n")

    vmlinuz = None
    for cand in ("boot/vmlinuz-" + kver, "usr/lib/linux-image-%s/vmlinuz" % kver):
        if os.path.exists(os.path.join(root, cand)):
            vmlinuz = os.path.join(root, cand)
            break
    if vmlinuz is None:
        raise SystemExit("modindex.py: no vmlinuz-%s in %s" % (kver, root))
    with open(vmlinuz, "rb") as f:
        image, how = decompress_image(f.read())
    ids = of_ids(image)
    with open(os.path.join(out, "image-ofids.txt"), "w") as f:
        f.write("".join(s + "\n" for s in sorted(ids)))
    with open(os.path.join(out, "image.txt"), "w") as f:
        f.write("vmlinuz-%s: %s, %d bytes decompressed, %d of_device_id compatibles\n"
                % (kver, how, len(image), len(ids)))
    print("modindex: %s: %d modules, %d aliases, %d built-in, %d image compatibles (%s)"
          % (kver, len(mods), len(aliases), len(builtin), len(ids), how))


if __name__ == "__main__":
    main()
