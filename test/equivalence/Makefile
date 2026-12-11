# SPDX-License-Identifier: GPL-2.0-or-later
#
# Equivalence test: proven Armbian system vs. new Debian system (README.md).
# From the repository root: make -C test/equivalence [target]
#
# make fetch        download the pinned inputs into .cache/ (fetch-inputs.sh);
#                   local copies via DEBIAN_IMAGE_DEB, ARMBIAN_DTB_DEB,
#                   ARMBIAN_IMAGE_DEB, ARMBIAN_6_18_38_IMAGE_DEB, FIRMWARE_DEB,
#                   PROVEN_ROOTFS (see fetch-inputs.sh -h)
# make equivalence  build both merged DTBs and write build/report.{txt,md};
#                   exit 0 = no REGRESSION-RISK, 1 = at least one, 2 = could
#                   not run (default target)
# make report       equivalence, then copy build/report.md to REPORT.md
# make clean        remove build/
# make distclean    remove build/ and .cache/

.PHONY: equivalence fetch report clean distclean

equivalence:
	./equivalence.sh

fetch:
	./fetch-inputs.sh

# REPORT.md is committed; it records the result for the inputs it lists.
# A REGRESSION-RISK (exit 1) still updates it; exit 2 does not.
report:
	./equivalence.sh >/dev/null; rc=$$?; \
	if [ $$rc -le 1 ]; then cp build/report.md REPORT.md; fi; exit $$rc

clean:
	rm -rf build

distclean: clean
	rm -rf .cache
