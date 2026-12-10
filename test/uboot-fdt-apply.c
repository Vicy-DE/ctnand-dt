// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * Apply a DT overlay the way U-Boot's sysboot does it (boot/pxe_utils.c,
 * label_boot_fdtoverlay()): the base DTB gets the headroom of
 * fdt_shrink_to_minimum(working_fdt, 8192), then fdt_overlay_apply() runs.
 * check-overlay.sh compiles this against U-Boot's own copy of libfdt
 * (scripts/dtc/libfdt of the U-Boot tree), so a pass means "applies with
 * U-Boot's libfdt", not only with the host's fdtoverlay.
 *
 * usage: uboot-fdt-apply BASE.dtb OVERLAY.dtbo OUT.dtb
 * Prints the headroom used; exits non-zero on any libfdt error.
 */
#include <stdio.h>
#include <stdlib.h>
#include <libfdt.h>

/* boot/pxe_utils.c: fdt_shrink_to_minimum(working_fdt, 8192) */
#define PXE_OVERLAY_HEADROOM	8192

static void *slurp(const char *path, size_t *len)
{
	FILE *f = fopen(path, "rb");
	void *buf = NULL;
	long n;

	if (!f || fseek(f, 0, SEEK_END) || (n = ftell(f)) <= 0 ||
	    fseek(f, 0, SEEK_SET) || !(buf = malloc(n)) ||
	    fread(buf, 1, n, f) != (size_t)n) {
		fprintf(stderr, "cannot read %s\n", path);
		exit(2);
	}
	fclose(f);
	*len = n;
	return buf;
}

int main(int argc, char **argv)
{
	size_t base_len, ovl_len;
	void *base, *ovl, *fdt;
	int size, err;
	FILE *out;

	if (argc != 4) {
		fprintf(stderr, "usage: %s BASE.dtb OVERLAY.dtbo OUT.dtb\n", argv[0]);
		return 2;
	}
	base = slurp(argv[1], &base_len);
	ovl = slurp(argv[2], &ovl_len);
	if (fdt_check_header(base) || fdt_check_header(ovl)) {
		fprintf(stderr, "bad FDT header\n");
		return 1;
	}

	/*
	 * fdt_shrink_to_minimum(): end of the strings block + 5 reserve-map
	 * entries + extrasize. U-Boot then rounds up to a page; that slack is
	 * left out here, so this is the worst case.
	 */
	size = fdt_off_dt_strings(base) + fdt_size_dt_strings(base) +
	       5 * sizeof(struct fdt_reserve_entry) + PXE_OVERLAY_HEADROOM;
	fdt = malloc(size);
	err = fdt ? fdt_open_into(base, fdt, size) : -FDT_ERR_NOSPACE;
	if (!err)
		err = fdt_overlay_apply(fdt, ovl);
	if (err) {
		fprintf(stderr, "fdt_overlay_apply: %s\n", fdt_strerror(err));
		return 1;
	}

	fdt_pack(fdt);
	printf("headroom used: %d of %d bytes\n",
	       (int)fdt_totalsize(fdt) - (int)fdt_totalsize(base), PXE_OVERLAY_HEADROOM);

	out = fopen(argv[3], "wb");
	if (!out || fwrite(fdt, 1, fdt_totalsize(fdt), out) != fdt_totalsize(fdt) ||
	    fclose(out)) {
		fprintf(stderr, "cannot write %s\n", argv[3]);
		return 1;
	}
	return 0;
}
