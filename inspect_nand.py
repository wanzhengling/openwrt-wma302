"""Read board geometry from the WMA302 programmer dump."""

import argparse
import hashlib
import io
import json
import struct
import tarfile
import zlib
from pathlib import Path

PAGE_SIZE = 0x800
RAW_PAGE_SIZE = 0x840
NAND_SIZE = 0x8000000
ERASE_SIZE = 0x20000
HEADER_OFFSETS = (0x00800000, 0x04800000)
MODEL = b"WTA301V1"
PART_NAMES = ("boot", "header", "kernel", "rootfs")
# Four QPIC BCH4 codewords per page. Each skips the bad-block marker at 464.
# The final codeword also contains the page's 16 free OOB bytes.
DATA_SPANS = tuple(
    (528 * index + start, length)
    for index in range(4)
    for start, length in ((0, 464), (465, 52 if index < 3 else 36))
)


def read_logical(dump, offset, size):
    if offset < 0 or size < 0 or offset + size > NAND_SIZE:
        raise ValueError("Logical read exceeds NAND bounds")
    first_page, start = divmod(offset, PAGE_SIZE)
    end_page = (offset + size + PAGE_SIZE - 1) // PAGE_SIZE
    dump.seek(first_page * RAW_PAGE_SIZE)
    raw = dump.read((end_page - first_page) * RAW_PAGE_SIZE)
    logical = b"".join(
        raw[page + begin:page + begin + length]
        for page in range(0, len(raw), RAW_PAGE_SIZE)
        for begin, length in DATA_SPANS
    )
    return logical[start:start + size]


def fdt_properties(blob):
    (magic, size, cursor, strings, _, version, _, _, strings_size,
     structure_size) = struct.unpack_from(">10I", blob)
    if (magic != 0xd00dfeed or version != 17 or size > len(blob) or
            not 40 <= cursor < cursor + structure_size <= strings <= strings + strings_size <= size):
        raise ValueError("Invalid FIT/FDT header")
    end = cursor + structure_size
    stack = []
    nodes = {}
    while cursor + 4 <= end:
        token, = struct.unpack_from(">I", blob, cursor)
        cursor += 4
        if token == 1:
            terminator = blob.index(0, cursor, end)
            stack.append(blob[cursor:terminator].decode("ascii"))
            cursor = (terminator + 4) & ~3
            nodes["/".join(stack)] = {}
        elif token == 2:
            if not stack:
                raise ValueError("Unexpected end of FDT node")
            stack.pop()
        elif token == 3:
            if not stack or cursor + 8 > end:
                raise ValueError("Invalid FDT property header")
            length, name_offset = struct.unpack_from(">II", blob, cursor)
            cursor += 8
            name_start = strings + name_offset
            if cursor + length > end or name_start >= strings + strings_size:
                raise ValueError("Invalid FDT property bounds")
            name_end = blob.index(0, name_start, strings + strings_size)
            name = blob[name_start:name_end].decode("ascii")
            nodes["/".join(stack)][name] = blob[cursor:cursor + length]
            cursor = (cursor + length + 3) & ~3
        elif token == 9 and not stack:
            return nodes
        elif token != 4:
            raise ValueError(f"Unexpected FDT token {token:#x}")
    raise ValueError("Missing FDT end token")


def inspect_fit(dump, offset, limit):
    header = read_logical(dump, offset, 8)
    size, = struct.unpack_from(">I", header, 4)
    if not 40 <= size <= limit:
        raise ValueError(f"Unexpected FIT size at {offset:#x}")
    fit = fdt_properties(read_logical(dump, offset, size))
    checks = 0
    for path, values in fit.items():
        if not path.startswith("/images/") or "algo" not in values:
            continue
        image = fit[path.rsplit("/", 1)[0]]["data"]
        algo = values["algo"].rstrip(b"\0")
        if algo == b"crc32":
            actual = struct.pack(">I", zlib.crc32(image))
        elif algo == b"sha1":
            actual = hashlib.sha1(image).digest()
        else:
            raise ValueError(f"Unrecognized stock FIT hash {algo!r}")
        if actual != values["value"]:
            raise ValueError(f"FIT hash mismatch at {offset:#x} in {path}")
        checks += 1
    if checks != 8:
        raise ValueError(f"Expected eight checks for the stock FIT at {offset:#x}")
    default = fit["/configurations"]["default"].rstrip(b"\0").decode("ascii")
    boards = {}
    for path, values in fit.items():
        if not path.startswith("/configurations/") or "fdt" not in values:
            continue
        fdt_name = values["fdt"].rstrip(b"\0").decode("ascii")
        tree = fdt_properties(fit[f"/images/{fdt_name}"]["data"])
        ess = tree["/soc/ess-instance/ess-switch@0x39c00000"]
        cpu_port = tree["/soc/ess-instance/ess-switch@0x39c00000/qcom,port_phyinfo/port@1"]
        boards[path.rsplit("/", 1)[-1]] = {
            "compatible": tree[""]["compatible"].rstrip(b"\0").decode("ascii").split("\0"),
            "switch_mac_mode": int.from_bytes(ess["switch_mac_mode"], "big"),
            "cpu_port": {key: int.from_bytes(cpu_port[key], "big")
                         for key in ("phy_address", "forced-speed") if key in cpu_port},
        }
    return {"default_config": default, "verified_hashes": checks, "configs": boards}


def inspect_art(dump):
    raw = read_logical(dump, 0x00480000, ERASE_SIZE)
    decoder = zlib.decompressobj(31)
    payload = decoder.decompress(raw, 0x100001)
    if not decoder.eof or len(payload) > 0x100000:
        raise ValueError("Invalid or oversized ART container")
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
        entry = archive.getmember("tmp/virtual_art.bin")
        if not entry.isfile() or entry.size != 0x80000:
            raise ValueError("Unexpected virtual ART member")
    return {"format": "gzip/tar", "member": entry.name, "size": entry.size}


def inspect_nand(path):
    with path.open("rb") as dump:
        dump.seek(0, 2)
        if dump.tell() != NAND_SIZE // PAGE_SIZE * RAW_PAGE_SIZE:
            raise ValueError("Expected a 128 MiB NAND dump with 2 KiB + 64 B physical pages")

        def page_prefix(offset, count):
            # The first 0xd0 bytes occupy one Qualcomm ECC codeword's data area.
            dump.seek(offset // PAGE_SIZE * RAW_PAGE_SIZE)
            return dump.read(count)

        regions = []
        fit_reports = {}
        signatures = (
            ("factory-info", 0x00400000, b"M1CT"),
            ("art", 0x00480000, b"\x1f\x8b\x08"),
            ("boot-flag", 0x04000000, bytes.fromhex("55aa4246")),
        )
        for name, offset, signature in signatures:
            if page_prefix(offset, len(signature)) != signature:
                raise ValueError(f"Unexpected {name} signature at {offset:#x}")
            regions.append((name, offset, ERASE_SIZE))

        for slot, header_offset in zip(("low", "high"), HEADER_OFFSETS):
            header = page_prefix(header_offset, 0xD0)
            if header[:8] != bytes.fromhex("0000010055aa9dd1") or header[0xC0:0xC8] != MODEL:
                raise ValueError(f"WTA301V1 header missing at {header_offset:#x}")
            entries = tuple(struct.iter_unpack(">II", header[0x48:0x68]))
            if entries[1] != (header_offset, ERASE_SIZE):
                raise ValueError(f"Slot at {header_offset:#x} disagrees with its header location")
            if tuple(size for _, size in entries) != (0x40000, ERASE_SIZE, 0x400000, 0xc00000):
                raise ValueError(f"Slot at {header_offset:#x} has an unexpected segment length")
            for name, (offset, size) in zip(PART_NAMES, entries):
                regions.append((f"slot-{slot}-{name}", offset, size))
            if page_prefix(entries[2][0], 4) != bytes.fromhex("d00dfeed"):
                raise ValueError(f"FIT header missing in slot {slot}")
            fit_reports[slot] = inspect_fit(dump, *entries[2])
            if page_prefix(entries[3][0], 4) != b"hsqs":
                raise ValueError(f"SquashFS header missing in slot {slot}")
        art = inspect_art(dump)

    regions.sort(key=lambda region: region[1])
    end = 0
    for name, offset, size in regions:
        if offset < end or offset % ERASE_SIZE or size % ERASE_SIZE or offset + size > NAND_SIZE:
            raise ValueError(f"Invalid or overlapping range for {name}")
        end = offset + size
    return {
        "model_id": MODEL.decode("ascii"),
        "logical_flash_bytes": NAND_SIZE,
        "physical_page_bytes": RAW_PAGE_SIZE,
        "regions": [{"name": name, "start": f"{offset:#010x}", "size": f"{size:#010x}"}
                    for name, offset, size in regions],
        "fits": fit_reports,
        "art": art,
    }


def render_dtsi(regions):
    lines = [
        "// SPDX-License-Identifier: GPL-2.0-or-later OR MIT",
        "// Generated by inspect_nand.py from the two stock WTA301V1 slot headers.",
        "",
        "&wma302_nand {",
        "\tpartitions {",
        '\t\tcompatible = "fixed-partitions";',
        "\t\t#address-cells = <1>;",
        "\t\t#size-cells = <1>;",
    ]
    for region in regions:
        name, start, size = (region[key] for key in ("name", "start", "size"))
        lines.extend([
            "",
            f"\t\tpartition@{int(start, 16):x} {{",
            f'\t\t\tlabel = "{name}";',
            f"\t\t\treg = <{start} {size}>;",
            "\t\t\tread-only;",
            "\t\t};",
        ])
    lines.extend(["\t};", "};", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dump", type=Path)
    parser.add_argument("--dtsi", type=Path, help="write the DTS include to this path")
    args = parser.parse_args()
    try:
        report = inspect_nand(args.dump)
    except (OSError, ValueError, KeyError, EOFError, tarfile.TarError, struct.error, zlib.error) as error:
        parser.exit(1, f"{error}\n")
    if args.dtsi:
        args.dtsi.write_text(render_dtsi(report["regions"]), encoding="utf-8", newline="\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
