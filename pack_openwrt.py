#!/usr/bin/env python3
"""Build a compact WMA302 image_2 TPIMG for the secondary U-Boot recovery UI.

Format reference: HeRockOne/TP-Link-WTA301-OpenWrt @
156a1ce4cf62d48093225bf623447136bb174608, docs/M08-BOOT-CHAIN.md,
deliver/RELEASE-README.md, tools/mk_op_pack.py, tools/mk_web_img.py, and
patches/uboot/files/{include/failsafe,board/qca/arm/common}/tplink_tpimg.{h,c}.

Use the normal kernel FIT and raw SquashFS from the same OpenWrt build. The
checks cover the container structure and FIT hashes. The builder knows whether
an initramfs was compiled into the kernel itself.
"""

import argparse
import hashlib
import struct
import sys
import zlib
from pathlib import Path


ERASE_SIZE = HEADER_SIZE = 0x20000
KERNEL_DEFAULT, KERNEL_MAX = 0x480000, 0x740000
ROOTFS_MIN, ROOTFS_DEFAULT, ROOTFS_MAX = 0xB00000, 0xBC0000, 0xC00000
TPIMG_MAGIC = bytes.fromhex("0000010055aa9dd1")
HIGH_SLOT_GEOMETRY = {
    0x48: 0x04700000,  # Secondary U-Boot offset
    0x4C: 0x00040000,  # Secondary U-Boot slot size
    0x50: 0x04800000,  # TP header offset
    0x54: HEADER_SIZE,
    0x58: 0x04880000,  # Kernel NAND offset
    0x60: 0x04FC0000,  # Rootfs NAND offset
}
KERNEL_LENGTH_FIELD = 0x5C
ROOTFS_VERIFY_FIELD = 0x64
UBOOT_MD5_FIELD = 0x90
PAYLOAD_MD5_FIELD = 0xA0

# Public stock prefix from patches/tphdr/tphdr-head.hex at the revision above.
# The reference packer zero-fills the rest of the 0x20000-byte header.
STOCK_PREFIX = bytes.fromhex("""
    0000010055aa9dd1a8c88331c969fbbf
    bcf0d43270c7aa554108000041080000
    000000000000000900000000003c0000
    00400000000200000048000000020000
    00500000002000000470000000040000
    04800000000200000488000000400000
    04fc000000c0000006a0000001600000
    00000000000000000000000000000000
    00000000000000000000000000000000
    94867ec5c85a92567405516651935691
    bbcba1b2b423bb222f21d14f9e27f9b7
    60b24c2b2e736e27202a4ae4d21a68b6
    57544133303156310000000000000001
    4e4b1bb2c116d62ef2d49605710d8465
    00000000000000000000000000000000
    00000000000000000000000000000000
    00000000000000000000000000000000
    00000000000000000000000000000000
""")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_bounded(path, limit, label):
    require(path.is_file(), f"{label} must be a regular file: {path}")
    with path.open("rb") as source:
        data = source.read(limit + 1)
    require(0 < len(data) <= limit, f"{label} must be 1..{limit:#x} bytes: {path}")
    return data


def check_region_length(value, minimum, maximum, option):
    require(minimum <= value <= maximum and value % ERASE_SIZE == 0,
            f"{option} must be {ERASE_SIZE:#x}-aligned in {minimum:#x}..{maximum:#x}")


def load_header(path):
    template = STOCK_PREFIX if path is None else read_bounded(path, HEADER_SIZE, "TP header")
    if len(template) != HEADER_SIZE and not template.startswith(TPIMG_MAGIC):
        try:
            template = bytes.fromhex(template.decode("ascii"))
        except ValueError:
            raise ValueError("TP header must be a 0x20000-byte block or 0x120-byte prefix (binary or hex)") from None
    require(len(template) in (len(STOCK_PREFIX), HEADER_SIZE),
            "TP header must have a 0x120-byte prefix or a full 0x20000-byte block")
    require(template.startswith(TPIMG_MAGIC) and template[0xC0:0xC8] == b"WTA301V1",
            "TP header lacks WTA301V1 magic or model")
    for offset, expected in HIGH_SLOT_GEOMETRY.items():
        value, = struct.unpack_from(">I", template, offset)
        require(value == expected,
                f"TP header image_2 geometry at {offset:#x}: expected {expected:#x}, got {value:#x}")
    return bytearray(template.ljust(HEADER_SIZE, b"\0"))


def fdt_nodes(blob, label):
    """Read the FDT v17 format emitted by the OpenWrt build's dtc/mkimage."""
    require(len(blob) >= 40, f"{label}: truncated FDT header")
    (magic, size, cursor, strings, reserve, version, compatible, _,
     strings_size, struct_size) = struct.unpack_from(">10I", blob)
    end = cursor + struct_size
    strings_end = strings + strings_size
    require(magic == 0xD00DFEED and size == len(blob) and version == 17 and compatible <= version,
            f"{label}: invalid FDT magic, version or totalsize")
    require(40 <= reserve <= cursor - 16 and reserve % 8 == 0 and
            cursor % 4 == 0 and struct_size % 4 == 0 and
            cursor < end <= strings <= strings_end <= size,
            f"{label}: invalid FDT block bounds")
    for pos in range(reserve, cursor - 15, 16):
        if blob[pos:pos + 16] == b"\0" * 16:
            break
    else:
        raise ValueError(f"{label}: no memory reserve map terminator")

    path = ()
    nodes = {}
    while cursor < end:
        token, = struct.unpack_from(">I", blob, cursor)
        cursor += 4
        if token == 1:  # FDT_BEGIN_NODE
            stop = blob.find(b"\0", cursor, min(end, cursor + 256))
            require(stop >= cursor, f"{label}: unterminated or oversized node name")
            name = blob[cursor:stop]
            require((bool(name) and b"/" not in name) if path else (not nodes and not name),
                    f"{label}: invalid node name or duplicate root")
            path += (name,)
            require(len(path) <= 64 and len(nodes) < 8192 and path not in nodes,
                    f"{label}: duplicate node or FDT tree limit exceeded")
            nodes[path] = {}
            cursor = (stop + 4) & ~3
        elif token == 2:  # FDT_END_NODE
            require(path, f"{label}: unexpected end of node")
            path = path[:-1]
        elif token == 3:  # FDT_PROP
            require(path and cursor + 8 <= end, f"{label}: truncated property header")
            length, name_offset = struct.unpack_from(">II", blob, cursor)
            cursor += 8
            start = strings + name_offset
            stop = blob.find(b"\0", start, min(strings_end, start + 256))
            require(start < stop and cursor + length <= end,
                    f"{label}: invalid property bounds")
            name = blob[start:stop]
            require(name not in nodes[path], f"{label}: duplicate property {name!r}")
            nodes[path][name] = blob[cursor:cursor + length]
            cursor = (cursor + length + 3) & ~3
        elif token == 9:  # FDT_END
            require(nodes and not path and cursor == end, f"{label}: unexpected FDT end")
            return nodes
        elif token != 4:  # FDT_NOP
            raise ValueError(f"{label}: unknown FDT token {token:#x}")
    raise ValueError(f"{label}: missing FDT end")


def fdt_strings(value, label):
    require(len(value) <= 4096 and value.endswith(b"\0"), f"FIT: missing or malformed {label}")
    parts = value[:-1].split(b"\0")
    require(all(parts), f"FIT: empty string in {label}")
    return parts


def fit_digest(algorithm, data):
    if algorithm == b"crc32\0":
        return struct.pack(">I", zlib.crc32(data))
    if algorithm == b"sha1\0":
        return hashlib.sha1(data, usedforsecurity=False).digest()
    if algorithm == b"sha256\0":
        return hashlib.sha256(data).digest()
    raise ValueError("FIT: expected a CRC32, SHA-1 or SHA-256 image hash")


def validate_fit(blob):
    nodes = fdt_nodes(blob, "kernel FIT")
    images = (b"", b"images")
    configs = (b"", b"configurations")
    default = fdt_strings(nodes.get(configs, {}).get(b"default", b""), "default configuration")
    require(len(default) == 1 and configs + (default[0],) in nodes,
            "FIT: default configuration is missing")
    config = nodes[configs + (default[0],)]
    require(all(b"ramdisk" not in props for node, props in nodes.items() if node[:2] == configs),
            "FIT: ramdisk configuration in normal kernel input")

    image_nodes = {node[2]: props for node, props in nodes.items()
                   if len(node) == 3 and node[:2] == images}
    for name, props in image_nodes.items():
        require(props.get(b"type") != b"ramdisk\0", "FIT: ramdisk image in normal kernel input")
        data = props.get(b"data")
        require(data and not {b"data-position", b"data-offset", b"data-size"}.intersection(props),
                f"FIT: expected inline data for {name!r}")

    hashes = set()
    computed = {}
    for node, props in nodes.items():
        if len(node) == 4 and node[:2] == images and node[3].startswith(b"hash"):
            name = node[2]
            algorithm = props.get(b"algo", b"")
            require(len(algorithm) <= 7, "FIT: invalid image hash algorithm name")
            key = (name, algorithm)
            if key not in computed:
                computed[key] = fit_digest(algorithm, image_nodes[name][b"data"])
            require(computed[key] == props.get(b"value"), f"FIT: hash mismatch for {name!r}/{node[3]!r}")
            hashes.add(name)
    require(image_nodes and hashes == image_nodes.keys(), "FIT: each image requires an integrity hash")

    for field, image_type in ((b"kernel", b"kernel\0"), (b"fdt", b"flat_dt\0")):
        names = fdt_strings(config.get(field, b""), f"default {field.decode()} reference")
        require(len(names) == 1 and names[0] in image_nodes,
                f"FIT: expected a single default {field.decode()} image")
        image = image_nodes[names[0]]
        require(image.get(b"type") == image_type, f"FIT: invalid {field.decode()} image type")
        if field == b"kernel":
            require(image.get(b"arch") == b"arm64\0" and image.get(b"os") == b"linux\0",
                    "FIT: expected an arm64 Linux kernel")
        else:
            require(image.get(b"compression") == b"none\0", "FIT: expected an uncompressed DTB")
            dtb = fdt_nodes(image[b"data"], "FIT board DTB")
            compatibles = fdt_strings(dtb[(b"",)].get(b"compatible", b""), "DTB compatible list")
            require(b"tplink,wma302" in compatibles and b"qcom,ipq5018" in compatibles,
                    "FIT: default DTB must describe the TP-Link WMA302 (IPQ5018)")
            chosen = dtb.get((b"", b"chosen"), {})
            bootargs = b" ".join(chosen.get(key, b"").rstrip(b"\0")
                                 for key in (b"bootargs", b"bootargs-append"))
            require(not {b"linux,initrd-start", b"linux,initrd-end"}.intersection(chosen) and
                    not any(arg.startswith(b"rdinit=") for arg in bootargs.split()),
                    "FIT: default DTB contains RAM-boot initrd settings")
    return default[0].decode("ascii")


def validate_squashfs(blob):
    require(len(blob) >= 96 and blob.startswith(b"hsqs"),
            "rootfs: expected a raw little-endian SquashFS superblock")
    (_, inodes, _, block_size, _, compression, block_log, _, ids, major, minor,
     _, used, id_table, _, inode_table, dir_table, _, _) = struct.unpack_from("<5I6H8Q", blob)
    require((major, minor) == (4, 0) and 1 <= compression <= 6 and
            12 <= block_log <= 20 and block_size == 1 << block_log and inodes and ids,
            "rootfs: invalid SquashFS v4.0 superblock")
    require(96 <= inode_table < dir_table <= id_table < used <= len(blob),
            "rootfs: SquashFS metadata offsets or bytes_used exceed the input bounds")
    require(not blob[used:].lstrip(b"\0").rstrip(b"\xff"),
            "rootfs: unexpected data after SquashFS bytes_used")
    return used


def write_new(path, parts):
    # Open exclusively so an output path cannot overwrite an input or prior image.
    output = path.open("xb")
    try:
        with output:
            for part in parts:
                output.write(part)
    except (OSError, KeyboardInterrupt):
        path.unlink(missing_ok=True)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--kernel", type=Path, required=True, help="normal non-initramfs OpenWrt kernel FIT")
    parser.add_argument("--rootfs", type=Path, required=True, help="raw SquashFS from the same build")
    parser.add_argument("--output", type=Path, required=True, help="new compact TPIMG output file")
    parser.add_argument("--header-template", type=Path,
                        help="image_2 binary header or 0x120-byte prefix (binary or hex, default: stock template)")
    parser.add_argument("--uboot-slot", type=Path,
                        help="optional 0x40000-byte secondary U-Boot slot for the header MD5 only")
    parser.add_argument("--kernel-length", type=lambda n: int(n, 0), default=KERNEL_DEFAULT,
                        help="padded kernel region length (default: 0x480000, maximum: 0x740000)")
    parser.add_argument("--rootfs-length", type=lambda n: int(n, 0), default=ROOTFS_DEFAULT,
                        help="padded and verified rootfs length (default: 0xbc0000, range: 0xb00000..0xc00000)")
    args = parser.parse_args(argv)
    try:
        check_region_length(args.kernel_length, ERASE_SIZE, KERNEL_MAX, "--kernel-length")
        check_region_length(args.rootfs_length, ROOTFS_MIN, ROOTFS_MAX, "--rootfs-length")
        header = load_header(args.header_template)
        kernel = read_bounded(args.kernel, args.kernel_length, "kernel FIT")
        config = validate_fit(kernel)
        rootfs = read_bounded(args.rootfs, args.rootfs_length, "rootfs")
        used = validate_squashfs(rootfs)
        kernel = kernel.ljust(args.kernel_length, b"\xff")
        rootfs = rootfs.ljust(args.rootfs_length, b"\xff")

        struct.pack_into(">I", header, KERNEL_LENGTH_FIELD, len(kernel))
        struct.pack_into(">I", header, ROOTFS_VERIFY_FIELD, len(rootfs))
        if args.uboot_slot is not None:
            slot_size = HIGH_SLOT_GEOMETRY[0x4C]
            slot = read_bounded(args.uboot_slot, slot_size, "U-Boot slot")
            require(len(slot) == slot_size, f"U-Boot slot must be exactly {slot_size:#x} bytes")
            header[UBOOT_MD5_FIELD:UBOOT_MD5_FIELD + 16] = hashlib.md5(slot, usedforsecurity=False).digest()
        payload_md5 = hashlib.md5(kernel, usedforsecurity=False)
        payload_md5.update(rootfs)
        header[PAYLOAD_MD5_FIELD:PAYLOAD_MD5_FIELD + 16] = payload_md5.digest()
        parts = (header, kernel, rootfs)
        package_sha256 = hashlib.sha256()
        for part in parts:
            package_sha256.update(part)
        write_new(args.output, parts)
    except (OSError, ValueError) as exc:
        print(f"{parser.prog}: {exc}", file=sys.stderr)
        return 1

    print(f"{args.output} ({sum(map(len, parts)):#x} bytes, image_2)")
    print(f"  TPIMG header @ 0x0, length {HEADER_SIZE:#x}")
    print(f"  kernel FIT   @ {HEADER_SIZE:#x}, length {len(kernel):#x}, default {config}")
    print(f"  SquashFS     @ {HEADER_SIZE + len(kernel):#x}, length {len(rootfs):#x}, bytes_used {used:#x}")
    print(f"  payload MD5 {payload_md5.hexdigest()} | package SHA-256 {package_sha256.hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
