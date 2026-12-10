# SPDX-License-Identifier: GPL-2.0-or-later
#
# make          regenerate generated/ from layout.json and rebuild ctnand.dtbo
# make fetch    download the pinned test inputs into .cache/ (fetch.sh)
# make check    run every test (check-overlay.sh); changes nothing but build/
# make clean    remove build/
# make distclean  remove build/ and .cache/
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

.PHONY: all generate dtbo fetch check clean distclean

all: generate dtbo

generate:
	$(PYTHON) -I gen-layout.py

# No -@: the overlay must not depend on __symbols__ (README.md, "The overlay").
dtbo: generate
	$(DTC) -I dts -O dtb -o ctnand.dtbo ctnand.dtso

fetch:
	./fetch.sh

check:
	./check-overlay.sh $(STOCK_DTB)

clean:
	rm -rf build

distclean: clean
	rm -rf .cache
