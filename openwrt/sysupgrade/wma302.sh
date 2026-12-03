# SPDX-License-Identifier: GPL-2.0-or-later

wma302_hex() {
    dd if="$1" bs=1 skip="$2" count="$3" 2>/dev/null | hexdump -v -e '1/1 "%02x"'
}

wma302_digest() {
    md5sum "$@" | cut -d ' ' -f 1
}

wma302_read_exact() {
    dd if="$1" of="$2" bs=131072 count="$3" 2>/dev/null &&
        [ "$(wc -c < "$2")" -eq "$((131072 * $3))" ]
}

wma302_mtd() {
    local index offset
    index=$(find_mtd_index "$1")
    case "$index" in ''|*[!0-9]*) echo "Missing NAND partition $1" >&2; return 1 ;; esac
    read -r offset < "/sys/class/mtd/mtd$index/offset" || return 1
    [ "$offset" = "$(( $2 ))" ] || { echo "Unexpected NAND offset for $1" >&2; return 1; }
    /usr/sbin/wma302-mtd-check "/dev/mtd$index" "$3" "$4" || return 1
    printf '/dev/mtd%s\n' "$index"
}

wma302_validate_payload() {
    local image="$1" work="$2" header payload_size payload_digest payload_sha256
    payload_size=$(set -o pipefail; fwtool -q -T -i "$work/metadata" "$image" | wc -c) || return 1
    [ "$payload_size" -eq 17170432 ] || return 1
    [ "$(jsonfilter -i "$work/metadata" -e '@.wma302_upgrade')" = 'tpimg-a-1' ] || return 1
    [ "$(jsonfilter -i "$work/metadata" -e '@.supported_devices[0]')" = 'tplink,wma302' ] || return 1
    header=$(wma302_hex "$image" 72 32)
    [ "$header" = '04700000000400000480000000020000048800000048000004fc000000bc0000' ] || return 1
    [ "$(wma302_hex "$image" 0 8)" = '0000010055aa9dd1' ] || return 1
    [ "$(wma302_hex "$image" 192 8)" = '5754413330315631' ] || return 1
    [ "$(wma302_hex "$image" 131072 4)" = 'd00dfeed' ] || return 1
    [ "$(wma302_hex "$image" 4849664 4)" = '68737173' ] || return 1
    payload_sha256=$(set -o pipefail; dd if="$image" bs=131072 count=131 2>/dev/null | sha256sum) || return 1
    [ "${payload_sha256%% *}" = "$(jsonfilter -i "$work/metadata" -e '@.wma302_payload_sha256')" ] || return 1
    payload_digest=$(set -o pipefail; dd if="$image" bs=131072 skip=1 count=130 2>/dev/null | wma302_digest) || return 1
    [ "$payload_digest" = "$(wma302_hex "$image" 160 16)" ]
}

wma302_upgrade_work() (
    local image="$1" phase="$2" work flag header kernel rootfs boot alt_header alt_boot
    work=$(mktemp -d /tmp/wma302-upgrade.XXXXXXXX) || return 1
    trap 'rm -rf "$work"' EXIT
    wma302_validate_payload "$image" "$work" || { echo 'Invalid WMA302 A-slot upgrade image' >&2; return 1; }

    flag=$(wma302_mtd boot-flag 0x04000000 0x20000 r) || return 1
    [ "$(wma302_hex "$flag" 0 8)" = '55aa424600000002' ] || {
        echo 'Select A (image_2) in web recovery before performing a LuCI upgrade.' >&2
        return 1
    }
    header=$(wma302_mtd slot-high-header 0x04800000 0x20000 w) || return 1
    kernel=$(wma302_mtd slot-high-kernel 0x04880000 0x480000 w) || return 1
    rootfs=$(wma302_mtd slot-high-rootfs-upgrade 0x04fc0000 0xbc0000 w) || return 1
    boot=$(wma302_mtd slot-high-boot 0x04700000 0x40000 r) || return 1
    alt_header=$(wma302_mtd slot-low-header 0x00800000 0x20000 r) || return 1
    alt_boot=$(wma302_mtd slot-low-boot 0x00700000 0x40000 r) || return 1

    wma302_check_boot "$header" "$boot" "$work/header" '0470000000040000048000000002000004880000' '04fc0000' || return 1
    wma302_check_boot "$alt_header" "$alt_boot" "$work/backup-header" '0070000000040000008000000002000000880000' '00fc0000' || return 1
    [ "$phase" = write ] || return 0
    [ "$(rootfs_type)" = tmpfs ] || { echo 'WMA302 writes require the sysupgrade RAM filesystem.' >&2; return 1; }

    # Preserve the live slot header and both U-Boot copies. Change only system lengths and digest.
    dd if="$image" of="$work/header" bs=1 skip=92 seek=92 count=4 conv=notrunc 2>/dev/null || return 1
    dd if="$image" of="$work/header" bs=1 skip=100 seek=100 count=4 conv=notrunc 2>/dev/null || return 1
    dd if="$image" of="$work/header" bs=1 skip=160 seek=160 count=16 conv=notrunc 2>/dev/null || return 1
    # Stage one component at a time to keep room in RAM for both wireless drivers.
    dd if="$image" of="$work/component" bs=131072 skip=1 count=36 2>/dev/null || return 1
    [ "$(wc -c < "$work/component")" -eq 4718592 ] || return 1
    wma302_write_and_verify "$work/component" "$kernel" || return 1
    dd if="$image" of="$work/component" bs=131072 skip=37 count=94 2>/dev/null || return 1
    [ "$(wc -c < "$work/component")" -eq 12320768 ] || return 1
    wma302_write_and_verify "$work/component" "$rootfs" || return 1
    wma302_write_and_verify "$work/header" "$header" || return 1
    sync
)

wma302_check_boot() {
    local header="$1" boot="$2" output="$3" addresses="$4" rootfs_offset="$5" digest
    wma302_read_exact "$header" "$output" 1 || return 1
    if [ "$(wma302_hex "$output" 0 8)" != '0000010055aa9dd1' ] ||
        [ "$(wma302_hex "$output" 72 20)" != "$addresses" ] ||
        [ "$(wma302_hex "$output" 96 4)" != "$rootfs_offset" ]; then
        echo "Unexpected live TPIMG header geometry on $header" >&2
        return 1
    fi
    wma302_read_exact "$boot" "$output.uboot" 2 || return 1
    digest=$(wma302_digest "$output.uboot")
    [ "$digest" = "$(wma302_hex "$output" 144 16)" ] &&
        [ "$(wma302_hex "$output.uboot" 0 8)" != 'ffffffffffffffff' ] || {
        echo "Invalid U-Boot checksum or empty U-Boot area on $boot" >&2
        return 1
    }
    rm -f "$output.uboot"
}

wma302_write_and_verify() {
    mtd write "$1" "$2" || return 1
    cmp -s "$1" "$2" || {
        echo "Read-back verification failed on $2" >&2
        return 1
    }
}
