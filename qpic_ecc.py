"""Raw Qualcomm QPIC BCH4 pages as observed on the WMA302 stock NAND.

The Linux QPIC driver uses four 528-byte codewords. Its raw read path
splits each codeword around the byte at column 464. Each codeword
protects 516 bytes. The first three contribute 516 logical data bytes
apiece and the fourth contributes 500 data bytes and 16 free OOB bytes.
The seven parity bytes follow the protected data, before four reserved
bytes. The fourth codeword's skipped byte is physical OOB[0].
"""

import argparse
from pathlib import Path


PAGE_SIZE = 2048
RAW_PAGE_SIZE = 2112
FREE_OOB_SIZE = 16
CODEWORD_SIZE = 528
CODEWORDS_PER_PAGE = 4
PROTECTED_SIZE = 516
PARITY_SIZE = 7
_MARKER_OFFSET = 464
_PARITY_OFFSET = PROTECTED_SIZE + 1
_PARITY_END = _PARITY_OFFSET + PARITY_SIZE
_FREE_OOB_END = RAW_PAGE_SIZE - CODEWORD_SIZE + _PARITY_OFFSET
_FREE_OOB_START = _FREE_OOB_END - FREE_OOB_SIZE

# The GF(2) GCD of pairwise XORs of stock systematic codewords yields
# this degree-52 generator. Stock data and parity are both MSB-first.
# The bottom nibble of the stored parity field is zero. The generator
# has roots alpha^1 through alpha^8 over GF(2^13) with primitive 0x201b.
_GENERATOR = 0x14523043AB86AB
_DEGREE = 52
_MASK = (1 << _DEGREE) - 1
_TABLE_SHIFT = _DEGREE - 8

_ERASED_PAGE = b"\xff" * RAW_PAGE_SIZE
_FF_PROTECTED = b"\xff" * PROTECTED_SIZE


def _remainder(polynomial):
    while polynomial.bit_length() > _DEGREE:
        polynomial ^= _GENERATOR << (polynomial.bit_length() - _DEGREE - 1)
    return polynomial


_REMAINDERS = tuple(_remainder(value << _DEGREE) for value in range(256))


def _parity(protected):
    remainder = 0
    for value in protected:
        index = (remainder >> _TABLE_SHIFT) ^ value
        remainder = ((remainder << 8) & _MASK) ^ _REMAINDERS[index]
    return (remainder << 4).to_bytes(PARITY_SIZE, "big")


_FF_PARITY = _parity(_FF_PROTECTED)


def bch4_parity(protected):
    """Return the seven stored parity bytes for exactly 516 protected bytes."""
    if len(protected) != PROTECTED_SIZE:
        raise ValueError("QPIC BCH4 requires 516 protected bytes")
    if protected == _FF_PROTECTED:
        return _FF_PARITY
    return _parity(protected)


def _check_raw_size(raw_page):
    if len(raw_page) != RAW_PAGE_SIZE:
        raise ValueError("QPIC raw page must contain 2112 bytes")


def _read_codeword(raw_page, offset):
    protected_start = offset + _MARKER_OFFSET
    return (bytes(raw_page[offset:protected_start])
            + bytes(raw_page[protected_start + 1:offset + _PARITY_OFFSET]))


def decode_page(raw_page):
    """Extract (2048 logical data bytes, 16 free OOB bytes) without correction."""
    _check_raw_size(raw_page)
    protected = b"".join(_read_codeword(raw_page, offset)
                         for offset in range(0, RAW_PAGE_SIZE, CODEWORD_SIZE))
    return protected[:PAGE_SIZE], protected[PAGE_SIZE:]


def encode_page(data, free_oob=None, *, template=None):
    """Return a programmed 2112-byte raw page with fresh parity.

    A raw template preserves the four skipped marker bytes and the four
    reserved bytes per codeword. Omitted free OOB comes from the template
    when supplied and defaults to 16 FF bytes otherwise. Encoding all-FF
    data still produces parity. Represent an erased physical page with
    2112 FF bytes.
    """
    if len(data) != PAGE_SIZE:
        raise ValueError("QPIC page must contain 2048 logical data bytes")
    if template is None:
        raw_page = bytearray(_ERASED_PAGE)
    else:
        _check_raw_size(template)
        raw_page = bytearray(template)
    if free_oob is None:
        free_oob = (bytes(raw_page[_FREE_OOB_START:_FREE_OOB_END])
                    if template is not None else b"\xff" * FREE_OOB_SIZE)
    if len(free_oob) != FREE_OOB_SIZE:
        raise ValueError("QPIC page must contain 16 free OOB bytes")

    protected = bytes(data) + bytes(free_oob)
    for index in range(CODEWORDS_PER_PAGE):
        data_start = index * PROTECTED_SIZE
        codeword = protected[data_start:data_start + PROTECTED_SIZE]
        offset = index * CODEWORD_SIZE
        marker = offset + _MARKER_OFFSET
        raw_page[offset:marker] = codeword[:_MARKER_OFFSET]
        raw_page[marker + 1:offset + _PARITY_OFFSET] = codeword[_MARKER_OFFSET:]
        raw_page[offset + _PARITY_OFFSET:offset + _PARITY_END] = bch4_parity(codeword)
    return bytes(raw_page)


def page_ecc_mismatches(raw_page):
    """Return indices of codewords with mismatched parity, or () for an erased page."""
    _check_raw_size(raw_page)
    if raw_page == _ERASED_PAGE:
        return ()
    mismatches = []
    for index in range(CODEWORDS_PER_PAGE):
        offset = index * CODEWORD_SIZE
        parity = raw_page[offset + _PARITY_OFFSET:offset + _PARITY_END]
        if parity != bch4_parity(_read_codeword(raw_page, offset)):
            mismatches.append(index)
    return tuple(mismatches)


def main():
    parser = argparse.ArgumentParser(description="Verify QPIC BCH4 in a raw NAND page stream")
    parser.add_argument("dump", type=Path)
    args = parser.parse_args()

    erased = programmed = mismatched_pages = mismatched_codewords = 0
    try:
        with args.dump.open("rb") as dump:
            while page := dump.read(RAW_PAGE_SIZE):
                index = erased + programmed
                if len(page) != RAW_PAGE_SIZE:
                    parser.exit(1, f"Truncated raw page at index {index:#x}\n")
                if page == _ERASED_PAGE:
                    erased += 1
                    continue
                programmed += 1
                mismatches = page_ecc_mismatches(page)
                if mismatches:
                    if mismatched_pages < 8:
                        print(f"Page {index:#x} (logical offset {index * PAGE_SIZE:#x}): "
                              f"codewords {', '.join(map(str, mismatches))}")
                    mismatched_pages += 1
                    mismatched_codewords += len(mismatches)
    except OSError as error:
        parser.exit(1, f"{error}\n")
    if not (erased + programmed):
        parser.exit(1, "No raw pages in input\n")

    print(f"{erased + programmed:,} pages, {programmed:,} programmed, {erased:,} erased, "
          f"{mismatched_pages:,} mismatched pages, {mismatched_codewords:,} mismatched codewords")
    return int(bool(mismatched_pages))


if __name__ == "__main__":
    raise SystemExit(main())
