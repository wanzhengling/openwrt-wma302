define Device/tplink_wma302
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
	IMAGE/recovery-kernel.itb := append-kernel | check-size 7424k
	IMAGE/recovery-rootfs.squashfs := append-rootfs | check-size 12288k
	DEVICE_PACKAGES := -kmod-qca-nss-dp -wpad-basic-mbedtls kmod-ath11k-ahb \
		ath11k-firmware-ipq5018-qcn6122 wpad-mesh-mbedtls \
		luci-light luci-theme-material
endef
TARGET_DEVICES += tplink_wma302
