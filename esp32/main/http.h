#pragma once

#include "cJSON.h"
#include "esp_http_server.h"
#include <stdbool.h>
#include <stdint.h>

typedef struct {
    const uint8_t *cert;
    size_t cert_len;
    const uint8_t *key;
    size_t key_len;
} pk_tls;

esp_err_t https_listen(const pk_tls *tls, uint16_t port, esp_err_t (*dispatch)(httpd_req_t *));
esp_err_t agent_start(const pk_tls *tls, const uint8_t token_hash[32]);
esp_err_t human_start(const pk_tls *tls, const char *host);

esp_err_t json_response(httpd_req_t *req, const char *status, const char *body);
esp_err_t http_error(httpd_req_t *req, int code, const char *detail);
// Reject before consuming the body. Never let IDF drain a peer-controlled length.
esp_err_t http_reject(httpd_req_t *req, int code, const char *detail);
esp_err_t http_ok(httpd_req_t *req);
esp_err_t http_invalid(httpd_req_t *req);
bool has_header(httpd_req_t *req, const char *name);
bool read_header(httpd_req_t *req, const char *name, char *out, size_t cap);
cJSON *json_body(httpd_req_t *req, size_t limit);
cJSON *json_parse(const char *buf, size_t length);
void json_wipe(cJSON *body);
const char *str_field(const cJSON *object, const char *field);
