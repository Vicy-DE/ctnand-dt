#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Validate layout.json and generate the files derived from it.

Outputs, written to generated/ next to this script:

  ctnand-partitions.dtsi  the "partitions" node; ctnand.dtso /include/s it
  uboot-mtdparts.config   U-Boot defconfig fragment (mtdids, mtdparts)
  ctnand-layout.sh        shell constants for the installer and tools
  LAYOUT.md               the layout as a markdown table

Usage:
  gen-layout.py              validate, then (re)write generated/
  gen-layout.py --check      validate, then fail if generated/ is stale

Exit status: 0 ok, 1 generated/ is stale (--check), 2 layout.json rejected.

Python standard library only.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
GENERATOR = "gen-layout.py"
SPDX = "GPL-2.0-or-later"

# The values below are properties of the kernel driver, not choices of this
# layout. layout.json states them anyway so that a reader sees the whole
# on-flash format in one place; the generator only confirms them.
#
# Linux 6.12 drivers/mtd/nand/raw/sunxi_nand.c: strengths the BCH engine supports.
SUNXI_ECC_STRENGTHS = (16, 24, 28, 32, 40, 48, 56, 60, 64)
# sunxi_nand.c: the engine works on 1024-byte steps and stores 4 user bytes per step.
SUNXI_ECC_STEP_SIZE = 1024
SUNXI_USER_BYTES_PER_STEP = 4
# include/linux/mtd/bbm.h: NAND_BBT_SCAN_MAXBLOCKS
BBT_MAX_BLOCKS = 4

# Labels end up in DT node properties, shell variable names, U-Boot's mtdparts
# syntax ("size@offset(name)") and markdown; this alphabet is safe in all four.
NAME_RE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
# Identifiers that are only quoted, never turned into variable names.
TOKEN_RE = re.compile(r"[A-Za-z0-9._-]+")


class LayoutError(Exception):
    """layout.json is unreadable, malformed or inconsistent."""


# --------------------------------------------------------------------------
# data model


@dataclass(frozen=True)
class Region:
    """An inclusive range of erase blocks."""
    name: str
    first: int
    last: int
    block_size: int
    read_only: bool = False   # Linux only (DT "read-only"); U-Boot is always read-only
    content: str = ""

    @property
    def blocks(self) -> int:
        return self.last - self.first + 1

    @property
    def offset(self) -> int:
        return self.first * self.block_size

    @property
    def size(self) -> int:
        return self.blocks * self.block_size

    @property
    def span(self) -> str:
        return f"{self.first}-{self.last}"


@dataclass(frozen=True)
class Chip:
    model: str
    id_bytes: str
    cell: str
    page_size: int
    oob_size: int
    pages_per_block: int
    block_size: int
    blocks: int
    size: int


@dataclass(frozen=True)
class Ecc:
    strength: int
    step_size: int
    user_bytes_per_step: int
    ecc_bytes_per_step: int


@dataclass(frozen=True)
class Layout:
    id: str
    chip: Chip
    ecc: Ecc
    partitions: tuple[Region, ...]   # Linux MTD partitions, in flash order
    lower: Region                    # the partition mlcguard binds to
    pool: Region                     # mlcguard backup pool; a partition only in U-Boot
    ubi: Region                      # UBI region: mlcguard's MTD in Linux, a partition in U-Boot
    bbt: Region
    pool_blocks: int
    unit_pages: int                  # flash pages per mlcguard write unit = UBI's min. I/O unit
    ubi_volume: str
    mtdids_dev: str
    mtd_id: str

    @property
    def block_size(self) -> int:
        return self.chip.block_size

    @property
    def ecc_steps(self) -> int:
        return self.chip.page_size // self.ecc.step_size


# --------------------------------------------------------------------------
# reading JSON with useful error messages


def _kind(value: object) -> str:
    return {dict: "an object", list: "a list", str: "a string", bool: "a boolean",
            int: "a number", float: "a number", type(None): "null"}[type(value)]


class Obj:
    """A JSON object with type-checked field access.

    Every error names the full path of the field ("partitions[2].size").
    Keys starting with "_" are comments. unknown_keys() reports every other
    key that nothing asked for, so a misspelt or invented key ("writable")
    is an error instead of being silently ignored.
    """

    def __init__(self, value: object, path: str) -> None:
        if not isinstance(value, dict):
            raise LayoutError(f"{path or 'top level'}: expected an object, got {_kind(value)}")
        self._d: dict[str, Any] = value
        self._path = path
        self._seen: set[str] = set()

    def path(self, key: str) -> str:
        return f"{self._path}.{key}" if self._path else key

    def has(self, key: str) -> bool:
        return key in self._d

    def _get(self, key: str) -> Any:
        self._seen.add(key)
        if key not in self._d:
            raise LayoutError(f"{self.path(key)}: missing key")
        return self._d[key]

    def integer(self, key: str) -> int:
        """An int, or a "0x..." string (JSON has no hex literals)."""
        value = self._get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, str) and re.fullmatch(r"0[xX][0-9a-fA-F]+", value):
            return int(value, 16)
        raise LayoutError(f"{self.path(key)}: expected an integer or a \"0x...\" string, "
                          f"got {value!r}")

    def boolean(self, key: str) -> bool:
        value = self._get(key)
        if not isinstance(value, bool):
            raise LayoutError(f"{self.path(key)}: expected true or false, got {value!r}")
        return value

    def string(self, key: str, default: str | None = None) -> str:
        if default is not None and key not in self._d:
            self._seen.add(key)
            return default
        value = self._get(key)
        if not isinstance(value, str):
            raise LayoutError(f"{self.path(key)}: expected a string, got {value!r}")
        return value

    def obj(self, key: str) -> Obj:
        return Obj(self._get(key), self.path(key))

    def array(self, key: str) -> list[Any]:
        value = self._get(key)
        if not isinstance(value, list):
            raise LayoutError(f"{self.path(key)}: expected a list, got {_kind(value)}")
        return value

    def unknown_keys(self, errors: list[str]) -> None:
        for key in self._d:
            if key not in self._seen and not key.startswith("_"):
                errors.append(f"{self.path(key)}: unknown key")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """json.loads() keeps the last of two equal keys; here that is an error."""
    d: dict[str, Any] = {}
    for key, value in pairs:
        if key in d:
            raise LayoutError(f"duplicate key {key!r}")
        d[key] = value
    return d


# --------------------------------------------------------------------------
# validation
#
# Structural problems (missing key, wrong type) raise at once: nothing after
# them can be checked. Consistency problems are collected in `errors` so that
# one run reports all of them.


def _check_name(what: str, name: str, errors: list[str]) -> None:
    if not NAME_RE.fullmatch(name):
        errors.append(f"{what}: name {name!r}: use only a-z, 0-9 and single '-' between them")


def _check_token(what: str, value: str, errors: list[str]) -> None:
    if not TOKEN_RE.fullmatch(value):
        errors.append(f"{what}: {value!r}: use only letters, digits, '.', '_' and '-'")


def _check_text(what: str, text: str, errors: list[str]) -> None:
    """Free text is copied into a C comment and a markdown table cell."""
    if not text.isprintable() or "*/" in text or "|" in text:
        errors.append(f"{what}: must be one printable line without '*/' or '|'")


def _region(name: str, o: Obj, chip: Chip, errors: list[str],
            read_only: bool = False, content: str = "") -> Region:
    """Build a Region from first_block/last_block and check the stated bytes.

    The block numbers are authoritative. "offset" and "size" repeat them in
    bytes because that is what the device tree and U-Boot show; a mismatch
    means one of the two was edited without the other.
    """
    bs = chip.block_size
    r = Region(name, o.integer("first_block"), o.integer("last_block"), bs, read_only, content)
    if not 0 <= r.first <= r.last < chip.blocks:
        errors.append(f"{name}: block range {r.span} not inside 0-{chip.blocks - 1}")
    for key, want in (("offset", r.offset), ("size", r.size)):
        if not o.has(key):
            continue
        stated = o.integer(key)
        if stated % bs:
            errors.append(f"{name}: {key} {stated:#x} is not a multiple of the "
                          f"{bs:#x}-byte erase block")
        elif stated != want:
            errors.append(f"{name}: {key} {stated:#x} does not match blocks "
                          f"{r.span} (expected {want:#x})")
    return r


def _parse_chip(o: Obj, errors: list[str]) -> Chip:
    chip = Chip(
        model=o.string("model"), id_bytes=o.string("id_bytes"), cell=o.string("cell"),
        page_size=o.integer("page_size"), oob_size=o.integer("oob_size"),
        pages_per_block=o.integer("pages_per_block"), block_size=o.integer("block_size"),
        blocks=o.integer("blocks"), size=o.integer("size"))
    for key in ("model", "id_bytes", "cell"):
        _check_text(o.path(key), getattr(chip, key), errors)
    for key in ("page_size", "oob_size", "pages_per_block", "block_size", "blocks", "size"):
        if getattr(chip, key) <= 0:
            # everything below divides by or multiplies with these
            raise LayoutError(f"{o.path(key)}: must be greater than 0")
    if chip.block_size != chip.page_size * chip.pages_per_block:
        errors.append(f"chip: block_size {chip.block_size:#x} != page_size * pages_per_block")
    if chip.size != chip.block_size * chip.blocks:
        errors.append(f"chip: size {chip.size:#x} != block_size * blocks")
    o.unknown_keys(errors)
    return chip


def _parse_ecc(o: Obj, chip: Chip, errors: list[str]) -> Ecc:
    """Check the ECC geometry the way sunxi_nand_hw_ecc_ctrl_init() computes it."""
    ecc = Ecc(strength=o.integer("strength"), step_size=o.integer("step_size"),
              user_bytes_per_step=o.integer("user_bytes_per_step"),
              ecc_bytes_per_step=o.integer("ecc_bytes_per_step"))
    if o.string("engine") != "on-host" or o.string("algo") != "bch":
        errors.append("ecc: only the on-host BCH engine of the sunxi NFC is supported")
    if o.boolean("maximize"):
        # nand-ecc-maximize lets Linux pick the strength; U-Boot would not follow
        errors.append("ecc: maximize must be false (strength is pinned for U-Boot)")
    if not o.boolean("scrambling"):
        errors.append("ecc: scrambling must be true (the driver enables it for this chip; "
                      "it is not configurable)")
    if not o.boolean("on_flash_bbt"):
        errors.append("ecc: on_flash_bbt must be true (ctnand.dtso sets nand-on-flash-bbt "
                      "and the layout reserves the blocks)")
    if ecc.strength not in SUNXI_ECC_STRENGTHS:
        errors.append(f"ecc: strength {ecc.strength} not one of {SUNXI_ECC_STRENGTHS}")
    if ecc.user_bytes_per_step != SUNXI_USER_BYTES_PER_STEP:
        errors.append(f"ecc: user_bytes_per_step must be {SUNXI_USER_BYTES_PER_STEP}")
    if ecc.step_size != SUNXI_ECC_STEP_SIZE or chip.page_size % ecc.step_size:
        errors.append(f"ecc: step_size must be {SUNXI_ECC_STEP_SIZE} and divide the page size")
    else:
        bits_per_error = (8 * ecc.step_size).bit_length()      # fls(8 * 1024) = 14
        ecc_bytes = (ecc.strength * bits_per_error + 7) // 8   # DIV_ROUND_UP(, 8)
        ecc_bytes += ecc_bytes % 2                             # ALIGN(, 2)
        if ecc.ecc_bytes_per_step != ecc_bytes:
            errors.append(f"ecc: ecc_bytes_per_step should be {ecc_bytes}")
        steps = chip.page_size // ecc.step_size
        used = steps * (ecc.ecc_bytes_per_step + ecc.user_bytes_per_step)
        if used > chip.oob_size:
            errors.append(f"ecc: needs {used} OOB bytes, chip has {chip.oob_size}")
    o.unknown_keys(errors)
    return ecc


def _parse_linux(o: Obj, errors: list[str]) -> tuple[list[str], bool]:
    """Linux-side write protection of the boot chain: (partition names, read_only).

    One switch for all boot-chain partitions, because they are written by the
    same tool and a half-writable boot chain helps nobody. It governs only the
    Linux overlay; see uboot_mtdparts() for the U-Boot side.
    """
    boot_chain = o.array("boot_chain")
    if not boot_chain or not all(isinstance(n, str) for n in boot_chain):
        raise LayoutError(f"{o.path('boot_chain')}: expected a non-empty list of partition names")
    if len(set(boot_chain)) != len(boot_chain):
        errors.append(f"{o.path('boot_chain')}: names not unique: {boot_chain}")
    read_only = o.boolean("boot_chain_read_only")
    o.unknown_keys(errors)
    return boot_chain, read_only


def _parse_partitions(items: list[Any], chip: Chip, boot_chain: Sequence[str],
                      boot_chain_read_only: bool, errors: list[str]) -> tuple[Region, ...]:
    """Partitions must be listed in flash order and tile the chip from block 0."""
    parts: list[Region] = []
    for i, item in enumerate(items):
        o = Obj(item, f"partitions[{i}]")
        name = o.string("name")
        _check_name(o.path("name"), name, errors)
        content = o.string("content", "")
        _check_text(f"{name}: content", content, errors)
        if name in boot_chain:
            read_only = boot_chain_read_only
            if o.has("read_only"):
                # two places for one fact would sooner or later disagree
                errors.append(f"{o.path('read_only')}: {name} is a boot-chain partition; "
                              "its flag is linux.boot_chain_read_only")
                o.boolean("read_only")
        else:
            read_only = o.boolean("read_only")
        parts.append(_region(name, o, chip, errors, read_only=read_only, content=content))
        o.unknown_keys(errors)
    if not parts:
        raise LayoutError("partitions: the list is empty")
    names = [p.name for p in parts]
    for name in boot_chain:
        if name not in names:
            errors.append(f"linux.boot_chain: {name!r} is not a partition")
    if len(set(names)) != len(names):
        errors.append(f"partition names not unique: {names}")
    if parts[0].first != 0:
        errors.append(f"{parts[0].name}: first partition must start at block 0")
    for prev, cur in zip(parts, parts[1:]):
        if cur.first <= prev.last:
            errors.append(f"{cur.name} (blocks {cur.span}) overlaps "
                          f"{prev.name} (blocks {prev.span})")
        elif cur.first != prev.last + 1:
            errors.append(f"gap between {prev.name} and {cur.name}: blocks "
                          f"{prev.last + 1}-{cur.first - 1} belong to nothing")
    return tuple(parts)


def _parse_bbt(o: Obj, chip: Chip, parts: Sequence[Region], errors: list[str]) -> Region:
    """The on-flash bad-block table: the last blocks, outside every partition.

    The NAND core searches the table in the last NAND_BBT_SCAN_MAXBLOCKS
    blocks whatever the partitions say, so a partition reaching into them
    would hand the table to UBI or to nandwrite.
    """
    bbt = _region("bbt", o, chip, errors, content="on-flash bad-block table")
    if bbt.last != chip.blocks - 1 or bbt.blocks != BBT_MAX_BLOCKS:
        errors.append(f"bbt: must be the last {BBT_MAX_BLOCKS} blocks "
                      f"({chip.blocks - BBT_MAX_BLOCKS}-{chip.blocks - 1})")
    for p in parts:
        if p.first <= bbt.last and bbt.first <= p.last:
            errors.append(f"{p.name}: covers bad-block-table blocks {bbt.span}")
    if parts[-1].last + 1 != bbt.first:
        errors.append(f"{parts[-1].name}: last partition must end at block {bbt.first - 1}")
    total = sum(p.size for p in parts) + bbt.size
    if total != chip.size:
        errors.append(f"partitions + bbt = {total:#x} bytes, chip has {chip.size:#x}")
    o.unknown_keys(errors)
    return bbt


def _parse_mlcguard(o: Obj, chip: Chip, parts: Sequence[Region],
                    errors: list[str]) -> tuple[Region, Region, Region, int, int, str]:
    """mlcguard: the pool is the start of <lower>, the UBI region is the rest.

    Returns (lower, pool, ubi, pool_blocks, unit_pages, ubi_volume). The pool region is
    returned without a name; U-Boot's name for it comes from the "uboot" object.
    """
    bs = chip.block_size
    lower_name = o.string("lower")
    lower = next((p for p in parts if p.name == lower_name), None)
    if lower is None:
        raise LayoutError(f"mlcguard.lower: {lower_name!r} is not a partition")
    if lower.read_only:
        errors.append(f"{lower.name}: mlcguard and UBI write to it; read_only must be false")

    pool_blocks = o.integer("pool_blocks")
    if not 0 < pool_blocks < lower.blocks:
        errors.append(f"mlcguard: pool_blocks {pool_blocks} must be 1..{lower.blocks - 1} "
                      f"({lower.name} has {lower.blocks} blocks and UBI needs the rest)")

    # mlcguard's write unit: the chip's pages come in couples (the two halves
    # of a word line) that must be programmed together; mlcguard needs an
    # even number >= 8 of units per block.
    unit_pages = o.integer("unit_pages")
    units = chip.pages_per_block // unit_pages if unit_pages > 0 else 0
    if not 1 <= unit_pages <= 8 or chip.pages_per_block % unit_pages or units < 8 or units % 2:
        errors.append(f"mlcguard: unit_pages {unit_pages} must be 1..8 and divide "
                      f"{chip.pages_per_block} pages per block into an even number >= 8 of units")

    name = o.string("name")
    _check_name("mlcguard.name", name, errors)
    if name in [p.name for p in parts]:
        errors.append(f"mlcguard.name {name!r} clashes with a partition label")

    pool_obj, ubi_obj = o.obj("pool"), o.obj("ubi")
    volume = ubi_obj.string("volume")
    _check_token("mlcguard.ubi.volume", volume, errors)
    pool = _region("mlcguard.pool", pool_obj, chip, errors, content="mlcguard backup pool")
    ubi = _region("mlcguard.ubi", ubi_obj, chip, errors, content=f'UBI, volume "{volume}"')
    ubi = Region(name, ubi.first, ubi.last, bs, content=ubi.content)

    pool_last = lower.first + pool_blocks - 1
    if (pool.first, pool.last) != (lower.first, pool_last):
        errors.append(f"mlcguard.pool: must be blocks {lower.first}-{pool_last} "
                      f"(first pool_blocks of {lower.name})")
    if (ubi.first, ubi.last) != (pool_last + 1, lower.last):
        errors.append(f"mlcguard.ubi: must be blocks {pool_last + 1}-{lower.last} "
                      f"(rest of {lower.name})")
    in_lower = ubi_obj.integer("offset_in_lower")
    if in_lower != pool_blocks * bs or ubi.offset - lower.offset != in_lower:
        errors.append(f"mlcguard.ubi: offset_in_lower must be {pool_blocks * bs:#x}")
    if pool.size + ubi.size != lower.size:
        errors.append(f"mlcguard: pool + ubi != {lower.name}")

    for obj in (pool_obj, ubi_obj, o):
        obj.unknown_keys(errors)
    return lower, pool, ubi, pool_blocks, unit_pages, volume


def parse_layout(raw: object) -> Layout:
    """Turn the parsed JSON into a Layout, or raise LayoutError."""
    errors: list[str] = []
    top = Obj(raw, "")

    layout_id = top.string("id")
    _check_name("id", layout_id, errors)
    chip = _parse_chip(top.obj("chip"), errors)
    ecc = _parse_ecc(top.obj("ecc"), chip, errors)
    boot_chain, boot_chain_read_only = _parse_linux(top.obj("linux"), errors)
    parts = _parse_partitions(top.array("partitions"), chip, boot_chain,
                              boot_chain_read_only, errors)
    bbt = _parse_bbt(top.obj("bbt"), chip, parts, errors)
    try:
        lower, pool, ubi, pool_blocks, unit_pages, volume = _parse_mlcguard(
            top.obj("mlcguard"), chip, parts, errors)
    except LayoutError as e:
        # keep what was found so far: it usually explains the fatal error
        raise LayoutError("\n  ".join([str(e)] + errors)) from e

    # U-Boot cannot stack mlcguard: it gets the pool and the UBI region as
    # two partitions of its own and needs a name for the pool.
    uboot = top.obj("uboot")
    pool_name = uboot.string("pool_partition")
    _check_name("uboot.pool_partition", pool_name, errors)
    if pool_name in [p.name for p in parts] + [ubi.name]:
        errors.append(f"uboot.pool_partition {pool_name!r} clashes with another name")
    mtdids_dev, mtd_id = uboot.string("mtdids_dev"), uboot.string("mtd_id")
    _check_token("uboot.mtdids_dev", mtdids_dev, errors)
    _check_token("uboot.mtd_id", mtd_id, errors)
    if not uboot.boolean("all_read_only"):
        # Not a switch: the key exists so that layout.json states the U-Boot
        # side next to the Linux side. See uboot_mtdparts().
        errors.append("uboot.all_read_only must be true: U-Boot never writes NAND; "
                      "Linux write access is linux.boot_chain_read_only and the "
                      "partitions' read_only")
    uboot.unknown_keys(errors)
    top.unknown_keys(errors)

    if errors:
        raise LayoutError("\n  ".join(["the layout is inconsistent:"] + errors))

    return Layout(
        id=layout_id, chip=chip, ecc=ecc, partitions=parts, lower=lower,
        pool=Region(pool_name, pool.first, pool.last, chip.block_size, content=pool.content),
        ubi=ubi, bbt=bbt, pool_blocks=pool_blocks, unit_pages=unit_pages, ubi_volume=volume,
        mtdids_dev=mtdids_dev, mtd_id=mtd_id)


def load_layout(path: Path) -> Layout:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"),
                         object_pairs_hook=_no_duplicate_keys)
    except (OSError, ValueError, LayoutError) as e:
        raise LayoutError(f"{path}: {e}") from e
    try:
        return parse_layout(raw)
    except LayoutError as e:
        raise LayoutError(f"{path}: {e}") from e


# --------------------------------------------------------------------------
# renderers


def _banner(lay: Layout, comment: str) -> str:
    return f"{comment} Generated by {GENERATOR} from layout.json (layout \"{lay.id}\"). Do not edit."


def _human(size: int) -> str:
    for unit, div in (("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if size % div == 0:
            return f"{size // div} {unit}"
    return f"{size} B"


def render_dtsi(lay: Layout) -> str:
    def cells(v: int) -> str:
        return f"0x{v >> 32:x} 0x{v & 0xffffffff:08x}"

    out = [
        f"/* SPDX-License-Identifier: {SPDX} */",
        _banner(lay, "/*"),
        " *",
        " * Partitions of the Cubietruck raw NAND; /include/d into nand@0 by ctnand.dtso.",
        f" * Blocks {lay.bbt.span} (on-flash bad-block table) are not covered by any",
        " * partition.",
        " *",
        " * Listed in REVERSE flash order on purpose: libfdt's overlay merge (fdtoverlay",
        " * and U-Boot alike) inserts every new node in front of the siblings added",
        " * before it. The merged DTB, and so Linux's MTD numbering, then follows flash",
        " * order (mtd0 = spl). check-overlay.sh verifies the merged order.",
        " */",
        "partitions {",
        '\tcompatible = "fixed-partitions";',
        "\t#address-cells = <2>;",
        "\t#size-cells = <2>;",
    ]
    for p in reversed(lay.partitions):
        note = p.content
        if p is lay.lower:
            note = (f"blocks {lay.pool.span} mlcguard pool, "
                    f"{lay.ubi.span} UBI via MTD \"{lay.ubi.name}\"")
        out += [
            "",
            f"\t/* blocks {p.span}, {_human(p.size)}: {note} */",
            f"\tpartition@{p.offset:x} {{",
            f'\t\tlabel = "{p.name}";',
            f"\t\treg = <{cells(p.offset)} {cells(p.size)}>;",
        ]
        if p.read_only:
            out.append("\t\tread-only;")
        out.append("\t};")
    out.append("};")
    return "\n".join(out) + "\n"


def uboot_mtdparts(lay: Layout) -> tuple[str, str]:
    """(full mtdparts string, the UBI partition's entry alone).

    Explicit offsets, with the lower partition split at the UBI region.

    Every entry is "ro", and Region.read_only is deliberately not consulted:
    that flag is Linux's. U-Boot never writes NAND in this design (it has no
    paired-page protection, and its write path is untested on this chip), and
    a read-only UBI partition is what makes 'ubi part' attach read-only.
    parse_layout() insists on uboot.all_read_only = true for the same reason.
    """
    regions = [p for p in lay.partitions if p is not lay.lower] + [lay.pool, lay.ubi]
    regions.sort(key=lambda r: r.first)

    def entry(r: Region) -> str:
        size = f"{r.size >> 20}m" if r.size % (1 << 20) == 0 else f"{r.size:#x}"
        return f"{size}@{r.offset:#x}({r.name})ro"

    defs = ",".join(entry(r) for r in regions)
    return f"mtdparts={lay.mtd_id}:{defs}", entry(lay.ubi)


def uboot_mtdids(lay: Layout) -> str:
    return f"{lay.mtdids_dev}={lay.mtd_id}"


def render_uboot(lay: Layout) -> str:
    mtdparts, ubi_part = uboot_mtdparts(lay)
    return "\n".join([
        _banner(lay, "#"),
        "#",
        "# U-Boot defconfig fragment for the Cubietruck raw NAND. Every partition is",
        "# read-only in U-Boot; for the UBI region that makes 'ubi part "
        f"{lay.ubi.name}' attach read-only.",
        f"# Linux's \"{lay.lower.name}\" (blocks {lay.lower.span}) is split here into "
        f"\"{lay.pool.name}\"",
        f"# (mlcguard backup pool, blocks {lay.pool.span}) and \"{lay.ubi.name}\" "
        f"(UBI, blocks {lay.ubi.span}):",
        "# U-Boot has no mlcguard and must attach UBI at the start of the UBI region.",
        f"# Blocks {lay.bbt.span} (on-flash bad-block table) are not covered.",
        "#",
        f"# UBI region alone: {ubi_part}",
        f'CONFIG_MTDIDS_DEFAULT="{uboot_mtdids(lay)}"',
        f'CONFIG_MTDPARTS_DEFAULT="{mtdparts}"',
    ]) + "\n"


def render_shell(lay: Layout) -> str:
    def var(name: str) -> str:
        return "CTNAND_" + name.upper().replace("-", "_")

    def region(prefix: str, r: Region, extra: Sequence[str] = ()) -> list[str]:
        lines = [f"{prefix}_FIRST_BLOCK={r.first}", f"{prefix}_LAST_BLOCK={r.last}",
                 f"{prefix}_BLOCKS={r.blocks}", f"{prefix}_OFFSET={r.offset:#x}",
                 f"{prefix}_SIZE={r.size:#x}"]
        return lines + list(extra)

    c, e = lay.chip, lay.ecc
    mtdparts, ubi_part = uboot_mtdparts(lay)
    out = [
        f"# SPDX-License-Identifier: {SPDX}",
        "# shellcheck shell=sh",
        _banner(lay, "#"),
        "#",
        "# Cubietruck raw-NAND layout constants for the installer and tools.",
        "# Blocks are 2 MiB erase blocks, ranges inclusive; offsets and sizes in bytes.",
        "",
        f'CTNAND_LAYOUT_ID="{lay.id}"',
        "",
        "# chip",
        f"CTNAND_PAGE_SIZE={c.page_size}",
        f"CTNAND_OOB_SIZE={c.oob_size}",
        f"CTNAND_PAGES_PER_BLOCK={c.pages_per_block}",
        f"CTNAND_BLOCK_SIZE={c.block_size:#x}",
        f"CTNAND_BLOCKS={c.blocks}",
        f"CTNAND_CHIP_SIZE={c.size:#x}",
        "",
        "# ECC (sunxi NFC, on-host BCH)",
        f"CTNAND_ECC_STRENGTH={e.strength}",
        f"CTNAND_ECC_STEP_SIZE={e.step_size}",
        "",
        "# Linux MTD partitions (DT labels) in flash order;",
        "# per partition: CTNAND_PART_<LABEL>_{NAME,FIRST_BLOCK,LAST_BLOCK,BLOCKS,OFFSET,SIZE,READ_ONLY}",
        f'CTNAND_PARTITIONS="{" ".join(p.name for p in lay.partitions)}"',
    ]
    for p in lay.partitions:
        pre = var("part_" + p.name)
        out += ["", f'{pre}_NAME="{p.name}"']
        out += region(pre, p, [f"{pre}_READ_ONLY={int(p.read_only)}"])
    out += [
        "",
        "# mlcguard module parameters (lower=, name=, pool_blocks=, unit_pages=)",
        f'CTNAND_MLCGUARD_LOWER="{lay.lower.name}"',
        f'CTNAND_MLCGUARD_NAME="{lay.ubi.name}"',
        f"CTNAND_MLCGUARD_POOL_BLOCKS={lay.pool_blocks}",
        f"CTNAND_MLCGUARD_UNIT_PAGES={lay.unit_pages}",
        "",
        "# mlcguard backup pool (first pool_blocks blocks of the lower partition)",
        *region("CTNAND_POOL", lay.pool),
        "",
        "# UBI region: MTD exposed by mlcguard in Linux, partition in U-Boot",
        f'CTNAND_UBI_MTD="{lay.ubi.name}"',
        f'CTNAND_UBI_VOLUME="{lay.ubi_volume}"',
        f"CTNAND_UBI_MIN_IO={lay.unit_pages * lay.chip.page_size}",
        *region("CTNAND_UBI", lay.ubi,
                [f"CTNAND_UBI_OFFSET_IN_LOWER={lay.ubi.offset - lay.lower.offset:#x}"]),
        "",
        "# on-flash bad-block table, not covered by any partition",
        *region("CTNAND_BBT", lay.bbt),
        "",
        "# U-Boot",
        f'CTNAND_UBOOT_MTDIDS="{uboot_mtdids(lay)}"',
        f'CTNAND_UBOOT_MTDPARTS="{mtdparts}"',
        f'CTNAND_UBOOT_UBI_PART="{ubi_part}"',
    ]
    return "\n".join(out) + "\n"


def render_markdown(lay: Layout) -> str:
    c, e = lay.chip, lay.ecc
    steps = lay.ecc_steps
    oob_used = steps * (e.user_bytes_per_step + e.ecc_bytes_per_step)

    def row(*cells: str) -> str:
        return "| " + " | ".join(cells) + " |"

    out = [
        _banner(lay, "<!--") + " -->",
        "",
        f"# Cubietruck raw-NAND layout `{lay.id}`",
        "",
        f"{c.model} ({c.cell}, ID `{c.id_bytes}`): {c.blocks} blocks of "
        f"{_human(lay.block_size)} ({c.pages_per_block} pages of {c.page_size} B + "
        f"{c.oob_size} B OOB) = {_human(c.size)}.",
        "",
        f"ECC: on-host BCH, {e.strength} bit per {e.step_size} B, {steps} steps per page, "
        f"{e.user_bytes_per_step} + {e.ecc_bytes_per_step} OOB bytes per step "
        f"({oob_used} of {c.oob_size}), scrambling on, no maximize, on-flash BBT.",
        "",
        "Blocks are inclusive. U-Boot marks every partition read-only.",
        "",
        row("Blocks", "Offset", "Size", "Linux MTD", "Linux", "U-Boot", "Content"),
        row(*["---"] * 7),
    ]
    for p in lay.partitions:
        if p is lay.lower:
            out.append(row(p.span, f"{p.offset:#x}", _human(p.size), f"`{p.name}`",
                           "rw", f"split: `{lay.pool.name}` + `{lay.ubi.name}`",
                           "mlcguard pool + UBI (next table)"))
        else:
            out.append(row(p.span, f"{p.offset:#x}", _human(p.size), f"`{p.name}`",
                           "ro" if p.read_only else "rw", f"`{p.name}`", p.content))
    b = lay.bbt
    out += [
        row(b.span, f"{b.offset:#x}", _human(b.size), "none", "-", "none",
            "on-flash bad-block table (main + mirror), no partition"),
        "",
        f"Inside `{lay.lower.name}` (mlcguard `lower={lay.lower.name}`, "
        f"`pool_blocks={lay.pool_blocks}`, `unit_pages={lay.unit_pages}`: UBI's minimum "
        f"I/O unit is {lay.unit_pages * lay.chip.page_size} bytes):",
        "",
        row("Blocks", "Offset", f"Offset in `{lay.lower.name}`", "Size", "PEBs", "Linux", "U-Boot",
            "Content"),
        row(*["---"] * 8),
        row(lay.pool.span, f"{lay.pool.offset:#x}", "0x0", _human(lay.pool.size),
            str(lay.pool.blocks), "mlcguard pool", f"`{lay.pool.name}`", lay.pool.content),
        row(lay.ubi.span, f"{lay.ubi.offset:#x}", f"{lay.ubi.offset - lay.lower.offset:#x}",
            _human(lay.ubi.size), str(lay.ubi.blocks), f"MTD `{lay.ubi.name}` (mlcguard)",
            f"`{lay.ubi.name}`", lay.ubi.content),
        "",
        "Sizes: " + " + ".join(_human(p.size) for p in lay.partitions)
        + f" + {_human(b.size)} (BBT) = {_human(c.size)}.",
    ]
    return "\n".join(out) + "\n"


OUTPUTS: dict[str, Callable[[Layout], str]] = {
    "ctnand-partitions.dtsi": render_dtsi,
    "uboot-mtdparts.config": render_uboot,
    "ctnand-layout.sh": render_shell,
    "LAYOUT.md": render_markdown,
}


# --------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=(__doc__ or "").split("\n\n")[0],
        epilog="Exit status: 0 ok, 1 generated files are stale (--check), 2 layout rejected.")
    ap.add_argument("--layout", type=Path, default=HERE / "layout.json", metavar="FILE",
                    help="layout to read (default: layout.json next to this script)")
    ap.add_argument("--outdir", type=Path, default=HERE / "generated", metavar="DIR",
                    help="where the generated files live (default: generated/)")
    ap.add_argument("--check", action="store_true",
                    help="do not write; exit 1 if a generated file is missing or stale")
    args = ap.parse_args(argv)

    try:
        lay = load_layout(args.layout)
        # Render everything before touching the output directory, so that a
        # failure can never leave a mix of old and new files behind.
        rendered = {name: render(lay) for name, render in OUTPUTS.items()}
    except LayoutError as e:
        print(f"{GENERATOR}: {e}", file=sys.stderr)
        return 2

    stale = 0
    if not args.check:
        args.outdir.mkdir(parents=True, exist_ok=True)
    for name, text in rendered.items():
        path = args.outdir / name
        old = path.read_text(encoding="utf-8") if path.exists() else None
        if old == text:
            continue
        if args.check:
            stale += 1
            print(f"{GENERATOR}: {path} is stale; run ./{GENERATOR}", file=sys.stderr)
            sys.stderr.writelines(difflib.unified_diff(
                (old or "").splitlines(True), text.splitlines(True),
                f"{name} (committed)", f"{name} (from layout.json)"))
        else:
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path}")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
