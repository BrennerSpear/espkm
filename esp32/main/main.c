#include "board_config.h"
#include "http.h"
#include "keyboard.h"
#include "storage.h"
#include "network.h"
#include <stdlib.h>
#include "driver/gpio.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_psram.h"
#include "esp_system.h"
#include "mbedtls/platform_util.h"

static esp_err_t start(nvs_handle_t factory)
{
    char host[PK_MAX_HOST + 1];
    size_t len = sizeof(host);
    uint8_t hash[32];
    uint8_t *cert = NULL, *key = NULL;
    size_t cert_len = 0, key_len = 0;
    esp_err_t err = nvs_get_str(factory, "host", host, &len);
    if (err == ESP_OK) err = provision_blob(factory, "agent_hash", hash, sizeof(hash));
    if (err == ESP_OK) err = vault_init(factory, host);
    if (err == ESP_OK) err = hid_start();
    if (err == ESP_OK) err = network_start(factory);
    if (err == ESP_OK) err = provision_pem(factory, "tls_cert", &cert, &cert_len);
    if (err == ESP_OK) err = provision_pem(factory, "tls_key", &key, &key_len);
    pk_tls tls = {cert, cert_len, key, key_len};
    if (err == ESP_OK) err = human_start(&tls, host);
    if (err == ESP_OK) err = agent_start(&tls, hash);
    // esp_https_server makes its own internal copies on start.
    if (key) mbedtls_platform_zeroize(key, key_len);
    free(key);
    free(cert);
    return err;
}

void app_main(void)
{
#if CONFIG_ESPKM_LED_GPIO >= 0
    // Preload the inactive level before enabling output. Keep it off until
    // the vault, USB transport, network and both HTTPS listeners have started.
    ESP_ERROR_CHECK(gpio_set_level(ESPKM_LED_GPIO, !ESPKM_LED_ON_LEVEL));
    ESP_ERROR_CHECK(gpio_set_direction(ESPKM_LED_GPIO, GPIO_MODE_OUTPUT));
#endif
#ifdef ESPKM_EXPECTED_PSRAM_BYTES
    ESP_ERROR_CHECK(esp_psram_get_size() == ESPKM_EXPECTED_PSRAM_BYTES ? ESP_OK : ESP_ERR_INVALID_SIZE);
#endif
    nvs_handle_t factory;
    ESP_ERROR_CHECK(storage_init(&factory));
    ESP_ERROR_CHECK(start(factory));
    nvs_close(factory);
#if CONFIG_ESPKM_LED_GPIO >= 0
    ESP_ERROR_CHECK(gpio_set_level(ESPKM_LED_GPIO, ESPKM_LED_ON_LEVEL));
#endif
#if CONFIG_ESPKM_HID_MOCK && CONFIG_ESPKM_BOARD_XIAO_ESP32S3
    ESP_LOGI("espkm", "XIAO ESP32S3 octal PSRAM=%u LED GPIO%d set=%d ant_switch=%d",
             (unsigned)esp_psram_get_size(), ESPKM_LED_GPIO, ESPKM_LED_ON_LEVEL,
             CONFIG_ESPKM_ANT_SWITCH_GPIO);
#endif
#if CONFIG_ESPKM_HID_MOCK
    ESP_LOGI("espkm", "ESPKM ready internal=%u psram=%u",
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
#endif
}
