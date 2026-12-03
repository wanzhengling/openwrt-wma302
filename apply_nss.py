"""Stage the WMA302 NSS test target in the IPQ50xx Linux 6.18 tree."""

import argparse
import re
from pathlib import Path

from apply_wired import DTS, block

PORT = Path(__file__).resolve().parent / "openwrt"
NSS_FEED = "d52b55b982b8e1b61e7764aeb77faaf594ae4857"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def install(tree, reference, *, wifi=False):
    target = tree / "target/linux/qualcommax"
    image = target / "image/ipq50xx.mk"
    overlay_dts = target / "files" / DTS
    for path in (overlay_dts / "ipq5018-ess.dtsi", overlay_dts / "ipq5018-nss.dtsi",
                 tree / ".github/ci/ipq50xx/256m.config"):
        if not path.is_file():
            raise ValueError(f"Expected the IPQ5018 NSS 6.18 tree: {path}")

    # Board-level wiring only. This tree already carries the GMAC and DSA drivers.
    board = (PORT / "ipq5018-wma302.dts").read_text(encoding="utf-8")
    wiring = (reference / "files" / DTS / "ipq5018-wta301.dts").read_text(encoding="utf-8")
    board = board.replace('#include "ipq5018.dtsi"', '#include "ipq5018.dtsi"\n'
                          '#include "ipq5018-ess.dtsi"\n#include "ipq5018-nss.dtsi"\n'
                          '#include <dt-bindings/net/qca-uniphy.h>', 1)
    # Keep bootloader clocks enabled for the RTL8367S MDIO probe on WMA302.
    bootargs = "rootfstype=squashfs rootwait clk_ignore_unused"
    if wifi:
        bootargs += " coherent_pool=2M"
    board = board.replace("rdinit=/init", bootargs, 1)
    board = board.replace('"gpio28", "gpio29"', '"gpio20", "gpio21"', 1)
    board = board.replace('"blsp0_uart1"', '"blsp0_uart0"', 1)
    board = board.replace('reset-button {\n', 'reset-button {\n\t\t\tstatus = "disabled";\n', 1)
    clock = block(wiring, r"[\t ]+mdio_ahb_clk:\s*")
    pins = block(wiring, r"[\t ]+mdio1_pins:\s*")
    board = board.replace("\n\taliases {\n", f"\n{clock}\n\n\taliases {{\n", 1)
    board = board.replace("\n&tlmm {\n", f"\n&tlmm {{\n{pins}\n\n", 1)
    board += "\n".join("\n" + block(wiring, rf"&{label}\s*") + "\n"
                       for label in ("mdio0", "mdio1", "uniphy0", "gmac1"))
    board += "\n&nss_region {\n\treg = <0x0 0x40000000 0x0 0x800000>;\n};\n"
    if wifi:
        board += '\n#include "ipq5018-wma302-nss-wifi.dtsi"\n'
    layout = (PORT / "ipq5018-wma302-partitions.dtsi").read_text(encoding="utf-8")
    layout = layout.replace('label = "slot-high-rootfs";', 'label = "rootfs";', 1)

    network = (PORT / "files/etc/board.d/90_wma302").read_text(encoding="utf-8")
    network = network.replace('ucidef_set_interface_lan "lan1 lan2 lan3 lan4 lan5"',
                              'ucidef_set_interfaces_lan_wan "lan1 lan2 lan3 lan4" "lan5"', 1)
    recipe = """define Device/tplink_wma302
	$(call Device/FitImageLzma)
	DEVICE_VENDOR := TP-Link
	DEVICE_MODEL := WMA302
	SOC := ipq5018
	DEVICE_DTS := ipq5018-wma302
	DEVICE_DTS_CONFIG := config@mp02.1
	KERNEL_IN_UBI := 0
	BLOCKSIZE := 128k
	PAGESIZE := 2048
	NAND_SIZE := 128m
	IMAGES := recovery-kernel.itb recovery-rootfs.squashfs
	IMAGE/sysupgrade.bin/squashfs :=
	IMAGE/recovery-kernel.itb := append-kernel | check-size 4608k
	IMAGE/recovery-rootfs.squashfs := append-rootfs | check-size 12032k
	DEVICE_PACKAGES := kmod-dsa-rtl8365mb -kmod-ath11k-ahb -wpad-basic-mbedtls
endef
TARGET_DEVICES += tplink_wma302
"""
    wired_recipe = recipe
    if wifi:
        recipe = wired_recipe.replace(
            "-kmod-ath11k-ahb -wpad-basic-mbedtls",
            "kmod-ath11k-ahb ath11k-firmware-ipq5018-qcn6122 "
            "-wpad-basic-mbedtls wpad-mesh-mbedtls",
        )
    original_images = image.read_text(encoding="utf-8")
    images = original_images
    if wifi and wired_recipe in images:
        images = images.replace(wired_recipe, recipe, 1)
    if "define Device/tplink_wma302\n" in images and recipe not in images:
        raise ValueError("The tree contains a different WMA302 image recipe")
    if recipe not in images:
        images = images.rstrip() + "\n\n" + recipe

    defaults = '''#!/bin/sh
. /lib/functions/system.sh

[ "$(board_name)" = "tplink,wma302" ] || exit 0
uci -q batch <<'EOF_UCI'
set nss.general=nss
set nss.general.topology=dsa
set nss.general.enabled=0
set nss.general.wifi_offload=0
commit nss
EOF_UCI
[ ! -x /etc/init.d/qca-nss-drv ] || /etc/init.d/qca-nss-drv disable
'''
    # Keep the original Realtek tagger too, for the initial non-NSS boot.
    service = tree / "package/nss/nss-tools/files/nss-dwmac.init"
    init = service.read_text(encoding="utf-8")
    guard = '''	if [ "$(board_name)" = "tplink,wma302" ] &&
	   [ "$(uci -q get nss.general.enabled)" != "1" ]; then
		return 0
	fi

'''
    marker = '\ttopology="$(uci -q get nss.general.topology)"\n'
    if wifi:
        # This package set suppresses kmodloader's ath11k autoload. Use the
        # service's existing host-mode init even when wired NSS is disabled.
        wifi_guard = guard.replace("\t\treturn 0", "\t\twifi_load 0\n\t\treturn 0")
        if guard in init:
            init = init.replace(guard, wifi_guard, 1)
        guard = wifi_guard
    if init.count(marker) != 1:
        raise ValueError("Unexpected NSS init service layout")
    if guard not in init:
        init = init.replace(marker, guard + marker, 1)

    config = """CONFIG_TARGET_qualcommax=y
CONFIG_TARGET_qualcommax_ipq50xx=y
CONFIG_TARGET_qualcommax_ipq50xx_DEVICE_tplink_wma302=y
CONFIG_PACKAGE_nss-tools-dwmac=y
CONFIG_PACKAGE_nss-firmware=y
CONFIG_NSS_FIRMWARE_VERSION_12_2=y
CONFIG_NSS_MEM_PROFILE_LOW=y
CONFIG_NSS_DRV_VLAN_ENABLE=y
CONFIG_PACKAGE_luci-light=y
CONFIG_PACKAGE_luci-theme-material=y
CONFIG_LUCI_LANG_zh_Hans=y
CONFIG_PACKAGE_luci-i18n-base-zh-cn=y
CONFIG_PACKAGE_luci-i18n-firewall-zh-cn=y
CONFIG_PACKAGE_luci-app-package-manager=y
CONFIG_PACKAGE_luci-i18n-package-manager-zh-cn=y
CONFIG_PACKAGE_iperf3=y
"""
    if wifi:
        config += """CONFIG_PACKAGE_kmod-ath11k-ahb=y
CONFIG_PACKAGE_ath11k-firmware-ipq5018-qcn6122=y
CONFIG_PACKAGE_wpad-mesh-mbedtls=y
CONFIG_PACKAGE_MAC80211_MESH=y
CONFIG_ATH11K_NSS_SUPPORT=y
CONFIG_ATH11K_NSS_MEM_PROFILE_256M=y
"""
    feeds = tree / "feeds.conf.default"
    pinned_feeds = re.sub(r'(?m)^src-git nss (.*?);[^\n]+$', rf'src-git nss \1^{NSS_FEED}',
                          feeds.read_text(encoding="utf-8"))
    if f"^{NSS_FEED}" not in pinned_feeds:
        raise ValueError("Could not pin the NSS feed")

    write(target / "dts/ipq5018-wma302.dts", board)
    write(target / "dts/ipq5018-wma302-partitions.dtsi", layout)
    base_files = target / "ipq50xx/base-files"
    for name, data in (("etc/board.d/90_wma302", network),
                       ("etc/uci-defaults/89-wma302-system",
                        (PORT / "files/etc/uci-defaults/89-wma302-system").read_text(encoding="utf-8")),
                       ("etc/uci-defaults/97-wma302-nss", defaults)):
        file = base_files / name
        write(file, data)
        file.chmod(0o755)
    if wifi:
        write(target / "dts/ipq5018-wma302-nss-wifi.dtsi",
              (PORT / "ipq5018-wma302-nss-wifi.dtsi").read_text(encoding="utf-8"))
        caldata = "etc/hotplug.d/firmware/11-ath11k-caldata-wma302"
        write(base_files / caldata, (PORT / "files" / caldata).read_text(encoding="utf-8"))
        (base_files / caldata).chmod(0o755)
    if images != original_images:
        write(image, images)
    write(service, init)
    write(feeds, pinned_feeds)
    write(tree / "wma302-nss.config", config)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("openwrt_tree", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--wifi", action="store_true", help="add dual-band Wi-Fi and 802.11s")
    args = parser.parse_args()
    install(args.openwrt_tree, args.reference, wifi=args.wifi)


if __name__ == "__main__":
    main()
