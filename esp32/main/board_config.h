#pragma once

#include "sdkconfig.h"

// Seeed Studio XIAO ESP32S3, ESP32-S3R8 (standard 8 MiB flash model).
#if CONFIG_ESPKM_BOARD_XIAO_ESP32S3
#define ESPKM_BOARD_SKU "113991114"
#if !CONFIG_ESPTOOLPY_FLASHSIZE_8MB || !CONFIG_ESPTOOLPY_FLASHFREQ_80M || \
    (!CONFIG_ESPKM_HID_MOCK && !CONFIG_ESPTOOLPY_FLASHMODE_QIO)
#error "XIAO ESP32S3 requires an 8 MiB 80 MHz QIO flash profile on hardware"
#endif
#if !CONFIG_SPIRAM || !CONFIG_SPIRAM_MODE_OCT || CONFIG_SPIRAM_MODE_QUAD || !CONFIG_SPIRAM_SPEED_80M
#error "XIAO ESP32S3 requires 8 MiB octal PSRAM at 80 MHz"
#endif
#define ESPKM_EXPECTED_PSRAM_BYTES (8U * 1024U * 1024U)

// Fit the included FPC antenna to U.FL before power-up. GPIO38 stays untouched.
#if !defined(CONFIG_ESPKM_ANT_SWITCH_GPIO) || CONFIG_ESPKM_ANT_SWITCH_GPIO != -1
#error "XIAO ESP32S3 has no antenna switch"
#endif
#if CONFIG_ESPKM_LED_GPIO != 21 || !CONFIG_ESPKM_LED_ACTIVE_LOW
#error "XIAO ESP32S3 requires an active-low user LED on GPIO21"
#endif

// D6 and D7 expose UART0. Both production consoles stay disabled.
#define ESPKM_UART0_EXPOSED 1
#define ESPKM_UART0_TX_GPIO 43
#define ESPKM_UART0_RX_GPIO 44
#endif

#ifndef CONFIG_IDF_TARGET_ESP32S3
#error "ESPKM requires an ESP32-S3 with the native OTG data port"
#endif
#if CONFIG_ESPKM_USB_DM_GPIO != 19 || CONFIG_ESPKM_USB_DP_GPIO != 20
#error "The ESP32-S3 internal PHY fixes D- to GPIO19 and D+ to GPIO20"
#endif
#if CONFIG_ESPKM_LED_GPIO == CONFIG_ESPKM_USB_DM_GPIO || CONFIG_ESPKM_LED_GPIO == CONFIG_ESPKM_USB_DP_GPIO
#error "Do not drive a USB pin as an LED"
#endif
#if CONFIG_ESPKM_HUMAN_PORT == CONFIG_ESPKM_AGENT_PORT
#error "ESPKM needs two distinct TLS ports"
#endif
#if !CONFIG_NVS_ENCRYPTION || !CONFIG_NVS_SEC_KEY_PROTECT_USING_HMAC
#error "Encrypted NVS with a pre-provisioned HMAC_UP key is required"
#endif
#if CONFIG_SECURE_BOOT || CONFIG_SECURE_FLASH_ENC_ENABLED
#if CONFIG_ESPKM_HID_MOCK || !CONFIG_SECURE_BOOT_V2_ENABLED || !CONFIG_SECURE_FLASH_ENCRYPTION_MODE_RELEASE
#error "Use Secure Boot v2 and release-mode flash encryption together, on hardware only"
#endif
#if CONFIG_SECURE_BOOT_INSECURE || CONFIG_SECURE_INSECURE_ALLOW_DL_MODE || CONFIG_SECURE_BOOT_ALLOW_JTAG
#error "Refusing insecure debug or ROM download modes"
#endif
#endif
#if CONFIG_ESPKM_HID_MOCK
#if !CONFIG_ETH_USE_OPENETH || !CONFIG_ESP_CONSOLE_UART_DEFAULT || CONFIG_ESPKM_TAILSCALE_MICROLINK
#error "Test HID is exclusive to the QEMU OpenETH + UART build"
#endif
#else
#if CONFIG_ETH_USE_OPENETH || !CONFIG_ESP_CONSOLE_NONE || !CONFIG_ESP_CONSOLE_SECONDARY_NONE
#error "Use sdkconfig.prod.defaults. Both production consoles must be disabled"
#endif
#if CONFIG_USJ_ENABLE_USB_SERIAL_JTAG || CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG_ENABLED
#error "Disable the USB Serial/JTAG peripheral in the hardware profile"
#endif
#if CONFIG_TINYUSB_HID_COUNT != 2
#error "Production requires two independent TinyUSB HID interfaces"
#endif
#if CONFIG_TINYUSB_DEBUG_LEVEL || CONFIG_LOG_MAXIMUM_LEVEL || !CONFIG_ESP_COREDUMP_ENABLE_TO_NONE
#error "Production firmware must disable logging and core dumps"
#endif
#endif

// These IDF options configure the actual bootloader and memory controller.
// Never maintain a second flash/PSRAM size setting in the application.
#define ESPKM_FLASH_SIZE CONFIG_ESPTOOLPY_FLASHSIZE
#ifdef CONFIG_SPIRAM
#define ESPKM_HAS_PSRAM 1
#else
#define ESPKM_HAS_PSRAM 0
#endif
#define ESPKM_LED_GPIO CONFIG_ESPKM_LED_GPIO
#if CONFIG_ESPKM_LED_ACTIVE_LOW
#define ESPKM_LED_ON_LEVEL 0
#else
#define ESPKM_LED_ON_LEVEL 1
#endif
#define ESPKM_USB_DM_GPIO CONFIG_ESPKM_USB_DM_GPIO
#define ESPKM_USB_DP_GPIO CONFIG_ESPKM_USB_DP_GPIO
