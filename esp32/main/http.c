#include "http.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "board_config.h"
#include "esp_https_server.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "lwip/sockets.h"
#include "mbedtls/platform_util.h"
#include "network.h"
#if CONFIG_ESPKM_HID_MOCK
#include "esp_heap_caps.h"
#include "freertos/task.h"
#endif

static esp_err_t serve(httpd_req_t *req)
{
    if (!network_permitted(httpd_req_to_sockfd(req))) return ESP_FAIL;
#if CONFIG_ESPKM_HID_MOCK
    if (!strcmp(req->uri, "/api/status") || !strcmp(req->uri, "/health")) {
        const uint32_t caps = MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT;
        printf("ESPKM_HEAP %s free=%u minimum=%u stack=%u\n", req->uri,
               (unsigned)heap_caps_get_free_size(caps),
               (unsigned)heap_caps_get_minimum_free_size(caps),
               (unsigned)uxTaskGetStackHighWaterMark(NULL));
        fflush(stdout);
    }
#endif
    httpd_resp_set_hdr(req, "X-Content-Type-Options", "nosniff");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    httpd_resp_set_hdr(req, "X-Frame-Options", "DENY");
    httpd_resp_set_hdr(req, "Referrer-Policy", "no-referrer");
    if (req->method == HTTP_GET && req->content_len)
        return http_reject(req, 422, "invalid request body");
    esp_err_t (*dispatch)(httpd_req_t *) = req->user_ctx;
    return dispatch(req);
}

esp_err_t https_listen(const pk_tls *tls, uint16_t port, esp_err_t (*dispatch)(httpd_req_t *))
{
    httpd_ssl_config_t cfg = HTTPD_SSL_CONFIG_DEFAULT();
    cfg.port_secure = port;
    cfg.httpd.ctrl_port = ESP_HTTPD_DEF_CTRL_PORT + (port == CONFIG_ESPKM_HUMAN_PORT ? 1 : 2);
    cfg.httpd.stack_size = 16384;
    cfg.httpd.max_open_sockets = 1;
    cfg.httpd.max_uri_handlers = 1;
    cfg.httpd.recv_wait_timeout = 5;
    cfg.tls_handshake_timeout_ms = 8000;
    cfg.servercert = tls->cert;
    cfg.servercert_len = tls->cert_len;
    cfg.prvtkey_pem = tls->key;
    cfg.prvtkey_len = tls->key_len;
    cfg.httpd.uri_match_fn = httpd_uri_match_wildcard;
    httpd_handle_t handle;
    esp_err_t err = httpd_ssl_start(&handle, &cfg);
    if (err != ESP_OK) return err;
    const httpd_uri_t route = {
        .uri = "/*", .method = HTTP_ANY, .handler = serve, .user_ctx = dispatch,
    };
    err = httpd_register_uri_handler(handle, &route);
    if (err != ESP_OK) httpd_ssl_stop(handle);
    return err;
}

esp_err_t json_response(httpd_req_t *req, const char *status, const char *body)
{
    httpd_resp_set_status(req, status);
    httpd_resp_set_type(req, "application/json");
    return httpd_resp_sendstr(req, body);
}

esp_err_t http_error(httpd_req_t *req, int code, const char *detail)
{
    const char *status;
    switch (code) {
    case 400: status = "400 Bad Request"; break;
    case 401: status = "401 Unauthorized"; break;
    case 403: status = "403 Forbidden"; break;
    case 404: status = "404 Not Found"; break;
    case 409: status = "409 Conflict"; break;
    case 422: status = "422 Unprocessable Entity"; break;
    case 423: status = "423 Locked"; break;
    case 429: status = "429 Too Many Requests"; break;
    case 503: status = "503 Service Unavailable"; break;
    default: status = "500 Internal Server Error"; break;
    }
    // Only fixed messages, never fragments of the request or underlying errors.
    char json[160];
    snprintf(json, sizeof(json), "{\"detail\":\"%s\"}", detail);
    return json_response(req, status, json);
}

esp_err_t http_reject(httpd_req_t *req, int code, const char *detail)
{
    if (!req->content_len) return http_error(req, code, detail);
    httpd_resp_set_hdr(req, "Connection", "close");
    http_error(req, code, detail);
    // IDF skips httpd_req_delete() and its remaining_len drain on handler failure.
    return ESP_FAIL;
}

esp_err_t http_ok(httpd_req_t *req)
{
    return json_response(req, "200 OK", "{\"ok\":true}");
}

esp_err_t http_invalid(httpd_req_t *req)
{
    return http_error(req, 422, "invalid request body");
}

bool has_header(httpd_req_t *req, const char *name)
{
    char tmp[1];
    return httpd_req_get_hdr_value_str(req, name, tmp, sizeof(tmp)) != ESP_ERR_NOT_FOUND;
}

bool read_header(httpd_req_t *req, const char *name, char *out, size_t cap)
{
    size_t n = httpd_req_get_hdr_value_len(req, name);
    return n && n < cap && httpd_req_get_hdr_value_str(req, name, out, cap) == ESP_OK &&
           strlen(out) == n;
}

static bool unique_keys(const cJSON *node)
{
    const cJSON *item;
    cJSON_ArrayForEach(item, node) {
        if (item->string) {
            for (const cJSON *p = node->child; p != item; p = p->next) {
                if (!strcmp(item->string, p->string)) return false;
            }
        }
        if (item->child && !unique_keys(item)) return false;
    }
    return true;
}

// Bound nesting and token count BEFORE cJSON recursively allocates nodes.
// Reject embedded NULs that could otherwise change the meaning of signed strings.
cJSON *json_parse(const char *buf, size_t length)
{
    bool quoted = false;
    unsigned depth = 0, parts = 0;
    for (size_t i = 0; i < length; i++) {
        unsigned char ch = buf[i];
        if (ch == 0 || (ch < 32 && (quoted || (ch != '\t' && ch != '\r' && ch != '\n'))))
            return NULL;
        if (quoted && ch == '\\') {
            if (++i == length || !buf[i] ||
                (length - i >= 5 && !memcmp(buf + i, "u0000", 5))) return NULL;
        } else if (ch == '"') quoted = !quoted;
        else if (!quoted) {
            if (ch == '{' || ch == '[') {
                if (++depth > 8) return NULL;
                parts++;
            } else if (ch == '}' || ch == ']') {
                if (!depth) return NULL;
                depth--;
            } else if (ch == ',') parts++;
        }
        if (parts > 80) return NULL;
    }
    if (quoted || depth || buf[length] != 0) return NULL;
    cJSON *obj = cJSON_ParseWithLengthOpts(buf, length + 1, NULL, true);
    if (!cJSON_IsObject(obj) || !unique_keys(obj)) {
        json_wipe(obj);
        return NULL;
    }
    return obj;
}

static void stop_body_read(void *arg)
{
    // Interrupt a blocking TLS read, leaving the write side open for the 422.
    shutdown((int)(intptr_t)arg, SHUT_RD);
}

cJSON *json_body(httpd_req_t *req, size_t limit)
{
    size_t n = req->content_len;
    if (!n || n > limit) return NULL;
    char *raw = malloc(n + 1);
    if (!raw) return NULL;
    // A socket timeout is per recv(), including reads within a single TLS record.
    const int64_t budget_us = 5000000;
    const int64_t deadline = esp_timer_get_time() + budget_us;
    const esp_timer_create_args_t args = {
        .callback = stop_body_read, .arg = (void *)(intptr_t)httpd_req_to_sockfd(req),
        .name = "body_read",
    };
    esp_timer_handle_t timer;
    if (esp_timer_create(&args, &timer) != ESP_OK) {
        free(raw);
        return NULL;
    }
    bool started = esp_timer_start_once(timer, budget_us) == ESP_OK;
    size_t used = 0;
    while (started && used < n && esp_timer_get_time() < deadline) {
        int r = httpd_req_recv(req, raw + used, n - used);
        if (r <= 0) break;
        used += r;
    }
    // Join the callback before the server can reuse this socket descriptor.
    esp_timer_stop_blocking(timer, portMAX_DELAY);
    esp_timer_delete(timer);
    raw[n] = 0;
    cJSON *obj = used == n && esp_timer_get_time() < deadline ? json_parse(raw, n) : NULL;
    mbedtls_platform_zeroize(raw, n + 1);
    free(raw);
    return obj;
}

static void wipe_values(cJSON *item)
{
    for (; item; item = item->next) {
        if (item->valuestring) mbedtls_platform_zeroize(item->valuestring, strlen(item->valuestring));
        if (item->child) wipe_values(item->child);
    }
}

void json_wipe(cJSON *body)
{
    wipe_values(body);
    cJSON_Delete(body);
}

const char *str_field(const cJSON *object, const char *field)
{
    return cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(object, field));
}
