#!/usr/bin/env python3
"""Build an A-slot UART pinmux test package from an existing WMA302 TPIMG."""

import argparse
import hashlib
import struct
import sys
from pathlib import Path

from pack_openwrt import (
    HEADER_SIZE, HIGH_SLOT_GEOMETRY, KERNEL_LENGTH_FIELD, KERNEL_MAX,
    PAYLOAD_MD5_FIELD, ROOTFS_MAX, ROOTFS_VERIFY_FIELD, TPIMG_MAGIC,
    fdt_nodes, fdt_strings, fit_digest, read_bounded, require,
    validate_fit, validate_squashfs, write_new,
)

PINCTRL = (b"", b"soc@0", b"pinctrl@1000000", b"uart0-state")
RESET_KEY = (b"", b"keys", b"reset-button")


def rewrite_properties(blob, replacements, additions=None, *, children=None, deletions=()):
    """Edit properties and optionally append leaf nodes to an existing FDT."""
    additions = {} if additions is None else additions
    children = {} if children is None else children
    deletions = set(deletions)
    header = list(struct.unpack_from(">10I", blob))
    _, _, start, strings_offset, _, _, _, _, strings_size, structure_size = header
    stop = start + structure_size
    strings = blob[strings_offset:strings_offset + strings_size]
    cursor = start
    path = ()
    structure = bytearray()
    seen = set()
    seen_children = set()

    def property_bytes(value, name_offset):
        return (struct.pack(">III", 3, len(value), name_offset)
                + value + b"\0" * (-len(value) % 4))

    while cursor < stop:
        token_start = cursor
        token, = struct.unpack_from(">I", blob, cursor)
        cursor += 4
        if token == 1:  # FDT_BEGIN_NODE
            name_end = blob.index(b"\0", cursor, stop)
            path += (blob[cursor:name_end],)
            cursor = (name_end + 4) & ~3
        elif token == 2:  # FDT_END_NODE
            for name, value in additions.get(path, {}).items():
                name_offset = strings.find(name + b"\0")
                require(name_offset >= 0, f"Missing DTB string {name!r}")
                structure.extend(property_bytes(value, name_offset))
                seen.add((path, name))
            for name, props in children.get(path, {}).items():
                node_name = name + b"\0"
                structure.extend(struct.pack(">I", 1) + node_name + b"\0" * (-len(node_name) % 4))
                for prop, value in props.items():
                    name_offset = strings.find(prop + b"\0")
                    require(name_offset >= 0, f"Missing DTB string {prop!r}")
                    structure.extend(property_bytes(value, name_offset))
                structure.extend(struct.pack(">I", 2))
                seen_children.add((path, name))
            path = path[:-1]
        elif token == 3:  # FDT_PROP
            length, name_offset = struct.unpack_from(">II", blob, cursor)
            name = strings[name_offset:strings.index(b"\0", name_offset)]
            cursor = (cursor + 8 + length + 3) & ~3
            if (path, name) in deletions:
                seen.add((path, name))
                continue
            if (path, name) in replacements:
                structure.extend(property_bytes(replacements[path, name], name_offset))
                seen.add((path, name))
                continue
        else:
            require(token in (4, 9), f"Unexpected FDT token {token}")
        structure.extend(blob[token_start:cursor])

    expected = set(replacements) | deletions | {(node, name) for node, props in additions.items() for name in props}
    require(seen == expected, "Expected FDT properties were not all found")
    expected_children = {(parent, child) for parent, nodes in children.items() for child in nodes}
    require(seen_children == expected_children, "Expected FDT parent nodes were not all found")
    delta = len(structure) - structure_size
    header[1] += delta  # totalsize
    header[3] += delta  # off_dt_strings
    header[9] = len(structure)
    return struct.pack(">10I", *header) + blob[40:start] + structure + blob[stop:]


def patch_board_dtb(dtb):
    before = fdt_nodes(dtb, "original WMA302 DTB")
    require(before.get(PINCTRL, {}).get(b"pins") == b"gpio28\0gpio29\0"
            and before[PINCTRL].get(b"function") == b"blsp0_uart1\0",
            "Unexpected WMA302 UART pinmux")
    reset_gpio = before.get(RESET_KEY, {}).get(b"gpios", b"")
    require(reset_gpio[4:8] == struct.pack(">I", 20)
            and b"status" not in before[RESET_KEY], "Unexpected reset key definition")
    uart_ref = before[(b"", b"soc@0", b"serial@78af000")][b"pinctrl-0"]
    require(uart_ref == before[PINCTRL].get(b"phandle"), "UART pin state is not referenced")

    # On this sample, working U-Boot uses the GPIO20/21 BLSP0 UART group.
    replacements = {(PINCTRL, b"pins"): b"gpio20\0gpio21\0",
                    (PINCTRL, b"function"): b"blsp0_uart0\0"}
    result = rewrite_properties(dtb, replacements, {RESET_KEY: {b"status": b"disabled\0"}})
    for (path, name), value in replacements.items():
        before[path][name] = value
    before[RESET_KEY][b"status"] = b"disabled\0"
    require(fdt_nodes(result, "modified WMA302 DTB") == before, "Unexpected DTB change")
    return result


def build_package(image, transform_dtb=patch_board_dtb):
    header = bytearray(image[:HEADER_SIZE])
    require(header.startswith(TPIMG_MAGIC) and header[0xc0:0xc8] == b"WTA301V1"
            and all(struct.unpack_from(">I", header, offset)[0] == value
                    for offset, value in HIGH_SLOT_GEOMETRY.items()), "Expected WMA302 image_2 TPIMG")
    kernel_length, = struct.unpack_from(">I", header, KERNEL_LENGTH_FIELD)
    rootfs_length, = struct.unpack_from(">I", header, ROOTFS_VERIFY_FIELD)
    require(HEADER_SIZE + kernel_length + rootfs_length == len(image), "Invalid TPIMG region sizes")
    payload = image[HEADER_SIZE:]
    require(hashlib.md5(payload, usedforsecurity=False).digest() == header[PAYLOAD_MD5_FIELD:PAYLOAD_MD5_FIELD + 16],
            "Input TPIMG payload checksum mismatch")
    fit_size, = struct.unpack_from(">I", payload, 4)
    require(40 <= fit_size <= kernel_length and not payload[fit_size:kernel_length].strip(b"\xff"),
            "Invalid FIT length or kernel padding")
    fit, rootfs = payload[:fit_size], payload[kernel_length:]
    validate_squashfs(rootfs)
    patched_fit = replace_fit_dtb(fit, transform_dtb)
    require(len(patched_fit) <= kernel_length, "Modified FIT exceeds kernel region")
    kernel = patched_fit.ljust(kernel_length, b"\xff")
    digest = hashlib.md5(kernel, usedforsecurity=False)
    digest.update(rootfs)
    header[PAYLOAD_MD5_FIELD:PAYLOAD_MD5_FIELD + 16] = digest.digest()
    return bytes(header) + kernel + rootfs


def replace_fit_dtb(fit, transform_dtb):
    config = validate_fit(fit).encode("ascii")
    before = fdt_nodes(fit, "original FIT")
    fdt_name, = fdt_strings(before[(b"", b"configurations", config)][b"fdt"], "FIT FDT reference")
    fdt_path = (b"", b"images", fdt_name)
    dtb = transform_dtb(before[fdt_path][b"data"])
    replacements = {(fdt_path, b"data"): dtb}
    for node, properties in before.items():
        if len(node) == 4 and node[:3] == fdt_path and node[3].startswith(b"hash"):
            replacements[node, b"value"] = fit_digest(properties[b"algo"], dtb)
    patched_fit = rewrite_properties(fit, replacements)
    require(validate_fit(patched_fit).encode("ascii") == config, "Unexpected FIT default configuration")
    for (path, name), value in replacements.items():
        before[path][name] = value
    require(fdt_nodes(patched_fit, "modified FIT") == before, "Unexpected FIT change")
    return patched_fit


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        image = read_bounded(args.source, HEADER_SIZE + KERNEL_MAX + ROOTFS_MAX, "WMA302 TPIMG")
        patched = build_package(image)
        write_new(args.output, (patched,))
    except (OSError, ValueError, KeyError, struct.error) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(f"{args.output} ({len(patched):,} bytes)")
    print(f"SHA-256 {hashlib.sha256(patched).hexdigest()}")


if __name__ == "__main__":
    sys.exit(main())
