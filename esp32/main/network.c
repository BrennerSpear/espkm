#include "board_config.h"
#include "network.h"

#include <string.h>
#include "esp_check.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "lwip/ip.h"
#include "lwip/sockets.h"
#include "mbedtls/platform_util.h"
#include "espkm_lwip.h"

#if CONFIG_ESPKM_HID_MOCK
#include "esp_eth.h"
#include "esp_eth_mac_openeth.h"
#else
#include "esp_wifi.h"
#endif
#if CONFIG_ESPKM_TAILSCALE_MICROLINK
#include "esp_netif_sntp.h"
#include "esp_psram.h"
#include "microlink.h"
#if !CONFIG_ML_PACKET_FILTER_ENFORCE || CONFIG_ML_ENABLE_CONFIG_HTTPD || CONFIG_ML_SUBNET_ROUTER || !CONFIG_ML_DERP_VERIFY_CERT
#error "Require tailnet ACLs, verified DERP TLS, no config HTTP or subnet routing"
#endif
#if !CONFIG_ML_CTRL_TLS || !CONFIG_ML_CTRL_TLS_VERIFY_CERT
#error "Require verified TLS for the MicroLink control plane"
#endif
static microlink_t *ml;
static char ml_key[256];
#else
static uint32_t router;
#endif

static EventGroupHandle_t connected;
#define GOT_IP BIT0
static const char *TAG = "private_net";

static void ip_event(void *arg, esp_event_base_t base, int32_t code, void *data)
{
    xEventGroupSetBits(connected, GOT_IP);
}

#if CONFIG_ESPKM_HID_MOCK
static esp_err_t connect_net(nvs_handle_t factory)
{
    esp_netif_config_t net = ESP_NETIF_DEFAULT_ETH();
    esp_netif_t *iface = esp_netif_new(&net);
    if (!iface) return ESP_ERR_NO_MEM;
    eth_mac_config_t mac_opts = ETH_MAC_DEFAULT_CONFIG();
    eth_phy_config_t phy_opts = ETH_PHY_DEFAULT_CONFIG();
    phy_opts.phy_addr = 1;
    phy_opts.reset_gpio_num = -1;
    phy_opts.autonego_timeout_ms = 100;
    esp_eth_mac_t *mac = esp_eth_mac_new_openeth(&mac_opts);
    esp_eth_phy_t *phy = esp_eth_phy_new_dp83848(&phy_opts);
    if (!mac || !phy) return ESP_ERR_NO_MEM;
    esp_eth_config_t cfg = ETH_DEFAULT_CONFIG(mac, phy);
    esp_eth_handle_t driver;
    ESP_RETURN_ON_ERROR(esp_eth_driver_install(&cfg, &driver), TAG, "OpenETH");
    ESP_RETURN_ON_ERROR(esp_netif_attach(iface, esp_eth_new_netif_glue(driver)), TAG, "attach");
    ESP_RETURN_ON_ERROR(esp_event_handler_register(IP_EVENT, IP_EVENT_ETH_GOT_IP, ip_event, NULL),
                        TAG, "events");
    return esp_eth_start(driver);
}
#else
static void wifi_event(void *arg, esp_event_base_t base, int32_t code, void *data)
{
    if (code == WIFI_EVENT_STA_START || code == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(connected, GOT_IP);
        esp_wifi_connect();
    }
}

static esp_err_t connect_net(nvs_handle_t factory)
{
    if (!esp_netif_create_default_wifi_sta()) return ESP_ERR_NO_MEM;
    wifi_init_config_t opts = WIFI_INIT_CONFIG_DEFAULT();
    opts.nvs_enable = 0;
    ESP_RETURN_ON_ERROR(esp_wifi_init(&opts), TAG, "Wi-Fi");
    ESP_RETURN_ON_ERROR(esp_wifi_set_storage(WIFI_STORAGE_RAM), TAG, "Wi-Fi storage");
    ESP_RETURN_ON_ERROR(esp_wifi_set_mode(WIFI_MODE_STA), TAG, "Wi-Fi mode");
    wifi_config_t cfg = {0};
    cfg.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;
    cfg.sta.pmf_cfg.capable = true;
    size_t ssid_len = sizeof(cfg.sta.ssid), psk_len = sizeof(cfg.sta.password);
    esp_err_t err = nvs_get_blob(factory, "ssid", cfg.sta.ssid, &ssid_len);
    if (err == ESP_OK) err = nvs_get_blob(factory, "wifi_psk", cfg.sta.password, &psk_len);
    if (!ssid_len || psk_len < 8) err = ESP_ERR_INVALID_SIZE;
    if (err == ESP_OK) err = esp_wifi_set_config(WIFI_IF_STA, &cfg);
    mbedtls_platform_zeroize(&cfg, sizeof(cfg));
    if (err != ESP_OK) return err;
    ESP_RETURN_ON_ERROR(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_event, NULL),
                        TAG, "Wi-Fi events");
    ESP_RETURN_ON_ERROR(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, ip_event, NULL),
                        TAG, "IP events");
    return esp_wifi_start();
}
#endif

esp_err_t network_start(nvs_handle_t factory)
{
#if !CONFIG_ESPKM_TAILSCALE_MICROLINK
    char ip[16];
    size_t n = sizeof(ip);
    ESP_RETURN_ON_ERROR(nvs_get_str(factory, "router", ip, &n), TAG, "router");
    if (inet_pton(AF_INET, ip, &router) != 1) return ESP_ERR_INVALID_ARG;
    uint32_t addr = ntohl(router);
    if (addr >> 24 != 10 && addr >> 20 != 0xac1 && addr >> 16 != 0xc0a8) return ESP_ERR_INVALID_ARG;
#endif
    ESP_RETURN_ON_ERROR(esp_netif_init(), TAG, "netif");
    ESP_RETURN_ON_ERROR(esp_event_loop_create_default(), TAG, "event loop");
    connected = xEventGroupCreate();
    if (!connected) return ESP_ERR_NO_MEM;
    ESP_RETURN_ON_ERROR(connect_net(factory), TAG, "connect");
    xEventGroupWaitBits(connected, GOT_IP, pdFALSE, pdTRUE, portMAX_DELAY);
#if CONFIG_ESPKM_TAILSCALE_MICROLINK
    if (esp_psram_get_size() < 8 * 1024 * 1024) return ESP_ERR_NO_MEM;
    size_t len = sizeof(ml_key);
    ESP_RETURN_ON_ERROR(nvs_get_str(factory, "ml_key", ml_key, &len), TAG, "missing node key");
    if (strncmp(ml_key, "tskey-auth-", 11)) return ESP_ERR_INVALID_ARG;
    esp_sntp_config_t clock = ESP_NETIF_SNTP_DEFAULT_CONFIG("pool.ntp.org");
    ESP_RETURN_ON_ERROR(esp_netif_sntp_init(&clock), TAG, "clock");
    ESP_RETURN_ON_ERROR(esp_netif_sntp_sync_wait(pdMS_TO_TICKS(30000)), TAG, "time sync");
    microlink_config_t cfg = {
        .auth_key = ml_key, .device_name = "espkm-studio", .enable_stun = true,
        .enable_disco = true, .enable_derp = true, .max_peers = CONFIG_ML_MAX_PEERS,
    };
    ml = microlink_init(&cfg);
    if (!ml) return ESP_FAIL;
    ESP_RETURN_ON_ERROR(microlink_start(ml), TAG, "MicroLink");
    while (!microlink_is_connected(ml)) vTaskDelay(pdMS_TO_TICKS(500));
#endif
    return ESP_OK;
}

static bool permitted(uint32_t source, uint32_t dest)
{
#if CONFIG_ESPKM_TAILSCALE_MICROLINK
    return ml && microlink_is_connected(ml) && (ntohl(source) >> 22) == 0x191 &&
           ntohl(dest) == microlink_get_vpn_ip(ml);
#else
    return router && source == router;
#endif
}

err_t espkm_tcp_input(u16_t port)
{
    if (port != CONFIG_ESPKM_HUMAN_PORT && port != CONFIG_ESPKM_AGENT_PORT) return ERR_OK;
    if (!IP_IS_V4(ip_current_src_addr()) || !IP_IS_V4(ip_current_dest_addr())) return ERR_ABRT;
#if CONFIG_ESPKM_TAILSCALE_MICROLINK
    // Reject a direct packet from Wi-Fi even if it targets the VPN address.
    const struct netif *in = ip_current_input_netif();
    if (!in || in->name[0] != 'w' || in->name[1] != 'g') return ERR_ABRT;
#endif
    return permitted(ip4_addr_get_u32(ip_2_ip4(ip_current_src_addr())),
                     ip4_addr_get_u32(ip_2_ip4(ip_current_dest_addr()))) ? ERR_OK : ERR_ABRT;
}

static bool ipv4(const struct sockaddr_storage *address, uint32_t *out)
{
    if (address->ss_family == AF_INET) {
        *out = ((const struct sockaddr_in *)address)->sin_addr.s_addr;
        return true;
    }
#if CONFIG_LWIP_IPV6
    if (address->ss_family == AF_INET6) {
        const struct in6_addr *v6 = &((const struct sockaddr_in6 *)address)->sin6_addr;
        if (!IN6_IS_ADDR_V4MAPPED(v6)) return false;
        memcpy(out, &v6->s6_addr[12], 4);
        return true;
    }
#endif
    return false;
}

bool network_permitted(int fd)
{
    struct sockaddr_storage addr = {0};
    socklen_t len = sizeof(addr);
    uint32_t src, dst;
    if (getpeername(fd, (struct sockaddr *)&addr, &len) || !ipv4(&addr, &src)) return false;
    len = sizeof(addr);
    return getsockname(fd, (struct sockaddr *)&addr, &len) == 0 && ipv4(&addr, &dst) &&
           permitted(src, dst);
}
