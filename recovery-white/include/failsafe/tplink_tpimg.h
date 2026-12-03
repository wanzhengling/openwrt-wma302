// SPDX-License-Identifier: GPL-2.0
/*
 * TP-Link 双镜像（A/B 槽）固件头 —— 解析与重签
 *
 * 适用：TP-Link WMA302 (IPQ5018)，以及任何用同一套 level-1 双镜像校验的机型。
 *
 * 头的语义全部来自一级 u-boot 反汇编（work/out-final/asmcmp/level1_flat.bin,
 * vaddr 0x4a920000），不是猜的：
 *
 *   checkFirmwarePartition 0x4a960ffc —— 只校验 6 个字段，然后 bx lr：
 *       +0x48 uboot 槽偏移   +0x4c uboot 槽长度
 *       +0x50 本头偏移       +0x54 本头长度
 *       +0x58 kernel 偏移    +0x60 rootfs 偏移
 *   任何一项不符 -> 该槽判为无效。
 *
 *   checkImage 0x4a961298 —— 两个 item：
 *       item2: md5(flash[+0x48 .. +0x48+0x4c])          与 +0x90 比对
 *       item3: md5(flash[+0x58 .. +0x58+0x5c]         即 kernel 区，
 *                  ‖ flash[+0x60 .. +0x60+0x64])      即 rootfs 前段
 *              与 +0xa0 比对
 *
 * 由此得到两条容易被弄错的事实（已在真机上逐字节验证）：
 *
 *   1) +0x5c 是「kernel 区长度」（含尾部 0xFF 补齐到 0x20000 的整数倍），
 *      不是 kernel 文件大小。
 *   2) +0x64 是「参与 md5 校验的 rootfs 长度」，**小于** rootfs 槽大小。
 *      本板槽是 0xC00000，但原厂与 OpenWrt 的 +0x64 都是 0xB00000 ——
 *      后 1 MiB 是 rootfs_data/UBI 起点，会被运行时覆写，所以不参与校验。
 *
 * 工作目录里 work/mk_op_pack.py 生成的三件套就是按这个语义造的，
 * 用它算出的 md5 与一级一致（实测 +0xa0 = md5(kernel ‖ rootfs[:0xb00000])）。
 */

#ifndef __TPLINK_TPIMG_H__
#define __TPLINK_TPIMG_H__

#include <common.h>

/* ---- 头上各字段的偏移 ---- */
#define TPIMG_F_UBOOT_OFF       0x48
#define TPIMG_F_UBOOT_LEN       0x4c
#define TPIMG_F_TPHDR_OFF       0x50
#define TPIMG_F_TPHDR_LEN       0x54
#define TPIMG_F_KERNEL_OFF      0x58
#define TPIMG_F_KERNEL_LEN      0x5c
#define TPIMG_F_ROOTFS_OFF      0x60
#define TPIMG_F_ROOTFS_VERIFY   0x64
#define TPIMG_F_MD5_UBOOT       0x90    /* md5(u-boot 槽)，16 字节 */
#define TPIMG_F_MD5_PAYLOAD     0xa0    /* md5(kernel 区 ‖ rootfs 前段)，16 字节 */

#define TPIMG_HDR_LEN           0x20000
#define TPIMG_ERASE_BLOCK       0x20000

/* 头 magic：00 00 01 00 55 aa 9d d1（前 8 字节，逐字节比较） */
extern const u8 tpimg_magic[8];

/* ---- WMA302 A 槽几何（真机备份 + 反汇编实证） ---- */
#define WMA302_UBOOT_OFF        0x04700000u
#define WMA302_UBOOT_LEN        0x00040000u
#define WMA302_TPHDR_OFF        0x04800000u
#define WMA302_TPHDR_LEN        0x00020000u
#define WMA302_KERNEL_OFF       0x04880000u
#define WMA302_ROOTFS_OFF       0x04FC0000u
#define WMA302_ROOTFS_SLOT      0x00C00000u
#define WMA302_KERNEL_MAX       (WMA302_ROOTFS_OFF - WMA302_KERNEL_OFF)  /* 0x740000 */
#define WMA302_VERIFY_MIN       0x00B00000u
#define WMA302_VERIFY_MAX       WMA302_ROOTFS_SLOT

/* ---- WMA302 B 槽几何（image_1，物理 0x0700000 起） ----
 *
 * 与 A 槽**内部布局完全相同**，只是整体平移 -0x4000000：
 *
 *      uboot → tphdr   +0x00100000
 *      tphdr → kernel  +0x00080000
 *      kernel → rootfs +0x00740000
 *
 * 所以 kernel 窗口宽度（0x740000）、rootfs 槽大小（0xC00000）、
 * 参与校验的 rootfs 长度（0xB00000）四条约束两槽一模一样，不必分别定义。
 * 实测依据：/proc/mtd 的 normal_boot_bak / firmware_bak / kernel_bak /
 * rootfs_bak 四段起止，与 work/backup/flash_full_128M.bin 交叉核对过。
 */
#define WMA302_B_UBOOT_OFF      0x00700000u
#define WMA302_B_UBOOT_LEN      0x00040000u
#define WMA302_B_TPHDR_OFF      0x00800000u
#define WMA302_B_TPHDR_LEN      0x00020000u
#define WMA302_B_KERNEL_OFF     0x00880000u
#define WMA302_B_ROOTFS_OFF     0x00FC0000u
#define WMA302_B_KERNEL_MAX     (WMA302_B_ROOTFS_OFF - WMA302_B_KERNEL_OFF)
/* 编译期自检：两条窗口宽度必须相等，不等就说明常量抄错了 */
#if WMA302_B_KERNEL_MAX != WMA302_KERNEL_MAX
#error "B slot kernel window != A slot kernel window: check WMA302_B_* constants"
#endif

/* 一块 flash 上能出现的镜像总长上限（头 + 内核区 + rootfs 槽） */
#define WMA302_IMAGE_MAX        (TPIMG_HDR_LEN + WMA302_KERNEL_MAX + WMA302_ROOTFS_SLOT)

struct tpimg_info {
	u32 uboot_off, uboot_len;
	u32 tphdr_off, tphdr_len;
	u32 kernel_off, kernel_len;
	u32 rootfs_off;
	u32 rootfs_verify_len;   /* = 头上 +0x64，参与 md5 的长度 */
	ulong rootfs_len;        /* 上传文件里实际带的 rootfs 字节数 */
	ulong rootfs_write_len;  /* 实际写入长度（对齐到擦除块） */
	const u8 *kernel;
	const u8 *rootfs;
	int target_slot;         /* 1 = image_1(B 槽) / 2 = image_2(A 槽) */
};

/* ==================== 槽几何表 ====================
 *
 * 两个槽各有四个地址，包的**内容**与槽无关，只有「写到哪 + 头怎么重签」跟着槽走。
 * 有了这张表，同一个固件包能写进任意一槽，不必为每个槽单独做一个包。
 */
struct tpimg_slot_geo {
	const char *name;
	u32 uboot_off;
	u32 tphdr_off;
	u32 kernel_off;
	u32 rootfs_off;
};

/* id: 1 = image_1（B 槽 0x0700000）/ 2 = image_2（A 槽 0x4700000）
 * 其它值返回 NULL。 */
const struct tpimg_slot_geo *tpimg_slot_by_id(int id);

/* 按 kernel 偏移反查是哪个槽（旧包兼容用：包自己声明了写到哪）。 */
const struct tpimg_slot_geo *tpimg_slot_by_kernel(u32 kernel_off);

/* 把 info 的四个几何字段改写成「目标槽」的值，并置 info->target_slot。
 *
 * 只有在 info 的几何已经通过白名单（A 或 B）之后才能调；任何别的值都不接受。
 * 这是「同一个包能写进任意一槽」的唯一实现点 —— 包内容与槽无关，
 * 只有写到哪、头怎么重签跟着槽走。
 */
int tpimg_apply_target(struct tpimg_info *info, int slot);

/* firmware 页的「写入目标」：
 *   TPIMG_FW_TARGET_AS_IS   按包里 kernel/rootfs 声明的槽（旧行为，A 槽）
 *   TPIMG_FW_TARGET_IMAGE1  强制写 image_1（B 槽）
 *   TPIMG_FW_TARGET_IMAGE2  强制写 image_2（A 槽）
 * 由 failsafe/modules/upgrade.c 在 /upload 阶段按前端表单设定。 */
#define TPIMG_FW_TARGET_AS_IS   0
#define TPIMG_FW_TARGET_IMAGE1  1
#define TPIMG_FW_TARGET_IMAGE2  2
extern int tpimg_firmware_target;
extern int tpimg_last_written_slot;

/*
 * 解析 + 自检上传的 TP 镜像。
 * 返回 0 成功；-1 失败并把简短原因写进 *err（供 JSON 输出用），
 * 详细信息已经 printf 到串口。
 *
 * 上传布局（唯一接受的形式）：
 *      [0x20000 头][kernel 区 kernel_len 字节][rootfs rootfs_len 字节]
 *      总长度 = 0x20000 + kernel_len + rootfs_len
 */
int tpimg_parse(const void *addr, ulong size, struct tpimg_info *info,
		const char **err);

/*
 * 解析 TP-Link **官网原包**（易展容器，magic 55aa4c5e）。
 *
 * 用途：让网页刷机也能吃官网下载的原厂固件，不用先在 PC 上用
 * work/out-final/mk_pack_from_factory.py 转一次。
 *
 * 包内布局（实测 work/out-final/fw_202.bin，2.0.2）：
 *     0x000200  LZMA-Alone 原厂 u-boot（本函数不写这个，也不校验它）
 *     0x060200  kernel FIT
 *     0x460200  rootfs squashfs
 *
 * 成功时填好的 info 与 tpimg_parse() 的产出**语义完全一致**，
 * 所以后续 tpimg_build_header()/tpimg_write() 无需任何改动。
 * 唯一差别：kernel_len 固定为 0x400000（包内 kernel 窗口），
 * 保证 kernel‖rootfs 在内存里连续（build_header 算 md5 靠这个前提）。
 */
int tpimg_parse_factory(const void *addr, ulong size, struct tpimg_info *info,
			const char **err);

/*
 * 生成要写进 flash 的头：
 *   以**目标槽**现行的头为底本，只改 +0x5c / +0x64 / +0xa0 / +0x90，其余原样保留。
 *
 * 目标槽（由 tpimg_firmware_target 选）与包声明的槽不一致时，几何字段
 * (+0x48/+0x4c/+0x50/+0x54/+0x58/+0x60) 一并改写成目标槽的地址 ——
 * 这就是「同一个包写进任意一槽」的实现点。
 *
 * +0x90 不再「沿用现行头」，而是**现场读目标槽的 u-boot 区算 md5**：
 * 跨槽写入时现行头的 +0x90 描述的是另一个槽的 u-boot，直接沿用会把
 * 目标槽重签成错的摘要，一级 u-boot 会判它无效。
 *
 * out 必须指向 TPIMG_HDR_LEN 字节的可写缓冲。
 */
int tpimg_build_header(const struct tpimg_info *info, u8 *out,
		const char **err);

/* 生成写入命令并执行（供 web failsafe 与 tplflash 命令共用） */
int tpimg_write(const struct tpimg_info *info, u8 *hdr_buf);

/* ==================== 二级 u-boot 槽（0x4700000） ====================
 *
 * 为什么需要专门一套：一级 u-boot 把 0x4700000 的 0x40000 字节整块当
 * LZMA-Alone 流解压到 0x49900000（cap 0xa0000）后直接 blx。所以槽里必须
 * 是「压缩过的 u-boot.bin + 0xFF 补齐」，不能是裸 u-boot.bin（538KB 也
 * 根本装不进 256KB 的槽）。一级对解压失败**没有**裸镜像回退：它会打一行
 * 就照样 blx 过去。因此：
 *   - 上传给网页的文件 = 已压好的 0x40000 槽镜像（由 work/mk_uboot_slot.py 生成）
 *   - 板子这边用自带的 LZMA 解码器把它解一遍做校验（能解出合法 u-boot 才写）
 *   - 写之前先确认 image_1 备用槽是好的，不然一旦新镜像坏了就没退路
 */

#define TPIMG_UBOOT_SLOT_ADDR   0x04700000u  /* image_2（我们） */
#define TPIMG_UBOOT_SLOT_LEN    0x00040000u
#define TPIMG_UBOOT_DEC_CAP     0x000A0000u  /* 一级的解压上限 655360 */
#define TPIMG_UBOOT_DEC_ADDR    0x49900000u  /* 一级的解压目标 */

/* image_1（原厂备用槽）：hdr 0x800000 / uboot 0x700000 */
#define TPIMG_B_SLOT_ADDR       0x00700000u
#define TPIMG_B_HDR_ADDR        0x00800000u

/* 校验上传的槽镜像。返回 0 = 可以写。 */
int tpimg_uboot_validate(const void *addr, ulong size, const char **err);

/* 写入 u-boot 槽并重签 +0x90。hdr_buf 需 0x20000 字节。
 *
 * 写哪几个槽由 tpimg_uboot_target 决定（网页刷机时前端可选）：
 *   TPIMG_UBOOT_TARGET_BOTH  两槽都写（默认，双槽冗余的前提）
 *   TPIMG_UBOOT_TARGET_IMAGE1 只写 image_1（立即生效，因为一级先验它）
 *   TPIMG_UBOOT_TARGET_IMAGE2 只写 image_2（备槽，当前不生效）
 */
#define TPIMG_UBOOT_TARGET_BOTH    0
#define TPIMG_UBOOT_TARGET_IMAGE1  1
#define TPIMG_UBOOT_TARGET_IMAGE2  2
extern int tpimg_uboot_target;

int tpimg_uboot_write(const void *addr, u8 *hdr_buf, const char **err);

/* 全分区自检：A/B 两个槽、两个头、kernel/rootfs 的 md5 全对一遍。
 * 返回 0 表示全部一致；非 0 表示有项不符（已 printf 到串口）。*/
int tpimg_selfcheck(void);

/* ---- 静默版槽位状态（给网页的 /sysinfo/tplink 用）----
 *
 * 与 tpimg_selfcheck() 的区别：不往串口打任何东西，逐项填结构体，
 * 让前端自己决定怎么显示。耗时约 1~2 秒（读 2×128K 头 + 2×256K 槽 +
 * 两次 LZMA 解码），只在页面加载/点「重新检测」时调，不做轮询。
 */
struct tpimg_slot_state {
	u8   hdr_ok;		/* 头可读、magic 对、几何字段描述的就是这个槽 */
	u8   md5_match;		/* 槽内容 md5 == 头 +0x90 */
	u8   decode_ok;		/* 槽里的 LZMA 能解出合法 u-boot */
	u8   oom;		/* decode_ok==0 是因为 malloc 失败（不是镜像坏） */
	char md5[36];		/* 头 +0x90 的 md5，十六进制字符串 */
};

struct tpimg_status {
	struct tpimg_slot_state slot[2];	/* [0]=image_1  [1]=image_2 */
	u8   boot_flag_ok;	/* boot_flag 魔数对 */
	u32  boot_flag_slot;	/* boot_flag 里的槽号（1/2），0=未知 */
	s8   fw_slot;		/* 内核+rootfs 实际来自哪个槽：1/2，0=都不可用 */
};

int tpimg_get_status(struct tpimg_status *st);

/* ---- 从 TP 槽启动内核 ----
 *
 * 原厂 kernel 的 /chosen/bootargs 只有 “console=ttyMSM0,115200,n8 rw init=/init”
 * （从 work/backup/mtd5_kernel.bin 里挖出来的），**没有 root=**：
 * 原厂布局是裸 kernel + 裸 squashfs，内核自己的 init 找并挂载 rootfs。
 * 所以启动不需要 UBI，只要 nand read + bootm。
 *
 * ★ 不要照抄原厂的 init=/init（实测定案，2026-11-03）
 *   原厂 rootfs 里有 /init（OpenWrt 系老布局），但我们跑的 OpenWrt 主线
 *   rootfs 只有 /sbin/init，没有 /init。硬写 init=/init 会让内核走到
 *       Run /init as init process
 *       Kernel panic - not syncing: Requested init /init failed (error -2)
 *   因为 kernel_init() 对 cmdline 指定的 init 失败是直接 panic，不 fallback。
 *   故此处不指定 init=，让内核用默认搜索顺序
 *   (/sbin/init, /etc/init, /bin/init, /bin/sh)。原厂和 OpenWrt 都有
 *   /sbin/init，两边都能启动。
 *
 * bootargs 可通过环境变量 tplbootargs 覆盖（OpenWrt 等镜像需要不同的串）。
 *   注意：tplbootargs 只存在 RAM 里，reset 即丢；要持久化只能改这里重编。
 * 返回 0 = 已成功 bootm（不会返回）；非 0 = 没启动起来，调用方继续走 failsafe。
 */
int tpimg_boot_slot(void);
int tpimg_selected_boot_slot(void);

/* 内核读入的内存地址与可覆盖的默认 bootargs */
#define TPIMG_BOOT_LOAD_ADDR    0x44000000u
#define TPIMG_BOOT_ARGS_DEFAULT \
	"console=ttyMSM0,115200,n8 rw rootwait"
/* ---- 切启动槽（写 boot_flag） ----
 *
 * boot_flag 分区（物理 0x04000000 / 0x20000）首 8 字节 = 魔数 55aa4246 +
 * 槽号（大端 u32）。一级 u-boot 只按这个值挑一段二级 u-boot 去验、去执行，
 * 而每段二级 u-boot 又只启动自己那一段的 kernel/rootfs —— 所以「切系统」
 * 就等价于改这 4 个字节。这是网页控制台能一键切 A/B 槽的唯一机制，
 * 不需要任何用户态脚本。
 *
 *   slot = 1  → image_1（B 槽：u-boot 0x0700000 / kernel 0x0880000 /
 *                       rootfs 0x0FC0000，通常放原厂固件）
 *   slot = 2  → image_2（A 槽：u-boot 0x4700000 / kernel 0x4880000 /
 *                       rootfs 0x4FC0000，通常放 OpenWrt）
 *
 * 其它值一律拒绝（返回非 0），不写 flash。
 *
 * 实现是「整块 0x20000 读出 → 只改第 4~7 字节 → erase → write → 换缓冲回读」：
 * 保留原厂在这一块里可能存在的其它字段，且回读不与写入源共用内存（避免同源自证）。
 *
 * 返回 0 = 已写入并回读核对通过。**不改动用哪一段启动，reset 之后才生效。**
 */
int tpimg_write_boot_flag(int slot);

/* boot_flag 分区大小（写入时整块写，不做部分写） */
#define TPIMG_BOOT_FLAG_LEN	0x00020000u
#endif /* __TPLINK_TPIMG_H__ */
