# TP-Link WMA302 OpenWrt 移植与刷机记录

这台 WMA302 接着 USB 转串口时能启动 OpenWrt，拔掉再上电却进了白色 U-Boot 恢复页。后来只接日志输出和地线，发现内核还没开始加载，二级 U-Boot 就把松开的 Reset 当成长按。

> 本文对应 TP-Link **WMA302** 样机，板型 ID `0x08040001`。Linux `6.18.64` 是测试镜像的内核版本。下文的 `ResetRelease` 修订已通过离线检查，仍待拔掉串口后的实机冷启动验收。配置持久化故障尚未解决。

## 移植

样机板上的丝印是 **IPQ0518**，原厂设备树的兼容项为 `qcom,ipq5018`。OpenWrt 沿用 `qualcommax/ipq50xx` 平台，新增板型 `tplink,wma302`。样机有 256 MiB 内存和 128 MiB SPI NAND。设备树和驱动适配参考了 HeRockOne 的 WTA301 工程，适用范围以 WMA302 的实机和分区布局为准。原厂槽头里的 `WTA301V1` 字段沿用原值。 [WTA301 参考提交](https://github.com/HeRockOne/TP-Link-WTA301-OpenWrt/tree/156a1ce4cf62d48093225bf623447136bb174608) · [WMA302 设备树](../openwrt/ipq5018-wma302.dts)

先备份原厂 NAND，用 initramfs 验证内核能从内存启动，再做 NAND 镜像。持久启动沿用原厂一级 U-Boot。一级校验系统槽并加载二级 U-Boot，二级从选定的槽读取 FIT，内核再挂载 SquashFS。样机保留了 B 槽的原厂系统，OpenWrt 放在 A 槽。

| NAND 逻辑偏移 | 内容 |
| --- | --- |
| `0x00480000` | ART 无线校准数据 |
| `0x04000000` | 启动槽标志 |
| `0x04700000` | A 槽 `image_2` 的二级 U-Boot |
| `0x04800000` | A 槽 TPIMG 槽头 |
| `0x04880000` | A 槽内核 FIT |
| `0x04fc0000` | A 槽 SquashFS |

内核和 SquashFS 用同一次构建的产物。打包时按 TPIMG 槽头记录布局，并更新系统数据的校验值。单独升级二级 U-Boot 时，槽头里对应的 U-Boot 校验值也要一起更新。上表是 NAND 数据区的逻辑偏移，编程器文件在每页后还带 OOB。 [分区定义](../openwrt/ipq5018-wma302-partitions.dtsi) · [TPIMG 打包](../pack_openwrt.py) · [整片打包](../build_openwrt_nand.py)

## 板级适配

### 有线与 NSS

四个外部网口经 RTL8367S 交换芯片接入 SoC。移植时补齐 MDIO、交换机 CPU 口和链路配置，再通过 DSA 把面板端口交给 OpenWrt。25.12.6 测试版已通过有线 SSH。带中文 Material 的 6.18.64 整片测试版在路由器本机能打开 LuCI，外部网口当时没有链路，电脑端访问未验收。 [有线适配](../apply_wired.py) · [NSS 适配](../apply_nss.py)

单独的 6.18.64 有线测试版做过一次 NSS 开关对照。LAN 端协商到 100 Mbps，WAN 端是 1 Gbps，同一套接线分别跑了两次下载和两次上传。

| NSS | 下载 | 上传 | 下载时 CPU 占用 | 上传时 CPU 占用 |
| --- | --- | --- | --- | --- |
| 开启 | 86.0–88.5 Mbps | 83.2–83.9 Mbps | 2.4–3.1% | 2.7–2.8% |
| 关闭 | 84.0–87.1 Mbps | 87.7–90.4 Mbps | 23.6–24.2% | 40.2–43.8% |

两组吞吐都受到百兆链路限制。这个条件下，开启 NSS 后最明显的变化是上传时的 CPU 占用从约四成降到不到 3%。

### 双频无线

2.4 GHz 和 5 GHz 分别从本机 ART 取校准数据，5 GHz 使用 QCN6122。第一版在无线固件加载阶段遇到内存分配失败。内核参数加上 `coherent_pool=2M` 后，25.12.6 测试版的两个频段都报了 `AP-ENABLED`。Mesh 版已加入相应的 `wpad` 软件包，双频同时带客户端传输和两台设备实际组 Mesh 还待测试。 [ART 加载脚本](../openwrt/files/etc/hotplug.d/firmware/11-ath11k-caldata-wma302)

## 遇到的问题

### 不接串口就回到 U-Boot

最早的恢复版在每次上电时先开 180 秒网页窗口。后来的 `DirectBoot` 版去掉了这个窗口和二级 U-Boot 的按键中断倒计时，但只要拔掉 USB 转串口，仍会进恢复页。

复现时只接路由器 TX 到转接器 RX，另外接 GND。路由器的 RX 不接转接器，RST 保持松开。串口在二级 U-Boot 初始化后报了这两行，还没调用 `tplboot`。

```text
WMA302: RESET held for 10 s; opening web recovery
Web failsafe UI started
```

二级 U-Boot 的板级配置把 GPIO20 用作 UART RX，恢复逻辑也用 GPIO20 读低有效的 Reset。转接器 TX 接上时，空闲高电平可能改变判定。两线日志确认了恢复条件误触发，板上电平为什么持续为低还没有测量结果。

`ResetRelease` 把恢复条件改成按住约 10 秒后，在随后约 3 秒内松开，并要求松开信号稳定。输入一直为低时，约 13 秒后继续尝试启动选定的系统槽。两个槽的引导都返回失败时，仍可进入网页恢复。修改已通过输入保持高、持续低、提前松开、按时松开和释放抖动五组模拟测试。 [二级 U-Boot 启动代码](../recovery-white/common/main.c)

### 进了 OpenWrt，重启后设置丢失

带 LuCI 的 6.18.64 实机日志显示内核已挂载 SquashFS，随后 `mount_root` 选用了临时 overlay。JFFS2 读取独立配置分区的 OOB 时又报出 `-74`。

```text
mount_root: no usable overlay filesystem found, using tmpfs overlay
jffs2: cannot read OOB for EB at 00dc0000, requested 8 bytes, read 8 bytes, error -74
```

异常位置在 `wma302-overlay` 的第 110 个擦除块，编号从 0 开始，对应 NAND 逻辑偏移 `0x069c0000`。整片文件里这一块是空白，实机读回却有 JFFS2 数据。系统在 RAM overlay 上可以运行，设置会随断电丢失。独立配置区不在 LuCI 升级包的写入范围内，取消「保留设置」也不会擦除它。

## 刷入

### 选包与校验

首次安装可以用编程器整片刷，二级 U-Boot 和 OpenWrt 随整片一并写入。已有白色恢复页的机器也可以分开写引导和系统。

| 文件 | 写入入口 | 用途 |
| --- | --- | --- |
| `WMA302-OpenWrt-6.18.64-DirectBoot-ResetRelease-NAND-raw-test.bin` | SPI NAND 编程器 | 含 OOB 的样机整片测试镜像，可一次写入 A 槽二级 U-Boot 和 OpenWrt。其他机器用各自的原厂备份生成整片。 |
| `WMA302-U-Boot-DirectBoot-ResetRelease-A-slot-test.bin` | 白色恢复页 → U-Boot 升级 → A 槽 `image_2` | 256 KiB，只更新 A 槽二级 U-Boot。已刷 OpenWrt 且遇到上电误进恢复页时，用这个包。 |
| `WMA302-OpenWrt-6.18.64-WiFi-Mesh-NSS-zhCN-Sysupgrade-Bridge-A-slot-test.bin` | 白色恢复页 → 固件升级 → A 槽 `image_2` | 写入带 WMA302 LuCI 升级支持的 OpenWrt，并保留现有二级 U-Boot。 |
| `WMA302-OpenWrt-6.18.64-WiFi-Mesh-NSS-zhCN-sysupgrade-test.bin` | 已运行适配版 OpenWrt → LuCI → 系统 → 备份／升级 | LuCI 升级实验包。 |

刷写前核对 `.sha256`，并把本机的原厂 NAND 备份另存。当前仓库提供源码和打包工具。整片含本机 ART 和工厂参数，样机整片单独保管。

```powershell
Get-FileHash -Algorithm SHA256 .\WMA302-U-Boot-DirectBoot-ResetRelease-A-slot-test.bin
```

```sh
sha256sum -c WMA302-U-Boot-DirectBoot-ResetRelease-A-slot-test.sha256
```

### SPI NAND 编程器整片刷入

样机是 128 MiB SPI NAND，每页 **2048 字节数据 + 64 字节 OOB**。完整 RAW 文件是 **138,412,032 字节（132 MiB）**。整片包含 OpenWrt 和 A 槽配套的二级 U-Boot，保留原厂一级引导、B 槽、本机 ART 和工厂参数。

1. 路由器断电，用支持该颗粒和页布局的编程器，按 RAW/OOB 模式把本机 NAND 读两遍。两份文件都应为 138,412,032 字节，核对 SHA-256 一致后留存原厂备份。
2. 用本机备份、WMA302 二级 U-Boot A 槽包，以及同一批构建的持久启动 FIT 和 SquashFS 生成整片。脚本会校验原厂槽头、B 槽和有关写入区域的 NAND 页。
3. 用同一 RAW/OOB 模式写入整片。写完读回并核对文件大小和 SHA-256。
4. 校验通过后上电，松开 RST，确认选中 A 槽并启动系统。再拔掉串口转接器做一次冷启动。`ResetRelease` 的无串口冷启动和按键恢复仍待实机验收。

下例从仓库根目录运行，文件名按手里的构建产物替换。[整片打包脚本](../build_openwrt_nand.py)

```sh
python3 build_openwrt_nand.py \
  --base wma302-stock-raw-with-oob.bin \
  --slot WMA302-U-Boot-DirectBoot-ResetRelease-A-slot-test.bin \
  --kernel wma302-recovery-kernel.itb \
  --rootfs wma302-recovery-rootfs.squashfs \
  --output wma302-openwrt-raw-with-oob.bin
```

原厂后台直刷和只接网线的首刷仍待验证。

### 已经能进白色恢复页

1. 电脑直连路由器 LAN 口，等链路灯亮。电脑网卡临时设为 `192.168.1.2/24`，网关和 DNS 留空，浏览器打开 `http://192.168.1.1/`。
2. 更新引导时，进入 **U-Boot 升级**，选择 **只写 image_2 · A 槽**，上传 `ResetRelease-A-slot-test.bin`，依次点「上传并校验」「写入 Flash」。若错误信息显示 `expected: FIRMWARE`，切换到 U-Boot 升级页重新上传。
3. 安装系统时，进入 **固件升级**，选 A 槽 `image_2`，上传 `Sysupgrade-Bridge-A-slot-test.bin`，等页面确认写入成功。确认下次启动槽为 A，B 槽留作回退。整个刷写过程保持供电。
4. 确认写入成功后断电再上电，RST 保持松开。首次验收可只接 TX 和 GND，用 `115200 8N1` 记录 `tplboot`、`Starting kernel` 和系统初始化。再完全拔掉转接器做一次冷启动。在本次 6.18.64 端口分配里，`lan2` 是 WAN，管理从 `lan1`、`lan3` 或 `lan4` 进入。
5. 单独验证恢复入口。采用 `ResetRelease` 时，按住 RST 上电，二级 U-Boot 检测到约 10 秒会提示松手。提示后的约 3 秒内松开，再试恢复页。网线测试时可在二级引导开始后计时，时间以串口提示为准。

### 已经运行带升级支持的 OpenWrt

LuCI 入口是 **系统 → 备份／升级 → 刷写固件**。测试时先把重要配置备份到电脑，使用对应的 `sysupgrade-test.bin` 并取消勾选「保留设置」。如果当前固件缺少适配钩子，先通过恢复页刷入上表里的 Bridge 包。

升级脚本会核对机型、启动槽和 MTD 分区位置，依次写入内核、根文件系统和槽头，写入后读回验证。已通过包校验与模拟写入，LuCI 写完后重启的完整流程仍待实测。 [WMA302 升级脚本](../openwrt/sysupgrade/wma302.sh)

## 构建入口

[仓库 README](../README.md) 记录了从 OpenWrt `v25.12.6` 构建基础版的方法。Linux 6.18.64 的 NSS 测试版另用已有 IPQ50xx NSS 驱动的源码树，板级改动和 feed 固定版本写在 [`apply_nss.py`](../apply_nss.py)。复现发布包还需要对应的内核源码提交、完整 `.config` 和 feeds 版本。 [二级 U-Boot 恢复源码](../recovery-white)
