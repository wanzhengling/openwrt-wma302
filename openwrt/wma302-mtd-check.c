// SPDX-License-Identifier: GPL-2.0-or-later
#include <fcntl.h>
#include <inttypes.h>
#include <mtd/mtd-user.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	struct mtd_info_user info;
	struct stat st;
	char *tail;
	unsigned long expected;
	int fd;

	if (argc != 4 || (argv[3][0] != 'r' && argv[3][0] != 'w') || argv[3][1])
		return 2;
	expected = strtoul(argv[2], &tail, 0);
	if (*tail || !expected || expected > 128UL * 1024 * 1024)
		return 2;
	fd = open(argv[1], O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
	if (fd < 0 || fstat(fd, &st) || !S_ISCHR(st.st_mode) || ioctl(fd, MEMGETINFO, &info)) {
		fprintf(stderr, "Cannot inspect NAND partition %s\n", argv[1]);
		return 1;
	}
	if (info.type != MTD_NANDFLASH || info.size != expected ||
	    info.erasesize != 0x20000 || info.writesize != 0x800 || info.oobsize != 64 ||
	    (argv[3][0] == 'w' && !(info.flags & MTD_WRITEABLE))) {
		fprintf(stderr, "NAND geometry or permissions differ on %s\n", argv[1]);
		return 1;
	}
	for (int64_t off = 0; off < info.size; off += info.erasesize) {
		int result = ioctl(fd, MEMGETBADBLOCK, &off);
		if (result != 0) {
			fprintf(stderr, "Bad block or NAND read error on %s at 0x%" PRIx64 "\n", argv[1], (uint64_t)off);
			return 1;
		}
	}
	close(fd);
	return 0;
}
