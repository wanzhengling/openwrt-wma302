"""Install the WMA302 RAM or dual-radio NAND target into OpenWrt v25.12.6."""

import argparse
from pathlib import Path

from apply_wired import apply as apply_wired

PORT = Path(__file__).resolve().parent / "openwrt"
TARGET = Path("target/linux/qualcommax")
DTS = TARGET / "files/arch/arm64/boot/dts/qcom"
DEVICE_FILES = ("ipq5018-wma302.dts", "ipq5018-wma302-partitions.dtsi")
BEGIN = "# BEGIN WMA302 device target"
END = "# END WMA302 device target"


def install(tree, reference=None, sysupgrade_layout=False):
    if sysupgrade_layout and reference is None:
        raise ValueError("--sysupgrade-layout requires the NAND Wi-Fi build")
    version_file = tree / "include/version.mk"
    image_file = tree / TARGET / "image/ipq50xx.mk"
    if ",25.12.6)" not in version_file.read_text(encoding="utf-8"):
        raise ValueError("Expected the OpenWrt v25.12.6 source tree")
    if not (tree / DTS / "ipq5018-pz-l8.dts").is_file():
        raise ValueError("The qualcommax/ipq50xx DTS directory is missing")

    nand = reference is not None
    recipe_name = "device-nand.mk" if nand else "device.mk"
    recipe = (PORT / recipe_name).read_text(encoding="utf-8").rstrip()
    insertion = f"{BEGIN}\n{recipe}\n{END}"
    image_makefile = image_file.read_text(encoding="utf-8")
    if "Device/tplink_wta301" in image_makefile:
        raise ValueError("Use a clean OpenWrt tree for the WMA302 build")
    if BEGIN in image_makefile or END in image_makefile:
        if image_makefile.count(BEGIN) != 1 or image_makefile.count(END) != 1:
            raise ValueError("Unexpected WMA302 marker count in ipq50xx.mk")
        start = image_makefile.index(BEGIN)
        end = image_makefile.index(END, start) + len(END)
        if image_makefile[start:end] != insertion:
            raise ValueError("Existing WMA302 recipe differs from the local recipe")
        updated = image_makefile
    else:
        if "Device/tplink_wma302" in image_makefile:
            raise ValueError("The tree already contains a WMA302 target")
        updated = f"{image_makefile.rstrip()}\n\n{insertion}\n"

    payloads = {tree / DTS / name: (PORT / name).read_bytes() for name in DEVICE_FILES}
    if nand:
        board = tree / DTS / DEVICE_FILES[0]
        board_text = payloads[board].decode("utf-8")
        # Q6 user-PD segment staging uses the atomic coherent DMA pool on 6.12.
        board_text = board_text.replace(
            "rdinit=/init", "rootfstype=squashfs rootwait coherent_pool=2M", 1
        )
        board_text = board_text.replace('"gpio28", "gpio29"', '"gpio20", "gpio21"', 1)
        board_text = board_text.replace('"blsp0_uart1"', '"blsp0_uart0"', 1)
        board_text = board_text.replace('reset-button {\n', 'reset-button {\n\t\t\tstatus = "disabled";\n', 1)
        wifi_file = "ipq5018-wma302-wifi.dtsi"
        payloads[board] = (board_text + f'\n#include "{wifi_file}"\n').encode("utf-8")
        payloads[tree / DTS / wifi_file] = (PORT / wifi_file).read_bytes()
        layout = tree / DTS / DEVICE_FILES[1]
        payloads[layout] = payloads[layout].replace(b'label = "slot-high-rootfs";', b'label = "rootfs";', 1)
        if sysupgrade_layout:
            fragment = (PORT / "wma302-upgrade-partitions.dtsi").read_bytes()
            payloads[layout] = payloads[layout].rstrip() + b"\n\n" + fragment
        ring_patch = "0950-wifi-ath11k-reduce-DP-ring-sizes-256M.patch"
        ring_patch_source = reference / "patches/mac80211" / ring_patch
        payloads[tree / "package/kernel/mac80211/patches/ath11k" / ring_patch] = ring_patch_source.read_bytes()
        base_files = tree / TARGET / "ipq50xx/base-files"
        for path in (PORT / "files").rglob("*"):
            if path.is_file():
                payloads[base_files / path.relative_to(PORT / "files")] = path.read_bytes()
        if not (PORT / "files/etc/hotplug.d/firmware/11-ath11k-caldata-wma302").exists():
            raise ValueError("The WMA302 wireless calibration loader is missing")
        if not (reference / "files/arch/arm64/boot/dts/qcom/ipq5018-gmac.dtsi").is_file():
            raise ValueError("Expected the full Ethernet reference checkout")

    for path, content in payloads.items():
        if nand and path == tree / DTS / DEVICE_FILES[0] and path.exists():
            continue  # apply_wired checks the complete transformed board DTS.
        if path.exists() and path.read_bytes() != content:
            raise ValueError(f"Existing file differs from the local version: {path}")
    if nand:
        apply_wired(tree, reference, board_text=payloads.pop(board).decode("utf-8"))
    for path, content in payloads.items():
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        if content.startswith(b"#!/bin/sh\n"):
            path.chmod(0o755)
    if updated != image_makefile:
        with image_file.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(updated)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("openwrt_tree", type=Path)
    parser.add_argument("--wifi-reference", type=Path, help="enable the NAND Wi-Fi build using this Ethernet reference checkout")
    parser.add_argument("--sysupgrade-layout", action="store_true", help="include the experimental A-slot upgrade partitions")
    args = parser.parse_args()
    try:
        install(args.openwrt_tree, args.wifi_reference, args.sysupgrade_layout)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"WMA302 {'NAND Wi-Fi' if args.wifi_reference is not None else 'RAM bring-up'} target installed")


if __name__ == "__main__":
    main()
