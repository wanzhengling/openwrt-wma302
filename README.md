# TP-Link WMA302 OpenWrt 移植

[移植记录与刷机步骤](docs/WMA302-OpenWrt-port.md)

WMA302 支持用 SPI NAND 编程器把二级 U-Boot 和 OpenWrt 一次写入。整片以本机原厂备份为底，OpenWrt 放 A 槽，B 槽原厂系统和本机 ART 保留。[编程器整片刷入](docs/WMA302-OpenWrt-port.md#spi-nand-编程器整片刷入)

样机已从 A 槽启动 OpenWrt，当前测试版断电会丢设置。本文的镜像对应 WMA302 板型 `0x08040001`。

## 实机进度

| 测试版本 | 实机结果 | 还没跑通的部分 |
| --- | --- | --- |
| OpenWrt 25.12.6 | 网线连 SSH 正常。2.4 GHz 和 5 GHz 都能启动 AP。 | 双频同时收发和 Mesh 组网还没测。 |
| Linux 6.18.64 有线 NSS 版 | `lan1` 协商到 100 Mbps，`lan2` 协商到 1 Gbps，LAN 和 WAN 之间实测 83–90 Mbps。开 NSS 时 CPU 占用约 2–3%，关掉后约 24–44%。 | 这次测速受 `lan1` 的百兆链路限制。 |
| Linux 6.18.64 带 LuCI 的整片测试版 | 从 A 槽冷启动成功，在路由器上能读到 LuCI 登录页。 | 这次冷启动检查时外部网口没有链路。JFFS2 读取 NAND 时报 ECC 错误，设置只存在内存里。 |

原厂管理页首刷还没验证。自编 U-Boot 旧版在没按 Reset 时也进过恢复页。新版把条件改成按住约 10 秒、在接下来的 3 秒内松开。按键信号一直为低时会继续启动系统。这个改动只做过模拟测试，实机冷启动还没复测。

## 移植过程

样机的芯片丝印是 **IPQ0518**，内存 256 MiB，NAND 128 MiB。原厂设备树写的是 `qcom,ipq5018`，所以沿用 OpenWrt 的 `qualcommax/ipq50xx` 平台，单独加了 `tplink,wma302` 板型。[设备树](openwrt/ipq5018-wma302.dts)

先从原厂 NAND 备份里对出 A/B 两个槽的布局，再用能在内存里跑的镜像调启动。串口看到内核起来后，把内核 FIT 和 SquashFS 按原厂槽头格式打包，从 A 槽启动。[分区表](openwrt/ipq5018-wma302-partitions.dtsi) · [打包脚本](pack_openwrt.py)

网口用了 RTL8367S 交换芯片。有线驱动和 ath11k 的低内存补丁取自 HeRockOne 的 WTA301 项目。无线校准数据在每台机器自己的 ART 分区里，启动时按频段读取。最初加载无线固件时分配不到内存，把 `coherent_pool` 调到 `2M` 后，两个 AP 都起来了。[WTA301 参考源码](https://github.com/HeRockOne/TP-Link-WTA301-OpenWrt/tree/156a1ce4cf62d48093225bf623447136bb174608) · [ART 读取脚本](openwrt/files/etc/hotplug.d/firmware/11-ath11k-caldata-wma302)

## 编译 OpenWrt 25.12.6

下面编译带有线和双频驱动的 WMA302 NAND 测试版。在 Linux 上装好 OpenWrt 编译依赖，从本仓库里 `apply_port.py` 所在的目录开始运行。脚本会把设备树、驱动和镜像规则加到新下载的 OpenWrt 源码树里。

```sh
port="$PWD"
mkdir -p ~/src
cd ~/src
git clone --branch v25.12.6 --depth 1 https://github.com/openwrt/openwrt.git openwrt-wma302
git clone https://github.com/HeRockOne/TP-Link-WTA301-OpenWrt.git wta301-reference
git -C wta301-reference checkout --detach 156a1ce4cf62d48093225bf623447136bb174608
cd openwrt-wma302
python3 "$port/apply_port.py" "$PWD" --wifi-reference ../wta301-reference
./scripts/feeds update -a
./scripts/feeds install -a
cp "$port/openwrt/config-wifi.seed" .config
make defconfig
make download -j4
make -j"$(nproc)"
```

编译后，`bin/targets/qualcommax/ipq50xx/` 下会生成 WMA302 的 `*-recovery-kernel.itb` 和 `*-recovery-rootfs.squashfs`。调试内核启动也可以用 RAM 版。在另一份干净的 OpenWrt 25.12.6 源码树里运行 `python3 "$port/apply_port.py" "$PWD"`，配置文件换成 `openwrt/config.seed`，其余编译步骤相同。
