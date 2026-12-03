/*
 * (C) Copyright 2000
 * Wolfgang Denk, DENX Software Engineering, wd@denx.de.
 *
 * SPDX-License-Identifier:	GPL-2.0+
 */

/* #define	DEBUG	*/

#include <common.h>
#include <autoboot.h>
#include <cli.h>
#include <console.h>
#include <version.h>
#if defined(CONFIG_HTTPD)
#include <ipq_api.h>
#if defined(CONFIG_TARGET_IPQ5018_TPLINK_WMA302)
#include <asm/io.h>
#include <watchdog.h>
#endif
#endif

DECLARE_GLOBAL_DATA_PTR;

/*
 * Board-specific Platform code can reimplement show_boot_progress () if needed
 */
__weak void show_boot_progress(int val) {}

#ifndef CONFIG_REDUCE_FOOTPRINT
static void modem_init(void)
{
#ifdef CONFIG_MODEM_SUPPORT
	debug("DEBUG: main_loop:   gd->do_mdm_init=%lu\n", gd->do_mdm_init);
	if (gd->do_mdm_init) {
		char *str = getenv("mdm_cmd");

		setenv("preboot", str);  /* set or delete definition */
		mdm_init(); /* wait for modem connection */
	}
#endif  /* CONFIG_MODEM_SUPPORT */
}

static void run_preboot_environment_command(void)
{
#ifdef CONFIG_PREBOOT
	char *p;

	p = getenv("preboot");
	if (p != NULL) {
# ifdef CONFIG_AUTOBOOT_KEYED
		int prev = disable_ctrlc(1);	/* disable Control C checking */
# endif

		run_command_list(p, -1, 0);

# ifdef CONFIG_AUTOBOOT_KEYED
		disable_ctrlc(prev);	/* restore Control C checking */
# endif
	}
#endif /* CONFIG_PREBOOT */
}
#endif

#if defined(CONFIG_HTTPD) && defined(CONFIG_TARGET_IPQ5018_TPLINK_WMA302)
#define WMA302_RESET_GPIO        20
#define WMA302_RESET_HOLD_MS         10000
#define WMA302_RESET_RELEASE_MS       3000
#define WMA302_RESET_SAMPLE_US       10000
#define WMA302_RESET_RELEASE_SAMPLES     5
#define WMA302_GPIO_CFG_MASK         (0x3f | (1 << 9))
#define WMA302_GPIO_INPUT_PULLUP     3

static bool wma302_reset_requested(void)
{
	ulong started;
	u32 cfg = readl(GPIO_CONFIG_ADDR(WMA302_RESET_GPIO));
	unsigned int released_samples = 0;
	bool requested = false;

	/* GPIO20 is also UART RX. A stuck-low input must not enter recovery. */
	writel((cfg & ~WMA302_GPIO_CFG_MASK) | WMA302_GPIO_INPUT_PULLUP,
	       GPIO_CONFIG_ADDR(WMA302_RESET_GPIO));
	udelay(100);
	started = get_timer(0);

	while (!(readl(GPIO_IN_OUT_ADDR(WMA302_RESET_GPIO)) & 1)) {
		if (get_timer(started) >= WMA302_RESET_HOLD_MS)
			break;
		WATCHDOG_RESET();
		udelay(WMA302_RESET_SAMPLE_US);
	}

	if (get_timer(started) >= WMA302_RESET_HOLD_MS) {
		puts("WMA302: release RESET now to open web recovery\n");
		while (get_timer(started) < WMA302_RESET_HOLD_MS + WMA302_RESET_RELEASE_MS) {
			if (readl(GPIO_IN_OUT_ADDR(WMA302_RESET_GPIO)) & 1) {
				if (++released_samples >= WMA302_RESET_RELEASE_SAMPLES) {
					requested = true;
					break;
				}
			} else {
				released_samples = 0;
			}
			WATCHDOG_RESET();
			udelay(WMA302_RESET_SAMPLE_US);
		}
		if (!requested)
			puts("WMA302: RESET did not release, continuing normal boot\n");
	}

	writel(cfg, GPIO_CONFIG_ADDR(WMA302_RESET_GPIO));
	return requested;
}
#endif

/* We come here after U-Boot is initialised and ready to process commands */
void main_loop(void)
{
	const char *s = NULL;
#if defined(CONFIG_HTTPD) && defined(CONFIG_TARGET_IPQ5018_TPLINK_WMA302)
	bool enter_recovery;
#endif

	bootstage_mark_name(BOOTSTAGE_ID_MAIN_LOOP, "main_loop");

#ifndef CONFIG_SYS_GENERIC_BOARD
	puts("Warning: Your board does not use generic board. Please read\n");
	puts("doc/README.generic-board and take action. Boards not\n");
	puts("upgraded by the late 2014 may break or be removed.\n");
#endif

#ifndef CONFIG_REDUCE_FOOTPRINT
	modem_init();
#ifdef CONFIG_VERSION_VARIABLE
	setenv("ver", version_string);  /* set version variable */
#endif /* CONFIG_VERSION_VARIABLE */
#endif

	cli_init();

#ifndef CONFIG_REDUCE_FOOTPRINT
	run_preboot_environment_command();
#endif

#if defined(CONFIG_UPDATE_TFTP)
	update_tftp(0UL, NULL, NULL);
#endif /* CONFIG_UPDATE_TFTP */

#if defined(CONFIG_HTTPD) && defined(CONFIG_TARGET_IPQ5018_TPLINK_WMA302)
	/* Sample before doing network work so release is measured from startup. */
	enter_recovery = wma302_reset_requested();
#endif
#if defined(CONFIG_HTTPD)
	reload_mibib_from_flash_and_set_default_flash_type_in_9008_mode();
	do_network_check();
#if defined(CONFIG_TARGET_IPQ5018_TPLINK_WMA302)
	setenv("ipaddr", "192.168.1.1");
	setenv("netmask", "255.255.255.0");
	if (enter_recovery) {
		puts("WMA302: RESET held and released; opening web recovery\n");
		run_command("httpd start", 0);
	} else {
		int previous_ctrlc;

		/* RESET is the recovery selector. Serial RX must not stop startup. */
		puts("WMA302: booting selected system slot automatically\n");
		previous_ctrlc = disable_ctrlc(1);
		run_command("tplboot", 0);
		disable_ctrlc(previous_ctrlc);
		puts("WMA302: both system slots failed; opening web recovery\n");
		run_command("httpd start", 0);
	}
	cli_loop();
	return;
#endif
#endif

	s = bootdelay_process();
#ifndef CONFIG_REDUCE_FOOTPRINT
	if (cli_process_fdt(&s))
		cli_secure_boot_cmd(s);
#endif

	autoboot_command(s);

	cli_loop();
}
