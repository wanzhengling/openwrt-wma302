"""Apply the WMA302 Ethernet backport to the existing 25.12.6 NAND build."""

import argparse
import re
import shutil
from pathlib import Path


KCONFIG = {
    "DWMAC_GENERIC": "n",
    "DWMAC_QCOM_ETHQOS": "n",
    "DWMAC_IPQ5018": "y",
    "PCS_QCA_UNIPHY": "y",
    "STMMAC_ETH": "y",
    "STMMAC_PLATFORM": "y",
    "NET_DSA": "y",
    "NET_DSA_REALTEK": "y",
    "NET_DSA_REALTEK_MDIO": "y",
    "NET_DSA_REALTEK_RTL8365MB": "y",
    "REALTEK_PHY_HWMON": "n",
    "INPUT": "y",
    "INPUT_EVDEV": "y",
    "KEYBOARD_GPIO": "y",
    "INPUT_MISC": "y",
}
PATCH_PREFIXES = ("0740-01-", "0740-03-", "0740-04-", "0842-", "0843-", "0951-", "0954-")
DTS = Path("arch/arm64/boot/dts/qcom")


def block(text, start):
    match = re.search(r"^" + start + r"[^\n]*\{\n", text, re.MULTILINE)
    if match is None:
        raise ValueError(f"Missing reference node matching {start!r}")
    depth = 0
    for position in range(match.end() - 2, len(text)):
        if text[position] == "{":
            depth += 1
        elif text[position] == "}":
            depth -= 1
            if depth == 0:
                if text[position + 1] != ";":
                    raise ValueError("Expected a DTS node terminator")
                return text[match.start():position + 2]
    raise ValueError(f"Unclosed reference node matching {start!r}")


def apply(tree, source, *, board_text=None):
    target = tree / "target/linux/qualcommax"
    overlay = target / "files"
    reference = source / "files"
    board = overlay / DTS / "ipq5018-wma302.dts"
    text = board.read_text(encoding="utf-8") if board_text is None else board_text
    if "rootfstype=squashfs rootwait" not in text:
        raise ValueError("Expected the WMA302 NAND target")
    nodes = (reference / DTS / "ipq5018-wta301.dts").read_text(encoding="utf-8")
    main_nodes = tuple(block(nodes, rf"&{label}\s*") for label in ("mdio0", "mdio1", "uniphy0", "gmac1"))
    clk = block(nodes, r"[\t ]+mdio_ahb_clk:\s*")
    pins = block(nodes, r"[\t ]+mdio1_pins:\s*")
    if "#include \"ipq5018-gmac.dtsi\"" not in text:
        text = text.replace('#include "ipq5018.dtsi"', '#include "ipq5018.dtsi"\n#include "ipq5018-gmac.dtsi"\n#include <dt-bindings/net/qca-uniphy.h>', 1)
        text = text.replace("\n\taliases {\n", f"\n{clk}\n\n\taliases {{\n", 1)
        text = text.replace("\n&tlmm {\n", f"\n&tlmm {{\n{pins}\n\n", 1)
        text += "\n" + "\n\n".join(main_nodes) + "\n"
    if board_text is not None and board.exists() and board.read_text(encoding="utf-8") != text:
        raise ValueError(f"Existing DTS differs from the transformed board DTS: {board}")
    board.write_bytes(text.encode("utf-8"))
    for child in ("drivers/net", "include"):
        shutil.copytree(reference / child, overlay / child, dirs_exist_ok=True)
    shutil.copyfile(reference / DTS / "ipq5018-gmac.dtsi", overlay / DTS / "ipq5018-gmac.dtsi")
    for number, prefix in enumerate(PATCH_PREFIXES, start=920):
        matches = tuple((source / "patches/kernel-6.12").glob(prefix + "*.patch"))
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one patch with prefix {prefix}")
        shutil.copyfile(matches[0], target / "patches-6.12" / f"{number:04}-{matches[0].name[len(prefix):]}")
    config = target / "ipq50xx/config-default"
    config_lines = config.read_text().splitlines()
    for name, value in KCONFIG.items():
        symbol = f"CONFIG_{name}"
        config_lines = [line for line in config_lines if not (line.startswith(symbol + "=") or line == f"# {symbol} is not set")]
        config_lines.append(f"# {symbol} is not set" if value == "n" else f"{symbol}={value}")
    config.write_bytes(("\n".join(config_lines) + "\n").encode("utf-8"))
    board_script = target / "ipq50xx/base-files/etc/board.d/90_wma302"
    defaults = Path(__file__).resolve().parent / "openwrt/files/etc/board.d/90_wma302"
    board_script.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(defaults, board_script)
    board_script.chmod(0o755)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", type=Path)
    parser.add_argument("reference", type=Path)
    args = parser.parse_args()
    apply(args.tree, args.reference)


if __name__ == "__main__":
    main()
