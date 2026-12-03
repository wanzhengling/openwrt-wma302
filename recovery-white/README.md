# WMA302 二级 U-Boot 恢复页

这里是 QSDK U-Boot 2016.01 的板级覆盖文件。基础代码来自 [QSDK u-boot-2016](https://git.codelinaro.org/clo/qsdk/oss/boot/u-boot-2016) 和 [chenxin527/uboot-qsdk12.5-build](https://github.com/chenxin527/uboot-qsdk12.5-build)，槽格式与引导过程参考了 [HeRockOne 的 WTA301 移植](https://github.com/HeRockOne/TP-Link-WTA301-OpenWrt/tree/156a1ce4cf62d48093225bf623447136bb174608)。

WMA302 的上电判定在 `common/main.c`，槽选择、TPIMG 解析和写入在 `board/qca/arm/common/`，恢复页在 `failsafe/fsdata/index.html`。本目录需要在对应的 QSDK 源码树内构建。刷写测试结果见[移植记录](../docs/WMA302-OpenWrt-port.md)。

源文件中的许可证及版权声明沿用上游。[GPL v2 全文](../COPYING.GPL-2.0)
