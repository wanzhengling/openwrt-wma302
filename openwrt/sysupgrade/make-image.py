"""Append OpenWrt firmware metadata to the matching WMA302 recovery image."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pack_openwrt import fdt_nodes, validate_fit, validate_squashfs, write_new
from pack_uart_rx_test import replace_fit_dtb, rewrite_properties


def apply_upgrade_layout(dtb):
    nodes = fdt_nodes(dtb, 'original WMA302 DTB')
    if b'tplink,wma302' not in nodes[(b'',)][b'compatible'].split(b'\0'):
        raise ValueError('This DTB is for another board')
    labels = {props.get(b'label'): node for node, props in nodes.items()}
    header = labels[b'slot-high-header\0']
    kernel = labels[b'slot-high-kernel\0']
    rootfs = labels[b'rootfs\0']
    parents = {node[:-1] for node in (header, kernel, rootfs)}
    parent, = parents
    old_geometry = {header: (0x04800000, 0x20000), kernel: (0x04880000, 0x400000),
                    rootfs: (0x04FC0000, 0xC00000)}
    for node, geometry in old_geometry.items():
        if b'read-only' not in nodes[node] or nodes[node][b'reg'] != struct.pack('>II', *geometry):
            raise ValueError(f'Unexpected source NAND geometry at {node[-1]!r}')
    upgrade_name = b'partition-upgrade@4fc0000'
    upgrade_props = {b'label': b'slot-high-rootfs-upgrade\0',
                     b'reg': struct.pack('>II', 0x04FC0000, 0xBC0000)}
    if parent + (upgrade_name,) in nodes:
        raise ValueError('WMA302 upgrade partition already exists')
    properties = {(kernel, b'reg'): struct.pack('>II', 0x04880000, 0x480000)}
    deletions = {(header, b'read-only'), (kernel, b'read-only')}
    result = rewrite_properties(dtb, properties, children={parent: {upgrade_name: upgrade_props}},
                                deletions=deletions)
    for node, prop in deletions:
        del nodes[node][prop]
    nodes[kernel][b'reg'] = properties[kernel, b'reg']
    nodes[parent + (upgrade_name,)] = upgrade_props
    if fdt_nodes(result, 'upgradable WMA302 DTB') != nodes:
        raise ValueError('Unexpected change to the WMA302 DTB')
    return result


def make_image(raw, *, version='25.12.6'):

    if len(raw) != 0x1060000 or raw[:8] != bytes.fromhex('0000010055aa9dd1'):
        raise ValueError('Expected the WMA302 A-slot recovery image')
    geometry = struct.unpack_from('>8I', raw, 0x48)
    if geometry != (0x04700000, 0x40000, 0x04800000, 0x20000, 0x04880000, 0x480000, 0x04fc0000, 0xbc0000):
        raise ValueError('Incorrect A-slot recovery image geometry')
    if raw[0xc0:0xc8] != b'WTA301V1':
        raise ValueError('Incorrect TPIMG product identifier')
    if hashlib.md5(raw[0x20000:], usedforsecurity=False).digest() != raw[0xa0:0xb0]:
        raise ValueError('Invalid TPIMG payload checksum')
    fit_size, = struct.unpack_from('>I', raw, 0x20004)
    fit = raw[0x20000:0x20000 + fit_size]
    validate_fit(fit)
    validate_squashfs(raw[0x4a0000:])
    nodes = fdt_nodes(fit, 'WMA302 sysupgrade FIT')
    conf = (b'', b'configurations')
    default = nodes[conf][b'default'].rstrip(b'\0')
    dtb_name = nodes[conf + (default,)][b'fdt'].rstrip(b'\0')
    dtb = fdt_nodes(nodes[(b'', b'images', dtb_name)][b'data'], 'WMA302 sysupgrade DTB')
    if b'tplink,wma302' not in dtb[(b'',)][b'compatible'].split(b'\0'):
        raise ValueError('This FIT is for another board')
    labels = {p.get(b'label'): p for p in dtb.values()}
    parts = {
        b'factory-info\0': (0x00400000, 0x20000, True),
        b'art\0': (0x00480000, 0x20000, True),
        b'boot-flag\0': (0x04000000, 0x20000, True),
        b'slot-low-boot\0': (0x00700000, 0x40000, True),
        b'slot-low-header\0': (0x00800000, 0x20000, True),
        b'slot-low-kernel\0': (0x00880000, 0x400000, True),
        b'slot-low-rootfs\0': (0x00fc0000, 0xc00000, True),
        b'slot-high-boot\0': (0x04700000, 0x40000, True),
        b'slot-high-header\0': (0x04800000, 0x20000, False),
        b'slot-high-kernel\0': (0x04880000, 0x480000, False),
        b'rootfs\0': (0x04fc0000, 0xc00000, True),
        b'slot-high-rootfs-upgrade\0': (0x04fc0000, 0xbc0000, False),
    }
    for label, (offset, size, readonly) in parts.items():
        props = labels.get(label, {})
        if props.get(b'reg') != struct.pack('>II', offset, size) or (b'read-only' in props) != readonly:
            raise ValueError(f'Incorrect FIT partition geometry or access for {label!r}')
    metadata = json.dumps({
        'metadata_version': '1.1',
        'compat_version': '1.0',
        'supported_devices': ['tplink,wma302'],
        'wma302_upgrade': 'tpimg-a-1',
        'wma302_payload_sha256': hashlib.sha256(raw).hexdigest(),
        'version': {'dist': 'OpenWrt', 'version': version, 'target': 'qualcommax/ipq50xx', 'board': 'tplink_wma302'},
    }, separators=(',', ':')).encode('utf-8')
    record = bytes(8) + metadata
    crc = zlib.crc32(record, zlib.crc32(raw)) ^ 0xffffffff
    trailer = struct.pack('>4sIB3xI', b'FWx0', crc, 1, len(record) + 16)
    return raw + record + trailer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--version', default='25.12.6')
    parser.add_argument('--prepare-fit', action='store_true', help='add the upgrade partitions to a FIT')
    args = parser.parse_args()
    data = args.input.read_bytes()
    if args.prepare_fit:
        image = replace_fit_dtb(data, apply_upgrade_layout)
    else:
        image = make_image(data, version=args.version)
    write_new(args.output, (image,))
    print(f'{hashlib.sha256(image).hexdigest()}  {args.output.name}')


if __name__ == '__main__':
    main()
