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
	IMAGES :=
	DEVICE_PACKAGES := -kmod-ath11k-ahb -wpad-basic-mbedtls -kmod-qca-nss-dp
endef
TARGET_DEVICES += tplink_wma302
