# SPDX-License-Identifier: GPL-2.0-or-later
"""fdt.py - minimal flattened-device-tree reader for the equivalence test.

Python standard library only. Reads a DTB into a tree of nodes, resolves
phandles to node paths, and renders every property in a form that does not
depend on phandle numbering, so that two DTBs built from different sources
(Armbian 6.18 with -@, Debian 6.12 without) compare by meaning.
"""

from __future__ import annotations

import struct
from typing import Dict, Iterator, List, Optional, Tuple

FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE, FDT_END_NODE, FDT_PROP, FDT_NOP, FDT_END = 1, 2, 3, 4, 9
PHANDLE_PROPS = ("phandle", "linux,phandle")


class FdtError(ValueError):
    """The file is not a DTB this reader understands."""


class Node:
    __slots__ = ("path", "name", "props", "children", "parent")

    def __init__(self, path: str, name: str, parent: Optional[Node]) -> None:
        self.path = path
        self.name = name
        self.props: Dict[str, bytes] = {}   # in DTB order
        self.children: List[Node] = []      # in DTB order
        self.parent = parent

    def __repr__(self) -> str:
        return "<Node %s>" % self.path


class FDT:
    """One DTB: nodes by path, phandle -> node, node path -> labels."""

    def __init__(self, path: str) -> None:
        try:
            with open(path, "rb") as f:
                blob = f.read()
        except OSError as e:
            raise FdtError("%s: %s" % (path, e.strerror)) from e
        self.path = path
        self.nodes: Dict[str, Node] = {}
        self.root: Node = Node("/", "", None)
        try:
            self._parse(blob)
        except (struct.error, ValueError, IndexError, UnicodeDecodeError) as e:
            if isinstance(e, FdtError):
                raise
            raise FdtError("%s: truncated or corrupt DTB (%s)" % (path, e)) from e
        self.phandles: Dict[int, Node] = {}
        for n in self.nodes.values():
            for key in PHANDLE_PROPS:
                if key in n.props and len(n.props[key]) == 4:
                    self.phandles[struct.unpack(">I", n.props[key])[0]] = n
        self.labels: Dict[str, List[str]] = {}
        sym = self.nodes.get("/__symbols__")
        if sym:
            for k, v in sym.props.items():
                self.labels.setdefault(v.rstrip(b"\0").decode(), []).append(k)

    def _parse(self, blob: bytes) -> None:
        if len(blob) < 40:
            raise FdtError("%s: not a DTB (%d bytes)" % (self.path, len(blob)))
        (magic, _size, off_struct, off_strings, _off_rsv, version, _last,
         _boot_cpu, size_strings, size_struct) = struct.unpack_from(">10I", blob, 0)
        if magic != FDT_MAGIC:
            raise FdtError("%s: not a DTB (magic %#x)" % (self.path, magic))
        if version < 17:
            raise FdtError("%s: DTB version %d < 17" % (self.path, version))
        strings = blob[off_strings:off_strings + size_strings]
        pos, end = off_struct, off_struct + size_struct
        stack: List[Node] = []
        have_root = False
        while pos < end:
            (tok,) = struct.unpack_from(">I", blob, pos)
            pos += 4
            if tok == FDT_BEGIN_NODE:
                nul = blob.index(b"\0", pos)
                name = blob[pos:nul].decode()
                pos = (nul + 4) & ~3
                parent = stack[-1] if stack else None
                if parent is None:
                    p = "/"
                elif parent.path == "/":
                    p = "/" + name
                else:
                    p = parent.path + "/" + name
                n = Node(p, name, parent)
                if parent is None:
                    self.root = n
                    have_root = True
                else:
                    parent.children.append(n)
                self.nodes[p] = n
                stack.append(n)
            elif tok == FDT_END_NODE:
                stack.pop()
            elif tok == FDT_PROP:
                ln, nameoff = struct.unpack_from(">II", blob, pos)
                pos += 8
                pname = strings[nameoff:strings.index(b"\0", nameoff)].decode()
                stack[-1].props[pname] = blob[pos:pos + ln]
                pos = (pos + ln + 3) & ~3
            elif tok == FDT_NOP:
                continue
            elif tok == FDT_END:
                break
            else:
                raise FdtError("%s: bad token %#x at offset %#x" % (self.path, tok, pos - 4))
        if not have_root:
            raise FdtError("%s: DTB without a root node" % self.path)

    # -- basic accessors ---------------------------------------------------

    def get(self, path: str) -> Optional[Node]:
        return self.nodes.get(path)

    def node_of(self, phandle: int) -> Optional[Node]:
        return self.phandles.get(phandle)

    @staticmethod
    def cells(raw: bytes) -> Optional[List[int]]:
        """The property as a list of u32, or None if its length does not fit."""
        if len(raw) % 4:
            return None
        return list(struct.unpack(">%dI" % (len(raw) // 4), raw))

    @staticmethod
    def strings(raw: bytes) -> Optional[List[str]]:
        """The property as a string list, or None if it is not one."""
        if not raw or raw[-1] != 0:
            return None
        parts = raw[:-1].split(b"\0")
        try:
            out = [p.decode("ascii") for p in parts]
        except UnicodeDecodeError:
            return None
        if any(p == "" or not p.isprintable() for p in out):
            return None
        return out

    def str_prop(self, node: Node, name: str, default: Optional[str] = None) -> Optional[str]:
        raw = node.props.get(name)
        if raw is None:
            return default
        s = self.strings(raw)
        return s[0] if s else default

    def u32_prop(self, node: Node, name: str, default: Optional[int] = None) -> Optional[int]:
        raw = node.props.get(name)
        if raw is None or len(raw) != 4:
            return default
        return struct.unpack(">I", raw)[0]

    def compatible(self, node: Node) -> List[str]:
        raw = node.props.get("compatible")
        return (self.strings(raw) or []) if raw is not None else []

    def status_ok(self, node: Node) -> bool:
        return self.str_prop(node, "status", "okay") in ("okay", "ok")

    def enabled(self, node: Optional[Node]) -> bool:
        """Enabled = this node and every ancestor have no status or okay."""
        while node is not None:
            if not self.status_ok(node):
                return False
            node = node.parent
        return True

    def walk(self, node: Optional[Node] = None) -> Iterator[Node]:
        node = node or self.root
        yield node
        for c in node.children:
            yield from self.walk(c)

    def interrupt_parent(self, node: Node) -> Optional[Node]:
        n: Optional[Node] = node
        while n is not None:
            ph = self.u32_prop(n, "interrupt-parent")
            if ph is not None:
                return self.node_of(ph)
            n = n.parent
        return None

    def addr_cells(self, node: Node) -> int:
        p = node.parent
        return self.u32_prop(p, "#address-cells", 2) if p else 2  # type: ignore[return-value]

    def size_cells(self, node: Node) -> int:
        p = node.parent
        return self.u32_prop(p, "#size-cells", 1) if p else 1  # type: ignore[return-value]


# Properties that hold a list of <phandle args...>, and the #cells property
# of the provider that says how many args follow each phandle (None: none).
PHANDLE_ARGS: Dict[str, Optional[str]] = {
    "clocks": "#clock-cells",
    "assigned-clocks": "#clock-cells",
    "assigned-clock-parents": "#clock-cells",
    "resets": "#reset-cells",
    "dmas": "#dma-cells",
    "phys": "#phy-cells",
    "pwms": "#pwm-cells",
    "power-domains": "#power-domain-cells",
    "interrupts-extended": "#interrupt-cells",
    "thermal-sensors": "#thermal-sensor-cells",
    "io-channels": "#io-channel-cells",
    "sound-dai": "#sound-dai-cells",
    "mboxes": "#mbox-cells",
    "iommus": "#iommu-cells",
    "nvmem-cells": None,
    "cooling-device": "#cooling-cells",
    "operating-points-v2": None,
    "interconnects": "#interconnect-cells",
}
# Properties of <phandle args...> whose provider has no #cells property: the
# number of args is fixed by the binding.
FIXED_ARGS: Dict[str, int] = {
    "allwinner,sram": 1,        # <&sram-section mux-value>
}
# Properties that are a single phandle or a plain list of phandles.
PHANDLE_LIST = frozenset({
    "interrupt-parent", "phy-handle", "phy", "mmc-pwrseq", "cpu",
    "remote-endpoint", "ddc-i2c-bus", "allwinner,pipelines", "cpu-dai",
    "sram", "trip", "wakeup-parent", "msi-parent", "nvmem", "memory-region",
    "allwinner,tcon-channel", "extcon", "cooling-device-node",
    "sound-dai-node", "audio-routing-node", "next-level-cache",
    "local-timer", "hdmi-phy", "cpus", "mux-controls",
})
STRING_PROPS = frozenset({
    "compatible", "status", "clock-names", "reset-names", "dma-names",
    "phy-names", "interrupt-names", "pinctrl-names", "reg-names",
    "clock-output-names", "regulator-name", "label", "pins", "groups",
    "function", "device_type", "phy-mode", "phy-connection-type",
    "linux,default-trigger", "default-state", "model", "dr_mode",
    "nvmem-cell-names", "pwm-names", "power-domain-names", "io-channel-names",
    "stdout-path", "bootargs", "method", "enable-method", "type",
    "simple-audio-card,name", "simple-audio-card,format", "mbox-names",
    "sound-name-prefix", "x-powers,self-working-mode", "brcm,board-type",
})


def is_gpio_prop(name: str) -> bool:
    return name.endswith("-gpios") or name in ("gpios", "gpio")


def has_args(name: str) -> bool:
    """True for <phandle args...> lists, False for plain phandle lists."""
    return name in FIXED_ARGS or name in PHANDLE_ARGS or is_gpio_prop(name)


def is_phandle_prop(name: str) -> bool:
    return (has_args(name) or name in PHANDLE_LIST or name.endswith("-supply")
            or (name.startswith("pinctrl-") and name != "pinctrl-names"))


class _Unresolved(Exception):
    """A cell that should be a phandle names no node."""


def _arg_entries(fdt: FDT, name: str,
                 cells: List[int]) -> Iterator[Tuple[Optional[Node], List[int]]]:
    """(target, args) for every entry of a <phandle args...> property; target
    is None for an empty entry (a 0 cell, e.g. a gap in a gpio list). Raises
    _Unresolved at a phandle that names no node."""
    fixed = FIXED_ARGS.get(name)
    cells_prop = "#gpio-cells" if is_gpio_prop(name) else PHANDLE_ARGS.get(name)
    i = 0
    while i < len(cells):
        if cells[i] == 0:
            yield None, []
            i += 1
            continue
        tgt = fdt.node_of(cells[i])
        if tgt is None:
            raise _Unresolved
        if fixed is not None:
            n = fixed
        else:
            n = (fdt.u32_prop(tgt, cells_prop, 0) or 0) if cells_prop else 0
        yield tgt, cells[i + 1:i + 1 + n]
        i += 1 + n


def render_phandles(fdt: FDT, name: str, cells: List[int]) -> Optional[str]:
    """A phandle-valued property with every phandle replaced by the path of
    its target; None if a phandle does not resolve (then it is no such list)."""
    out = []
    if has_args(name):
        try:
            for tgt, args in _arg_entries(fdt, name, cells):
                if tgt is None:
                    if name in FIXED_ARGS:
                        return None
                    out.append("<0>")
                else:
                    out.append("<&%s%s>" % (tgt.path, "".join(" %#x" % a for a in args)))
        except _Unresolved:
            return None
        return " ".join(out)
    for ph in cells:
        if ph == 0:             # e.g. extcon = <&usbphy 0>: index, not a phandle
            out.append("0")
            continue
        tgt = fdt.node_of(ph)
        if tgt is None:
            return None
        out.append("&" + tgt.path)
    return " ".join("<%s>" % x for x in out)


def _quoted(strings: List[str]) -> str:
    return ", ".join('"%s"' % x for x in strings)


def render(fdt: FDT, node: Node, name: str, raw: bytes) -> str:
    """Render a property so that equal meaning gives an equal string."""
    if name in PHANDLE_PROPS:
        return "<phandle>"
    if name in STRING_PROPS or name.endswith("-names"):
        s = fdt.strings(raw)
        if s is not None:
            return _quoted(s)
    if not raw:
        return "<true>"
    c = fdt.cells(raw)
    if c is not None and is_phandle_prop(name):
        r = render_phandles(fdt, name, c)
        if r is not None:
            return r
    if name == "interrupts" and c is not None:
        ip = fdt.interrupt_parent(node)
        n = (fdt.u32_prop(ip, "#interrupt-cells", 1) if ip else 1) or 0
        if n:
            groups = [c[i:i + n] for i in range(0, len(c), n)]
            return "%s: %s" % (ip.path if ip else "?", " ".join(
                "<%s>" % " ".join(hex(x) for x in g) for g in groups))
    if name == "reg" and c is not None:
        a, s_cells = fdt.addr_cells(node), fdt.size_cells(node)
        step = a + s_cells
        if step and len(c) % step == 0:
            out = []
            for i in range(0, len(c), step):
                addr = 0
                for x in c[i:i + a]:
                    addr = (addr << 32) | x
                size = 0
                for x in c[i + a:i + step]:
                    size = (size << 32) | x
                out.append("<%#x %#x>" % (addr, size) if s_cells else "<%#x>" % addr)
            return " ".join(out)
    s = fdt.strings(raw)
    if s is not None and len(raw) > 1 and (len(raw) % 4 or len(s) > 1 or
                                           len(s[0]) >= 3):
        return _quoted(s)
    if c is not None:
        return "<%s>" % " ".join(hex(x) for x in c)
    return "[%s]" % raw.hex()


def references(fdt: FDT, node: Node) -> List[Tuple[str, Node]]:
    """(property, target node) for every phandle in the phandle-valued
    properties of node, in property order."""
    out: List[Tuple[str, Node]] = []
    for name, raw in node.props.items():
        if name in PHANDLE_PROPS or not is_phandle_prop(name):
            continue
        c = fdt.cells(raw)
        if not c:
            continue
        if has_args(name):
            try:
                for tgt, _args in _arg_entries(fdt, name, c):
                    if tgt is not None:
                        out.append((name, tgt))
            except _Unresolved:
                pass            # keep what resolved before it
        else:
            for ph in c:
                tgt = fdt.node_of(ph) if ph else None
                if tgt is not None:
                    out.append((name, tgt))
    # interrupts: the (inherited) interrupt parent is a supplier too
    if "interrupts" in node.props:
        ip = fdt.interrupt_parent(node)
        if ip is not None and ("interrupt-parent", ip) not in out:
            out.append(("interrupt-parent", ip))
    return out


def rendered_props(fdt: FDT, node: Node) -> Dict[str, str]:
    return {k: render(fdt, node, k, v) for k, v in node.props.items()}
