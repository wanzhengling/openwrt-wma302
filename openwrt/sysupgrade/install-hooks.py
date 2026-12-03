"""Install the WMA302 checks into an ipq50xx platform script."""
import re
import sys
from pathlib import Path


def install(path):
    source = path.read_text(encoding="utf-8")
    replacements = {
        "\nplatform_check_image() {\n": """
platform_check_image() {
	if [ "$(board_name)" = 'tplink,wma302' ]; then
		type notify_firmware_no_backup >/dev/null 2>&1 && notify_firmware_no_backup
		wma302_upgrade_work "$1" check || return 74
		return 0
	fi
""",
        'platform_do_upgrade() {\n\tcase "$(board_name)" in': '''platform_do_upgrade() {
	case "$(board_name)" in
	tplink,wma302)
		[ -z "$UPGRADE_BACKUP" ] || { echo 'WMA302 requires an upgrade without keeping settings.' >&2; exit 1; }
		wma302_upgrade_work "$1" write || { echo 'WMA302 upgrade stopped. Check the serial log and use web recovery if required.' >&2; exit 1; }
		;;''',
    }
    for before, after in replacements.items():
        if source.count(before) != 1:
            raise ValueError(f"Unexpected upstream upgrade script near {before!r}")
        source = source.replace(before, after, 1)

    ramfs_line = r"^RAMFS_COPY_BIN='([^'\n]*)'$"
    match, = re.finditer(ramfs_line, source, flags=re.MULTILINE)
    binaries = match[1].split()
    for binary in ("/usr/sbin/wma302-mtd-check", "jsonfilter", "mktemp", "sha256sum", "cmp"):
        if binary not in binaries:
            binaries.append(binary)
    source = source[:match.start(1)] + " ".join(binaries) + source[match.end(1):]
    path.write_text(source, encoding="utf-8")


if __name__ == "__main__":
    install(Path(sys.argv[1]))
