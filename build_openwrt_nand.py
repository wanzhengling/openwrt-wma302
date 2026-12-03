"""Build a board-specific WMA302 raw NAND image that boots OpenWrt from image_2."""

import argparse
import hashlib
import lzma
import struct
from pathlib import Path

from build_recovery_nand import (
    HEADER, PAGE_SIZE, RAW_PAGE_SIZE, build as replace_uboot, checked_pages,
    decode_slot, raw_offset, raw_pages, validate_slot,
)
from pack_openwrt import (
    HEADER_SIZE, HIGH_SLOT_GEOMETRY, KERNEL_DEFAULT, KERNEL_LENGTH_FIELD,
    PAYLOAD_MD5_FIELD, ROOTFS_MAX, ROOTFS_VERIFY_FIELD, UBOOT_MD5_FIELD,
    fdt_nodes, read_bounded, require, validate_fit, validate_squashfs, write_new,
)
from pack_uart_rx_test import replace_fit_dtb, rewrite_properties
from qpic_ecc import decode_page, encode_page

KERNEL = HIGH_SLOT_GEOMETRY[0x58]
ROOTFS = HIGH_SLOT_GEOMETRY[0x60]
STOCK_KERNEL_LENGTH = 0x400000
LOW_HEADER = 0x00800000
OVERLAY_START = 0x05C00000
OVERLAY_SIZE = 0x00E00000
OVERLAY_PART = b"partition@5c00000"
OVERLAY_LABEL = b"wma302-overlay\0"
CHOSEN = (b"", b"chosen")
BOOTARGS_APPEND = b"bootargs-append"


def validate_autoboot_slot(slot):
    plain = validate_slot(slot)
    require(b"\0bootcmd=tplboot\0" in plain,
            "OpenWrt requires a default bootcmd of tplboot; check the stage-2 binary")
    direct_boot = b"WMA302: booting selected system slot automatically" in plain
    if direct_boot:
        require(b"WMA302: both system slots failed; opening web recovery" in plain,
                "Stage-2 U-Boot lacks its system boot failure handler")
    else:
        require(b"tplboot; httpd start\0" in plain,
                "Stage-2 U-Boot lacks fallback to web recovery when tplboot returns")
    require(b"Recovery window ended after" not in plain,
            "Stage-2 U-Boot contains the timed recovery window before autoboot")


def validate_stock_fallback(base):
    header = decode_slot(checked_pages(base, LOW_HEADER, PAGE_SIZE))
    require(header[:8] == bytes.fromhex("0000010055aa9dd1") and
            header[0xC0:0xC8] == b"WTA301V1", "Invalid stock image_1 header")
    require(struct.unpack_from(">8I", header, 0x48) == (
        0x00700000, 0x40000, LOW_HEADER, HEADER_SIZE,
        0x00880000, STOCK_KERNEL_LENGTH, 0x00FC0000, ROOTFS_MAX,
    ), "Invalid stock image_1 geometry")
    slot = decode_slot(checked_pages(base, 0x00700000, 0x40000))
    require(hashlib.md5(slot).digest() == header[UBOOT_MD5_FIELD:UBOOT_MD5_FIELD + 16],
            "Stock image_1 U-Boot digest mismatch")
    digest = hashlib.md5()
    for offset, length in ((0x00880000, STOCK_KERNEL_LENGTH), (0x00FC0000, ROOTFS_MAX)):
        digest.update(decode_slot(checked_pages(base, offset, length)))
    require(digest.digest() == header[PAYLOAD_MD5_FIELD:PAYLOAD_MD5_FIELD + 16],
            "Stock image_1 OS digest mismatch")


def add_overlay_partition(dtb):
    nodes = fdt_nodes(dtb, "original WMA302 DTB")
    require(nodes[(b"",)].get(b"model") == b"TP-Link WMA302\0", "Expected WMA302 DTB")
    [rootfs] = [path for path, props in nodes.items()
                if path[-1] == b"partition@4fc0000" and props.get(b"label") == b"rootfs\0"]
    partitions = rootfs[:-1]
    require(nodes[partitions].get(b"compatible") == b"fixed-partitions\0",
            "Expected fixed NAND partitions")
    require(partitions + (OVERLAY_PART,) not in nodes, "Overlay partition already exists")
    for path, props in nodes.items():
        if path[:-1] != partitions:
            continue
        start, size = struct.unpack(">II", props[b"reg"])
        require(start + size <= OVERLAY_START or start >= OVERLAY_START + OVERLAY_SIZE,
                f"Existing partition overlaps the overlay: {path[-1]!r}")
    before = nodes[CHOSEN][BOOTARGS_APPEND]
    require(before.endswith(b"\0") and b"fstools_overlay_name=" not in before,
            "Unexpected DTS boot arguments")
    bootargs = before[:-1] + b" fstools_overlay_name=" + OVERLAY_LABEL
    props = {b"label": OVERLAY_LABEL, b"reg": struct.pack(">II", OVERLAY_START, OVERLAY_SIZE)}
    result = rewrite_properties(dtb, {(CHOSEN, BOOTARGS_APPEND): bootargs},
                                children={partitions: {OVERLAY_PART: props}})
    nodes[CHOSEN][BOOTARGS_APPEND] = bootargs
    nodes[partitions + (OVERLAY_PART,)] = props
    require(fdt_nodes(result, "WMA302 overlay DTB") == nodes, "Unexpected DTS changes")
    return result


def erase_empty_overlay(output):
    # Accept only erased pages or BCH4-programmed FF pages from the sample.
    # An unexpected byte (including a bad-block marker) aborts the build.
    erased = b"\xff" * RAW_PAGE_SIZE
    encoded = encode_page(b"\xff" * PAGE_SIZE)
    start = raw_offset(OVERLAY_START)
    stop = raw_offset(OVERLAY_START + OVERLAY_SIZE)
    for pos in range(start, stop, RAW_PAGE_SIZE):
        require(output[pos:pos + RAW_PAGE_SIZE] in (erased, encoded),
                f"Refusing to clear nonblank or marked NAND page at raw offset {pos:#x}")
    output[start:stop] = b"\xff" * (stop - start)


def replace_region(output, address, data, *, fresh_oob=False):
    require(len(data) % PAGE_SIZE == 0, "NAND write is not page aligned")
    for offset in range(0, len(data), PAGE_SIZE):
        old, = raw_pages(output, address + offset, PAGE_SIZE)
        page = data[offset:offset + PAGE_SIZE]
        new = encode_page(page) if fresh_oob else encode_page(page, template=old)
        start = raw_offset(address + offset)
        output[start:start + RAW_PAGE_SIZE] = new
    pages = checked_pages(output, address, len(data))
    require(decode_slot(pages) == data, f"NAND readback differs at {address:#x}")


def build(base, slot, kernel, rootfs, *, rootfs_verify_length=ROOTFS_MAX,
          persistent_overlay=False):
    validate_autoboot_slot(slot)
    require(rootfs_verify_length in (0xBC0000, ROOTFS_MAX),
            "Unexpected image_2 rootfs verification length")
    if persistent_overlay:
        kernel = replace_fit_dtb(kernel, add_overlay_partition)
    require(0 < len(kernel) <= KERNEL_DEFAULT and 0 < len(rootfs) <= rootfs_verify_length,
            "OpenWrt components exceed their NAND regions")
    config = validate_fit(kernel)
    used = validate_squashfs(rootfs)
    output, _ = replace_uboot(base, slot)
    validate_stock_fallback(base)
    if persistent_overlay:
        erase_empty_overlay(output)
    header = bytearray(decode_slot(checked_pages(output, HEADER, PAGE_SIZE)))
    require(all(struct.unpack_from(">I", header, field)[0] == value
                for field, value in HIGH_SLOT_GEOMETRY.items()), "Invalid image_2 geometry")
    require(struct.unpack_from(">I", header, KERNEL_LENGTH_FIELD)[0] == STOCK_KERNEL_LENGTH and
            struct.unpack_from(">I", header, ROOTFS_VERIFY_FIELD)[0] == ROOTFS_MAX,
            "Backup does not use the expected stock OS region sizes")
    extension = checked_pages(base, KERNEL + STOCK_KERNEL_LENGTH, KERNEL_DEFAULT - STOCK_KERNEL_LENGTH)
    blank = (b"\xff" * PAGE_SIZE, b"\xff" * 16)
    require(all(decode_page(page) == blank for page in extension),
            "OpenWrt kernel padding would overwrite non-blank data after the stock kernel")

    kernel = kernel.ljust(KERNEL_DEFAULT, b"\xff")
    rootfs = rootfs.ljust(rootfs_verify_length, b"\xff")
    struct.pack_into(">I", header, KERNEL_LENGTH_FIELD, len(kernel))
    struct.pack_into(">I", header, ROOTFS_VERIFY_FIELD, len(rootfs))
    digest = hashlib.md5(kernel)
    digest.update(rootfs)
    header[PAYLOAD_MD5_FIELD:PAYLOAD_MD5_FIELD + 16] = digest.digest()
    replace_region(output, KERNEL, kernel, fresh_oob=True)
    replace_region(output, ROOTFS, rootfs, fresh_oob=True)
    replace_region(output, HEADER, header)
    return output, config, used


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True, help="stock raw NAND readback with OOB")
    parser.add_argument("--slot", type=Path, required=True, help="normal autoboot secondary U-Boot")
    parser.add_argument("--kernel", type=Path, required=True, help="OpenWrt FIT without initramfs")
    parser.add_argument("--rootfs", type=Path, required=True, help="OpenWrt SquashFS")
    parser.add_argument("--rootfs-verify-length", type=lambda value: int(value, 0),
                        choices=(0xBC0000, ROOTFS_MAX), default=ROOTFS_MAX,
                        help="rootfs write and TPIMG digest span, in bytes")
    parser.add_argument("--persistent-overlay", action="store_true",
                        help="place writable JFFS2 outside the TPIMG checksum span on a verified blank sample")
    parser.add_argument("--output", type=Path, required=True, help="new raw NAND programmer file")
    args = parser.parse_args()
    try:
        output, config, used = build(
            args.base.read_bytes(), args.slot.read_bytes(),
            read_bounded(args.kernel, KERNEL_DEFAULT, "kernel FIT"),
            read_bounded(args.rootfs, args.rootfs_verify_length, "SquashFS"),
            rootfs_verify_length=args.rootfs_verify_length,
            persistent_overlay=args.persistent_overlay,
        )
        write_new(args.output, (output,))
    except (OSError, ValueError, lzma.LZMAError) as error:
        parser.exit(1, f"{error}\n")
    print(f"{args.output} ({len(output)} bytes, image_2, FIT {config}, SquashFS bytes_used {used})")
    print(f"SHA-256 {hashlib.sha256(output).hexdigest()}")


if __name__ == "__main__":
    main()
