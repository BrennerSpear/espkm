#include "http.h"
#include "pointer.h"

#include <ctype.h>
#include <math.h>
#include <string.h>
#include <strings.h>

#include "board_config.h"
#include "token.h"
#include "mbedtls/platform_util.h"

// No vault, passkey, raw HID transport, or keyboard interface in this translation unit.
static uint8_t expected[32];

static bool authenticated(httpd_req_t *req)
{
    char header[136] = {0};
    bool ok = read_header(req, "Authorization", header, sizeof(header)) &&
              !strncasecmp(header, "Bearer ", 7);
    for (const unsigned char *p = (unsigned char *)header + 7; ok && *p; p++) {
        if (isspace(*p)) ok = false;
    }
    ok = ok && pk_token_matches(header + 7, expected);
    mbedtls_platform_zeroize(header, sizeof(header));
    return ok;
}

static esp_err_t report_state(httpd_req_t *req, const cJSON *body)
{
    const char *state = str_field(body, "state");
    if (!state || (strcmp(state, "locked") && strcmp(state, "unlocked"))) return http_invalid(req);
    mac_state_set(!strcmp(state, "locked"));
    return http_ok(req);
}

static esp_err_t click(httpd_req_t *req, const cJSON *body)
{
    double x = cJSON_GetNumberValue(cJSON_GetObjectItemCaseSensitive(body, "x"));
    double y = cJSON_GetNumberValue(cJSON_GetObjectItemCaseSensitive(body, "y"));
    const cJSON *button = cJSON_GetObjectItemCaseSensitive(body, "button");
    const cJSON *twice = cJSON_GetObjectItemCaseSensitive(body, "double");
    if (!isfinite(x) || !isfinite(y) || x < 0 || x > 1 || y < 0 || y > 1 ||
        (button && !cJSON_IsString(button)) || (twice && !cJSON_IsBool(twice))) return http_invalid(req);
    const char *name = button ? button->valuestring : "left";
    uint8_t mask = !strcmp(name, "left") ? 1 : !strcmp(name, "right") ? 2 :
                   !strcmp(name, "middle") ? 4 : 0;
    if (!mask) return http_invalid(req);
    switch (pointer_click(x, y, mask, cJSON_IsTrue(twice))) {
    case POINTER_OK: return http_ok(req);
    case POINTER_BUSY: return http_error(req, 423, "unlock in progress");
    case POINTER_LIMIT: return http_error(req, 429, "rate limit exceeded");
    default: return http_error(req, 503, "pointer unavailable");
    }
}

static esp_err_t dispatch(httpd_req_t *req)
{
    if (has_header(req, "Origin")) return http_reject(req, 403, "browser origins are not allowed");
    if (req->method == HTTP_GET && !strcmp(req->uri, "/health")) {
        return json_response(req, "200 OK", pointer_ready() ? "{\"hid_ready\":true}" : "{\"hid_ready\":false}");
    }
    bool is_click = !strcmp(req->uri, "/click");
    if (req->method != HTTP_POST || (!is_click && strcmp(req->uri, "/state")))
        return http_reject(req, 404, "not found");
    if (!authenticated(req)) return http_reject(req, 401, "unauthorized");
    cJSON *body = json_body(req, 512);
    if (!body) return http_reject(req, 422, "invalid request body");
    esp_err_t result = is_click ? click(req, body) : report_state(req, body);
    json_wipe(body);
    return result;
}

esp_err_t agent_start(const pk_tls *tls, const uint8_t token_hash[32])
{
    memcpy(expected, token_hash, sizeof(expected));
    return https_listen(tls, CONFIG_ESPKM_AGENT_PORT, dispatch);
}
