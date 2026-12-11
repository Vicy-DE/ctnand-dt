# SPDX-License-Identifier: GPL-2.0-or-later
"""fdt.py - minimal flattened-device-tree reader for the equivalence test.

Python standard library only. Reads a DTB into a tree of nodes, resolves
phandles to node paths, and renders every property in a form that does not
depend on phandle numbering, so that two DTBs built from different sources
(Armbian 6.18 with -@, Debian 6.12 without) compare by meaning.
"""

import struct

FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE, FDT_END_NODE, FDT_PROP, FDT_NOP, FDT_END = 1, 2, 3, 4, 9


class Node:
    __slots__ = ("path", "name", "props", "children", "parent")

    def __init__(self, path, name, parent):
        self.path = path
        self.name = name
        self.props = {}         # name -> bytes, in DTB order
        self.children = []      # Node, in DTB order
        self.parent = parent

    def __repr__(self):
        return "<Node %s>" % self.path


class FDT:
    def __init__(self, path):
        with open(path, "rb") as f:
            blob = f.read()
        (magic, _size, off_struct, off_strings, _off_rsv, version, _last,
         _boot_cpu, size_strings, size_struct) = struct.unpack_from(">10I", blob, 0)
        if magic != FDT_MAGIC:
            raise ValueError("%s: not a DTB" % path)
        if version < 17:
            raise ValueError("%s: DTB version %d < 17" % (path, version))
        strings = blob[off_strings:off_strings + size_strings]
        self.nodes = {}
        self.root = None
        pos, end = off_struct, off_struct + size_struct
        stack = []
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
                raise ValueError("%s: bad token %#x" % (path, tok))
        self.phandles = {}
        for n in self.nodes.values():
            for key in ("phandle", "linux,phandle"):
                if key in n.props and len(n.props[key]) == 4:
                    self.phandles[struct.unpack(">I", n.props[key])[0]] = n
        self.labels = {}
        sym = self.nodes.get("/__symbols__")
        if sym:
            for k, v in sym.props.items():
                self.labels.setdefault(v.rstrip(b"\0").decode(), []).append(k)

    # -- basic accessors ---------------------------------------------------

    def get(self, path):
        return self.nodes.get(path)

    def node_of(self, phandle):
        return self.phandles.get(phandle)

    @staticmethod
    def cells(raw):
        if len(raw) % 4:
            return None
        return list(struct.unpack(">%dI" % (len(raw) // 4), raw))

    @staticmethod
    def strings(raw):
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

    def str_prop(self, node, name, default=None):
        raw = node.props.get(name)
        if raw is None:
            return default
        s = self.strings(raw)
        return s[0] if s else default

    def u32_prop(self, node, name, default=None):
        raw = node.props.get(name)
        if raw is None or len(raw) != 4:
            return default
        return struct.unpack(">I", raw)[0]

    def compatible(self, node):
        raw = node.props.get("compatible")
        return (self.strings(raw) or []) if raw is not None else []

    def status_ok(self, node):
        s = self.str_prop(node, "status", "okay")
        return s in ("okay", "ok")

    def enabled(self, node):
        """Enabled = this node and every ancestor have no status or okay."""
        while node is not None:
            if not self.status_ok(node):
                return False
            node = node.parent
        return True

    def walk(self, node=None):
        node = node or self.root
        yield node
        for c in node.children:
            yield from self.walk(c)

    def interrupt_parent(self, node):
        n = node
        while n is not None:
            ph = self.u32_prop(n, "interrupt-parent")
            if ph is not None:
                return self.node_of(ph)
            n = n.parent
        return None

    def addr_cells(self, node):
        p = node.parent
        return self.u32_prop(p, "#address-cells", 2) if p else 2

    def size_cells(self, node):
        p = node.parent
        return self.u32_prop(p, "#size-cells", 1) if p else 1


# Properties that hold a list of <phandle args...>, and the #cells property
# of the provider that says how many args follow each phandle.
PHANDLE_ARGS = {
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
FIXED_ARGS = {
    "allwinner,sram": 1,        # <&sram-section mux-value>
}
# Properties that are a single phandle or a plain list of phandles.
PHANDLE_LIST = {
    "interrupt-parent", "phy-handle", "phy", "mmc-pwrseq", "cpu",
    "remote-endpoint", "ddc-i2c-bus", "allwinner,pipelines", "cpu-dai",
    "sram", "trip", "wakeup-parent", "msi-parent", "nvmem", "memory-region",
    "allwinner,tcon-channel", "extcon", "cooling-device-node",
    "sound-dai-node", "audio-routing-node", "next-level-cache",
    "local-timer", "hdmi-phy", "cpus", "mux-controls", "extcon",
}
STRING_PROPS = {
    "compatible", "status", "clock-names", "reset-names", "dma-names",
    "phy-names", "interrupt-names", "pinctrl-names", "reg-names",
    "clock-output-names", "regulator-name", "label", "pins", "groups",
    "function", "device_type", "phy-mode", "phy-connection-type",
    "linux,default-trigger", "default-state", "model", "dr_mode",
    "nvmem-cell-names", "pwm-names", "power-domain-names", "io-channel-names",
    "stdout-path", "bootargs", "method", "enable-method", "type",
    "simple-audio-card,name", "simple-audio-card,format", "mbox-names",
    "sound-name-prefix", "x-powers,self-working-mode", "brcm,board-type",
}


def is_phandle_prop(name):
    return (name in PHANDLE_ARGS or name in PHANDLE_LIST or name in FIXED_ARGS
            or name.endswith("-supply") or name.endswith("-gpios")
            or name in ("gpios", "gpio") or name.startswith("pinctrl-")
            and name != "pinctrl-names")


def render(fdt, node, name, raw):
    """Render a property so that equal meaning gives an equal string."""
    if name in ("phandle", "linux,phandle"):
        return "<phandle>"
    if name in STRING_PROPS or name.endswith("-names") or name == "pins":
        s = fdt.strings(raw)
        if s is not None:
            return ", ".join('"%s"' % x for x in s)
    if not raw:
        return "<true>"
    c = fdt.cells(raw)
    if c is not None and is_phandle_prop(name):
        r = render_phandles(fdt, name, c)
        if r is not None:
            return r
    if name == "interrupts" and c is not None:
        ip = fdt.interrupt_parent(node)
        n = fdt.u32_prop(ip, "#interrupt-cells", 1) if ip else 1
        groups = [c[i:i + n] for i in range(0, len(c), n)]
        return "%s: %s" % (ip.path if ip else "?", " ".join(
            "<%s>" % " ".join(hex(x) for x in g) for g in groups))
    if name == "reg" and c is not None:
        a, s = fdt.addr_cells(node), fdt.size_cells(node)
        step = a + s
        if step and len(c) % step == 0:
            out = []
            for i in range(0, len(c), step):
                addr = 0
                for x in c[i:i + a]:
                    addr = (addr << 32) | x
                size = 0
                for x in c[i + a:i + step]:
                    size = (size << 32) | x
                out.append("<%#x %#x>" % (addr, size) if s else "<%#x>" % addr)
            return " ".join(out)
    s = fdt.strings(raw)
    if s is not None and len(raw) > 1 and (len(raw) % 4 or len(s) > 1 or
                                           len(s[0]) >= 3):
        return ", ".join('"%s"' % x for x in s)
    if c is not None:
        return "<%s>" % " ".join(hex(x) for x in c)
    return "[%s]" % raw.hex()


def render_phandles(fdt, name, c):
    cells_prop = PHANDLE_ARGS.get(name)
    out = []
    i = 0
    if name in FIXED_ARGS:
        n = FIXED_ARGS[name]
        while i < len(c):
            tgt = fdt.node_of(c[i])
            if tgt is None:
                return None
            args = c[i + 1:i + 1 + n]
            out.append("<&%s%s>" % (tgt.path, "".join(" %#x" % a for a in args)))
            i += 1 + n
        return " ".join(out)
    if name in PHANDLE_ARGS or name.endswith("-gpios") or name in ("gpios", "gpio"):
        if name.endswith("-gpios") or name in ("gpios", "gpio"):
            cells_prop = "#gpio-cells"
        while i < len(c):
            if c[i] == 0:       # empty entry, e.g. a gap in a gpio list
                out.append("<0>")
                i += 1
                continue
            tgt = fdt.node_of(c[i])
            if tgt is None:
                return None
            n = fdt.u32_prop(tgt, cells_prop, 0) if cells_prop else 0
            args = c[i + 1:i + 1 + n]
            out.append("<&%s%s>" % (tgt.path, "".join(" %#x" % a for a in args)))
            i += 1 + n
        return " ".join(out)
    for ph in c:
        if ph == 0:             # e.g. extcon = <&usbphy 0>: index, not a phandle
            out.append("0")
            continue
        tgt = fdt.node_of(ph)
        if tgt is None:
            return None
        out.append("&" + tgt.path)
    return " ".join("<%s>" % x for x in out)


def references(fdt, node):
    """(property, target node) for every phandle in the phandle-valued
    properties of node, in property order."""
    out = []
    for name, raw in node.props.items():
        if name in ("phandle", "linux,phandle") or not is_phandle_prop(name):
            continue
        c = fdt.cells(raw)
        if not c:
            continue
        if name in FIXED_ARGS or name in PHANDLE_ARGS or name.endswith("-gpios") \
                or name in ("gpios", "gpio"):
            if name in FIXED_ARGS:
                fixed, cells_prop = FIXED_ARGS[name], None
            else:
                fixed = None
                cells_prop = ("#gpio-cells" if name.endswith("-gpios") or name in ("gpios", "gpio")
                              else PHANDLE_ARGS[name])
            i = 0
            while i < len(c):
                if c[i] == 0:
                    i += 1
                    continue
                tgt = fdt.node_of(c[i])
                if tgt is None:
                    break
                out.append((name, tgt))
                n = fixed if fixed is not None else (fdt.u32_prop(tgt, cells_prop, 0) if cells_prop else 0)
                i += 1 + n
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


def rendered_props(fdt, node):
    return {k: render(fdt, node, k, v) for k, v in node.props.items()}
