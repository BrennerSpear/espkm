#include "board_config.h"
#include "keyboard.h"
#include "pointer.h"
#include "reports.h"

#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

static SemaphoreHandle_t gate;
static atomic_bool inhibited;

static void wait_ms(unsigned ms)
{
    vTaskDelay(pdMS_TO_TICKS(ms));
}

#if CONFIG_ESPKM_HID_MOCK
// Only the QEMU UART receives the structured trace. No network inspection endpoint.
static bool send_frame(pk_device device, const uint8_t *frame, size_t n, unsigned timeout_ms)
{
    (void)timeout_ms;
    char hex[17] = {0};
    for (size_t i = 0; i < n; i++) snprintf(hex + 2 * i, 3, "%02x", frame[i]);
    if (device == PK_KEYBOARD) {
        printf("ESPKM_HID {\"device\":\"keyboard\",\"hex\":\"%s\",\"modifier\":%u,\"key\":%u}\n",
               hex, frame[0], frame[2]);
    } else {
        printf("ESPKM_HID {\"device\":\"pointer\",\"hex\":\"%s\",\"buttons\":%u,\"x\":%u,\"y\":%u}\n",
               hex, frame[0], frame[1] | (frame[2] << 8), frame[3] | (frame[4] << 8));
    }
    fflush(stdout);
    return true;
}

bool pointer_ready(void) { return true; }
bool keyboard_ready(void) { return true; }

#else
#include "esp_mac.h"
#include "tinyusb.h"
#include "tinyusb_default_config.h"
#include "class/hid/hid_device.h"

static const uint8_t config_descriptor[] = {
    TUD_CONFIG_DESCRIPTOR(1, 2, 0, TUD_CONFIG_DESC_LEN + 2 * TUD_HID_DESC_LEN,
                          TUSB_DESC_CONFIG_ATT_REMOTE_WAKEUP, 500),
    TUD_HID_DESCRIPTOR(PK_KEYBOARD, 4, HID_ITF_PROTOCOL_KEYBOARD,
                       sizeof(pk_keyboard_descriptor), 0x81, 8, 5),
    TUD_HID_DESCRIPTOR(PK_POINTER, 5, HID_ITF_PROTOCOL_NONE,
                       sizeof(pk_pointer_descriptor), 0x82, 8, 5),
};
static char serial[13];
static const char *strings[] = {
    "\x09\x04", "ESPKM", "ESPKM", serial, "Boot Keyboard", "Absolute Pointer"
};

const uint8_t *tud_hid_descriptor_report_cb(uint8_t instance)
{
    return instance == PK_KEYBOARD ? pk_keyboard_descriptor :
           instance == PK_POINTER ? pk_pointer_descriptor : NULL;
}

uint16_t tud_hid_get_report_cb(uint8_t instance, uint8_t report_id, hid_report_type_t type,
                               uint8_t *data, uint16_t size)
{
    if (report_id || instance > PK_POINTER || type != HID_REPORT_TYPE_INPUT) return 0;
    uint16_t n = instance == PK_KEYBOARD ? 8 : 6;
    if (size < n) n = size;
    memset(data, 0, n);
    return n;
}

void tud_hid_set_report_cb(uint8_t instance, uint8_t report_id, hid_report_type_t type,
                           const uint8_t *data, uint16_t size)
{
    // Host LED output reports can never trigger input.
    (void)instance; (void)report_id; (void)type; (void)data; (void)size;
}

bool pointer_ready(void) { return tud_mounted() && !tud_suspended(); }
bool keyboard_ready(void) { return tud_mounted(); }

static bool send_frame(pk_device device, const uint8_t *frame, size_t n, unsigned timeout_ms)
{
    int64_t until = esp_timer_get_time() + timeout_ms * 1000LL;
    if (device == PK_KEYBOARD && tud_suspended()) tud_remote_wakeup();
    do {
        if (!tud_mounted()) return false;
        if (tud_hid_n_ready(device) && tud_hid_n_report(device, 0, frame, n)) return true;
        wait_ms(5);
    } while (esp_timer_get_time() < until);
    return false;
}
#endif

static const pk_hid_io io = {send_frame, wait_ms};

esp_err_t hid_start(void)
{
    gate = xSemaphoreCreateMutex();
    if (!gate) return ESP_ERR_NO_MEM;
#if CONFIG_ESPKM_HID_MOCK
    return ESP_OK;
#else
    uint8_t mac[6];
    esp_err_t err = esp_read_mac(mac, ESP_MAC_WIFI_STA);
    if (err != ESP_OK) return err;
    for (int i = 0; i < 6; i++) snprintf(serial + i * 2, 3, "%02X", mac[i]);
    tinyusb_config_t cfg = TINYUSB_DEFAULT_CONFIG();
    cfg.descriptor.full_speed_config = config_descriptor;
    cfg.descriptor.string = strings;
    cfg.descriptor.string_count = sizeof(strings) / sizeof(strings[0]);
    return tinyusb_driver_install(&cfg);
#endif
}

keyboard_result keyboard_unlock_state(bool allow_unknown)
{
    const char *state = mac_state_get();
    if (!strcmp(state, "unlocked")) return KEYBOARD_BLOCKED_UNLOCKED;
    if (strcmp(state, "locked") && !allow_unknown) return KEYBOARD_BLOCKED_UNKNOWN;
    return KEYBOARD_OK;
}

keyboard_result keyboard_unlock(const uint8_t *text, size_t length, bool allow_unknown)
{
    // Block new clicks before waiting for a previous double-click to finish.
    // Keep the mutex for the entire action, even for a 1024-byte password.
    atomic_store(&inhibited, true);
    xSemaphoreTake(gate, portMAX_DELAY);
    keyboard_result result = keyboard_unlock_state(allow_unknown);
    if (result != KEYBOARD_OK) goto done;
    wait_ms(150);
    result = keyboard_unlock_state(allow_unknown);
    if (result != KEYBOARD_OK) goto done;
    if (!pk_wake(&io)) {
        result = KEYBOARD_ERROR;
        goto done;
    }
    result = keyboard_unlock_state(allow_unknown);
    if (result == KEYBOARD_OK && !pk_type(&io, text, length, true)) result = KEYBOARD_ERROR;
done:
    xSemaphoreGive(gate);
    atomic_store(&inhibited, false);
    return result;
}

bool keyboard_lock(void)
{
    xSemaphoreTake(gate, portMAX_DELAY);
    bool ok = pk_lock(&io);
    xSemaphoreGive(gate);
    return ok;
}

pointer_result pointer_click(double x, double y, uint8_t mask, bool twice)
{
    static pk_bucket bucket = PK_BUCKET_INIT;
    if (atomic_load(&inhibited) || xSemaphoreTake(gate, 0) != pdTRUE) return POINTER_BUSY;
    pointer_result result;
    if (atomic_load(&inhibited)) result = POINTER_BUSY;
    else if (!pk_allow_click(&bucket, esp_timer_get_time(), twice)) result = POINTER_LIMIT;
    else result = pk_click(&io, x, y, mask, twice) ? POINTER_OK : POINTER_ERROR;
    xSemaphoreGive(gate);
    return result;
}

static portMUX_TYPE state_lock = portMUX_INITIALIZER_UNLOCKED;
static int64_t state_updated;
static bool state_locked;

void mac_state_set(bool locked)
{
    taskENTER_CRITICAL(&state_lock);
    state_locked = locked;
    state_updated = esp_timer_get_time();
    taskEXIT_CRITICAL(&state_lock);
}

const char *mac_state_get(void)
{
    taskENTER_CRITICAL(&state_lock);
    int64_t stamp = state_updated;
    bool locked = state_locked;
    taskEXIT_CRITICAL(&state_lock);
    if (!pk_state_fresh(stamp, esp_timer_get_time())) return "unknown";
    return locked ? "locked" : "unlocked";
}
