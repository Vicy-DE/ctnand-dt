# SPDX-License-Identifier: GPL-2.0-or-later
#
# make          regenerate generated/ from layout.json and rebuild ctnand.dtbo
# make check    run every test (check-overlay.sh); changes nothing but build/
# make clean    remove build/
#
# generated/ and ctnand.dtbo are committed, so both targets of "all" always
# run: they are cheap, their output is deterministic, and file timestamps
# after a git checkout say nothing about what is up to date.

DTC    ?= dtc
PYTHON ?= python3
# Debian DTB to test against; empty = the default of check-overlay.sh
STOCK_DTB ?=

.PHONY: all generate dtbo check clean

all: generate dtbo

generate:
	$(PYTHON) -I gen-layout.py

# No -@: the overlay must not depend on __symbols__ (README.md, "The overlay").
dtbo: generate
	$(DTC) -I dts -O dtb -o ctnand.dtbo ctnand.dtso

check:
	./check-overlay.sh $(STOCK_DTB)

clean:
	rm -rf build
