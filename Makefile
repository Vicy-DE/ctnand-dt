# SPDX-License-Identifier: GPL-2.0-or-later
#
# make              regenerate generated/ from layout.json and rebuild ctnand.dtbo
# make fetch        download the pinned inputs of "make check" into .cache/
#                   (fetch.sh)
# make check        test the overlay (check-overlay.sh); changes nothing but
#                   build/
# make fetch-all    the inputs of "make check" and of "make equivalence"; the
#                   Debian kernel package both need is downloaded once
# make equivalence  compare the new Debian system with the proven Armbian one
#                   (test/equivalence/README.md); changes nothing but
#                   test/equivalence/build/
# make test         check, then equivalence
# make clean        remove build/ and test/equivalence/build/
# make distclean    clean, and remove .cache/ and test/equivalence/.cache/
#
# generated/ and ctnand.dtbo are committed, so both targets of "all" always
# run: they are cheap, their output is deterministic, and file timestamps
# after a git checkout say nothing about what is up to date.
#
# "make check" does not download anything. It takes Debian's DTB, the kernel
# bindings, U-Boot's libfdt and dtschema from .cache/, or from wherever
# STOCK_DTB, KSRC, UBOOT_TREES and DTSCHEMA_VENV point (make check KSRC=...),
# and stops with exit status 2 if one of them is missing.

DTC    ?= dtc
PYTHON ?= python3
# Debian DTB to test against; empty = the default of check-overlay.sh
STOCK_DTB ?=

.PHONY: all generate dtbo fetch fetch-all check equivalence test clean distclean

all: generate dtbo

generate:
	$(PYTHON) -I gen-layout.py

# No -@: the overlay must not depend on __symbols__ (README.md, "The overlay").
dtbo: generate
	$(DTC) -I dts -O dtb -o ctnand.dtbo ctnand.dtso

fetch:
	./fetch.sh

# The equivalence test's inputs first: fetch.sh then finds Debian's DTB in
# test/equivalence/.cache/ and does not download the package again.
fetch-all:
	$(MAKE) -C test/equivalence fetch
	./fetch.sh

check:
	./check-overlay.sh $(STOCK_DTB)

# The two tests share no output: check-overlay.sh writes build/ only,
# equivalence.sh test/equivalence/build/ only.
equivalence:
	$(MAKE) -C test/equivalence equivalence

test: check equivalence

clean:
	rm -rf build
	$(MAKE) -C test/equivalence clean

distclean:
	rm -rf build .cache
	$(MAKE) -C test/equivalence distclean
