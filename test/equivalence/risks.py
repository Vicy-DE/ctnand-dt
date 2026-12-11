# SPDX-License-Identifier: GPL-2.0-or-later
"""risks.py - the accepted-risk gate of the equivalence test.

accepted-risks.ini lists every REGRESSION-RISK that was reviewed and
accepted, one section per risk:

    [R1]
    risk        = dt:/soc/mmc@1c12000/wifi@1    key printed by the test
    fingerprint = 0123456789abcdef              what was compared, see below
    reason      = why the risk exists
    mitigation  = what makes it acceptable, and the fallback
    owner       = the step that settles it (bench test, packaging, ...)

The fingerprint is the first 16 hex digits of the sha256 over the risk key
and the compared values of its report row (the "Proven" and "New" columns,
or the row's own facts where a column also carries run-dependent text). It
changes when the difference itself changes, not when its explanation is
reworded.

A risk the test finds is
  accepted  if an entry has its key and its fingerprint,
  CHANGED   if an entry has its key but another fingerprint,
  NEW       if no entry has its key;
an entry whose risk is not found any more is STALE (reported, not an
error). The gate passes when no risk is NEW or CHANGED.

Python standard library only.
"""

from __future__ import annotations

import configparser
import hashlib
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

REQUIRED = ("risk", "fingerprint", "reason", "mitigation", "owner")
FINGERPRINT = re.compile(r"^[0-9a-f]{16}$")


class RisksFileError(Exception):
    """accepted-risks.ini is unreadable or incomplete."""


def fingerprint(key: str, facts: Sequence[str]) -> str:
    h = hashlib.sha256()
    for part in (key, *facts):
        h.update(part.encode())
        h.update(b"\0")
    return h.hexdigest()[:16]


@dataclass(frozen=True)
class Accepted:
    """One entry of accepted-risks.ini."""
    id: str
    risk: str
    fingerprint: str
    reason: str
    mitigation: str
    owner: str


@dataclass(frozen=True)
class Found:
    """One REGRESSION-RISK row of the report."""
    key: str
    fingerprint: str
    item: str
    proven: str
    new: str
    note: str


@dataclass(frozen=True)
class Verdict:
    found: Found
    state: str                      # "accepted", "CHANGED" or "NEW"
    entry: Optional[Accepted]       # None for NEW


@dataclass(frozen=True)
class Gate:
    verdicts: List[Verdict]
    stale: List[Accepted]

    @property
    def failed(self) -> List[Verdict]:
        return [v for v in self.verdicts if v.state != "accepted"]

    @property
    def ok(self) -> bool:
        return not self.failed


def load(path: str) -> List[Accepted]:
    """Read accepted-risks.ini; RisksFileError says what is wrong with it."""
    # No [DEFAULT] section (a name no file can contain): every entry has to
    # spell out its own fields. No interpolation, "=" only, "#" comments only.
    cp = configparser.ConfigParser(interpolation=None, default_section="\0none",
                                   delimiters=("=",), comment_prefixes=("#",))
    try:
        with open(path) as f:
            cp.read_file(f, source=path)
    except OSError as e:
        raise RisksFileError("%s: %s" % (path, e.strerror)) from e
    except configparser.Error as e:
        raise RisksFileError("%s: %s" % (path, str(e).replace("\n", " "))) from e
    out: List[Accepted] = []
    by_key: Dict[str, str] = {}
    for rid in cp.sections():
        sec = cp[rid]
        missing = [k for k in REQUIRED if not sec.get(k, "").strip()]
        if missing:
            raise RisksFileError("%s: [%s] lacks %s" % (path, rid, ", ".join(missing)))
        unknown = sorted(set(sec) - set(REQUIRED))
        if unknown:
            raise RisksFileError("%s: [%s] has unknown key %s (known: %s)"
                                 % (path, rid, ", ".join(unknown), ", ".join(REQUIRED)))
        fields = {k: " ".join(sec[k].split()) for k in REQUIRED}
        if not FINGERPRINT.match(fields["fingerprint"]):
            raise RisksFileError("%s: [%s] fingerprint '%s' is not 16 hex digits"
                                 % (path, rid, fields["fingerprint"]))
        if fields["risk"] in by_key:
            raise RisksFileError("%s: [%s] and [%s] both accept %s"
                                 % (path, by_key[fields["risk"]], rid, fields["risk"]))
        by_key[fields["risk"]] = rid
        out.append(Accepted(id=rid, **fields))
    return out


def evaluate(found: Sequence[Found], accepted: Sequence[Accepted]) -> Gate:
    by_key = {a.risk: a for a in accepted}
    verdicts = []
    for f in found:
        entry = by_key.get(f.key)
        if entry is None:
            verdicts.append(Verdict(f, "NEW", None))
        elif entry.fingerprint != f.fingerprint:
            verdicts.append(Verdict(f, "CHANGED", entry))
        else:
            verdicts.append(Verdict(f, "accepted", entry))
    keys = {f.key for f in found}
    return Gate(verdicts, [a for a in accepted if a.risk not in keys])


def stanza(f: Found) -> str:
    """An accepted-risks.ini entry for f, to be completed by the reviewer."""
    return ("[R?]\n"
            "risk        = %s\n"
            "fingerprint = %s\n"
            "reason      = ...\n"
            "mitigation  = ...\n"
            "owner       = ...\n" % (f.key, f.fingerprint))
