"""Build a WMA302 raw programmer image with a replacement image_2 U-Boot."""

import argparse
import hashlib
import lzma
import struct
from pathlib import Path

from inspect_nand import ERASE_SIZE, NAND_SIZE, PAGE_SIZE, RAW_PAGE_SIZE
from qpic_ecc import decode_page, encode_page, page_ecc_mismatches

SLOT = 0x04700000
SLOT_LEN = 0x40000
HEADER = 0x04800000
BOOT_FLAG = 0x04000000
RAW_SIZE = NAND_SIZE // PAGE_SIZE * RAW_PAGE_SIZE


def raw_offset(logical):
    return logical // PAGE_SIZE * RAW_PAGE_SIZE


def raw_pages(image, offset, length):
    start = raw_offset(offset)
    end = raw_offset(offset + length)
    return tuple(image[i:i + RAW_PAGE_SIZE] for i in range(start, end, RAW_PAGE_SIZE))


def checked_pages(image, offset, length):
    pages = raw_pages(image, offset, length)
    for index, page in enumerate(pages):
        if page_ecc_mismatches(page):
            raise ValueError(f"BCH4 mismatch at {offset + index * PAGE_SIZE:#x}")
    return pages


def decode_slot(pages):
    return b"".join(decode_page(page)[0] for page in pages)


def validate_slot(slot):
    if len(slot) != SLOT_LEN:
        raise ValueError("The stage-2 slot must be exactly 256 KiB")
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE, memlimit=128 << 20)
    plain = decoder.decompress(slot, max_length=0xA0001)
    if not decoder.eof or len(plain) > 0xA0000 or set(decoder.unused_data) - {255}:
        raise ValueError("Expected a bounded, FF-padded LZMA-Alone stream")
    if len(plain) < 64 or plain[3] != 0xEA or b"U-Boot 20" not in plain:
        raise ValueError("Expected the ARM U-Boot reset vector and banner")
    return plain


def build(base, slot):
    if len(base) != RAW_SIZE:
        raise ValueError(f"Expected exactly {RAW_SIZE} bytes with physical OOB")
    validate_slot(slot)
    flag = decode_slot(checked_pages(base, BOOT_FLAG, PAGE_SIZE))
    if flag[:8] != bytes.fromhex("55aa424600000002"):
        raise ValueError("Expected the user's factory boot flag selecting image_2")
    for offset in range(0, NAND_SIZE, ERASE_SIZE):
        if any(page[PAGE_SIZE] != 0xFF for page in raw_pages(base, offset, 2 * PAGE_SIZE)):
            raise ValueError(f"Physical bad-block marker at {offset:#x}")
    header_page, = checked_pages(base, HEADER, PAGE_SIZE)
    header, _ = decode_page(header_page)
    if (header[:8] != bytes.fromhex("0000010055aa9dd1")
            or header[0xC0:0xC8] != b"WTA301V1"
            or struct.unpack_from(">4I", header, 0x48) != (SLOT, SLOT_LEN, HEADER, ERASE_SIZE)):
        raise ValueError("Backup lacks the expected WTA301V1 image_2 header")
    stock = checked_pages(base, SLOT, SLOT_LEN)
    if hashlib.md5(decode_slot(stock)).digest() != header[0x90:0xA0]:
        raise ValueError("Stock image_2 U-Boot MD5 does not match its header")
    validate_slot(decode_slot(stock))

    output = bytearray(base)
    for index, original in enumerate(stock):
        page = slot[index * PAGE_SIZE:(index + 1) * PAGE_SIZE]
        old_data, free_oob = decode_page(original)
        if page == old_data:
            continue
        raw = encode_page(page, template=original)
        if decode_page(raw) != (page, free_oob) or page_ecc_mismatches(raw):
            raise ValueError(f"Encoded page {index} failed round trip")
        offset = raw_offset(SLOT) + index * RAW_PAGE_SIZE
        output[offset:offset + RAW_PAGE_SIZE] = raw

    digest = hashlib.md5(slot).digest()
    updated = header[:0x90] + digest + header[0xA0:]
    head = raw_offset(HEADER)
    output[head:head + RAW_PAGE_SIZE] = encode_page(updated, template=header_page)
    written = decode_slot(checked_pages(output, SLOT, SLOT_LEN))
    written_header = decode_slot(checked_pages(output, HEADER, PAGE_SIZE))
    if written != slot or written_header != updated:
        raise ValueError("Merged image failed slot or header verification")
    changed = [index for index in range(0, RAW_SIZE, RAW_PAGE_SIZE)
               if base[index:index + RAW_PAGE_SIZE] != output[index:index + RAW_PAGE_SIZE]]
    allowed = range(raw_offset(SLOT), raw_offset(SLOT + SLOT_LEN), RAW_PAGE_SIZE)
    if not changed or any(index not in allowed and index != head for index in changed):
        raise ValueError("Unexpected changed pages")
    return output, len(changed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True, help="full 2112-byte/page stock readback")
    parser.add_argument("--slot", type=Path, required=True, help="packed stage-2 slot binary")
    parser.add_argument("--output", type=Path, required=True, help="new raw programmer file")
    args = parser.parse_args()
    try:
        if args.output.exists():
            raise FileExistsError(args.output)
        output, changed = build(args.base.read_bytes(), args.slot.read_bytes())
        with args.output.open("xb") as stream:
            stream.write(output)
        print(f"{len(output)} bytes, {changed} modified pages")
        print(f"SHA-256 {hashlib.sha256(output).hexdigest()}")
    except (OSError, ValueError, lzma.LZMAError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
