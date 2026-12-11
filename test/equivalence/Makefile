# SPDX-License-Identifier: GPL-2.0-or-later
#
# Equivalence test: proven Armbian system vs. new Debian system (README.md).
# From the repository root: make equivalence, or make -C test/equivalence [target]
#
# make equivalence  build both merged DTBs and write build/report.{txt,md}
#                   (default target). Exit status of equivalence.sh:
#                   0 = no REGRESSION-RISK, or all of them accepted in
#                   accepted-risks.ini; 1 = a new or changed REGRESSION-RISK;
#                   2 = could not run. make reports 1 and 2 as an error.
# make fetch        download the pinned inputs into .cache/ (fetch-inputs.sh);
#                   local copies via DEBIAN_IMAGE_DEB, ARMBIAN_DTB_DEB,
#                   ARMBIAN_IMAGE_DEB, FIRMWARE_DEB and, for the two optional
#                   inputs, ARMBIAN_6_18_38_IMAGE_DEB and PROVEN_ROOTFS
#                   (./fetch-inputs.sh -h)
# make report       equivalence, then copy build/report.md to REPORT.md
# make clean        remove build/
# make distclean    remove build/ and .cache/
#
# Everything is written below this directory (build/, .cache/); the
# repository's "make check" writes to ../../build/ and ../../.cache/.

.PHONY: equivalence fetch report clean distclean

equivalence:
	./equivalence.sh

fetch:
	./fetch-inputs.sh

# REPORT.md is committed; it records the result for the inputs it lists.
# A failed gate (exit 1) still updates it; exit 2 (no report) does not.
report:
	rc=0; ./equivalence.sh >/dev/null || rc=$$?; \
	if [ $$rc -le 1 ]; then cp build/report.md REPORT.md; fi; exit $$rc

clean:
	rm -rf build

distclean: clean
	rm -rf .cache
