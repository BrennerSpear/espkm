#include "http.h"

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "board_config.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "keyboard.h"
#include "mbedtls/base64.h"
#include "mbedtls/platform_util.h"
#include "pointer.h"
#include "storage.h"

extern const char ui_start[] asm("_binary_index_html_start");
static char origin[PK_MAX_ORIGIN + 1];
static char rp[PK_MAX_HOST + 1];
static pk_challenges challenges;
static char policy[320];

// Hash the exact embedded bytes once. A UI edit cannot silently break the CSP.
static bool inline_hash(const char *start, const char *end, char out[45])
{
    const char *p = strstr(ui_start, start);
    if (!p) return false;
    p += strlen(start);
    const char *q = strstr(p, end);
    uint8_t digest[32];
    size_t n;
    return q && !strstr(q, start) && pk_sha256(p, q - p, digest) &&
           !mbedtls_base64_encode((uint8_t *)out, 45, &n, digest, sizeof(digest)) && n == 44;
}

static bool init_policy(void)
{
    char script[45], style[45];
    if (!inline_hash("<script>", "</script>", script) || !inline_hash("<style>", "</style>", style))
        return false;
    int n = snprintf(policy, sizeof(policy),
        "default-src 'none'; connect-src 'self'; script-src 'sha256-%s'; style-src 'sha256-%s'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'", script, style);
    return n > 0 && n < sizeof(policy);
}

static uint64_t now(void) { return esp_timer_get_time() / 1000000; }

static esp_err_t unavailable(httpd_req_t *req)
{
    return http_error(req, 503, "service unavailable");
}

static esp_err_t status(httpd_req_t *req)
{
    char body[800];
    int n = snprintf(body, sizeof(body),
        "{\"configured\":%s,\"passkey_count\":%u,\"hid_ready\":%s,\"has_bootstrap_token\":%s,"
        "\"mac_state\":\"%s\",\"rp_id\":\"%s\",\"origin\":\"%s\"}",
        vault_count() ? "true" : "false", vault_count(), keyboard_ready() ? "true" : "false",
        vault_pending() ? "true" : "false", mac_state_get(), rp, origin);
    if (n < 0 || n >= sizeof(body)) return unavailable(req);
    return json_response(req, "200 OK", body);
}

static esp_err_t options(httpd_req_t *req, const char *action)
{
    bool enroll = !strcmp(action, "enroll");
    uint8_t nonce[16], challenge[PK_CHALLENGE_SIZE];
    char encoded[60];
    esp_fill_random(nonce, sizeof(nonce));
    if (!pk_issue(&challenges, origin, action, now(), nonce, challenge) ||
        !pk_b64_encode(challenge, sizeof(challenge), encoded, sizeof(encoded))) return unavailable(req);

    size_t capacity = 1024 + 1420 * vault_count();
    char *buf = malloc(capacity);
    if (!buf) return unavailable(req);
    esp_err_t result = ESP_FAIL;
    const char *create =
        "{\"options\":{\"challenge\":\"%s\",\"rp\":{\"id\":\"%s\",\"name\":\"ESPKM\"},"
        "\"user\":{\"id\":\"ZXNwa20\",\"name\":\"espkm\",\"displayName\":\"ESPKM\"},"
        "\"pubKeyCredParams\":[{\"type\":\"public-key\",\"alg\":-7}],\"timeout\":60000,"
        "\"authenticatorSelection\":{\"userVerification\":\"required\",\"residentKey\":\"preferred\"},"
        "\"attestation\":\"none\",\"excludeCredentials\":[";
    const char *get =
        "{\"options\":{\"challenge\":\"%s\",\"rpId\":\"%s\",\"timeout\":60000,"
        "\"userVerification\":\"required\",\"allowCredentials\":[";
    int written = snprintf(buf, capacity, enroll ? create : get, encoded, rp);
    if (written < 0 || written >= capacity) goto done;
    size_t pos = written;
    for (unsigned i = 0; i < vault_count(); i++) {
        const pk_passkey *pk = &vault_entry(i)->passkey;
        char id[1365];
        if (!pk_b64_encode(pk->id, pk->id_len, id, sizeof(id))) goto done;
        written = snprintf(buf + pos, capacity - pos, "%s{\"type\":\"public-key\",\"id\":\"%s\"}",
                           i ? "," : "", id);
        if (written < 0 || written >= capacity - pos) goto done;
        pos += written;
    }
    if (pos + 4 > capacity) goto done;
    memcpy(buf + pos, "]}}", 4);
    result = json_response(req, "200 OK", buf);
done:
    free(buf);
    return result;
}

typedef struct {
    uint8_t challenge[PK_CHALLENGE_SIZE];
    uint8_t client_hash[32];
    uint8_t raw_id[PK_MAX_ID];
    size_t id_len;
    uint8_t auth[PK_MAX_AUTH + 1];
    size_t auth_len;
} ceremony;

static bool client_data(const cJSON *credential, const char *action, ceremony *c)
{
    const char *type = str_field(credential, "type");
    const char *id = str_field(credential, "id");
    const char *raw = str_field(credential, "rawId");
    const cJSON *response = cJSON_GetObjectItemCaseSensitive(credential, "response");
    bool enroll = !strcmp(action, "enroll");
    size_t n;
    if (!type || strcmp(type, "public-key") || !id || !raw || strcmp(id, raw) ||
        !pk_b64_decode(raw, c->raw_id, sizeof(c->raw_id), &c->id_len) ||
        !pk_b64_decode(str_field(response, "clientDataJSON"), c->auth, PK_MAX_AUTH, &n) ||
        !pk_sha256(c->auth, n, c->client_hash)) return false;
    c->auth[n] = 0;
    cJSON *data = json_parse((const char *)c->auth, n);
    if (!data) return false;
    const char *kind = str_field(data, "type");
    const char *source = str_field(data, "origin");
    const cJSON *cross = cJSON_GetObjectItemCaseSensitive(data, "crossOrigin");
    bool valid = kind && !strcmp(kind, enroll ? "webauthn.create" : "webauthn.get") &&
                 source && !strcmp(source, origin) && (!cross || cJSON_IsFalse(cross)) &&
                 !cJSON_HasObjectItem(data, "topOrigin") &&
                 pk_b64_decode(str_field(data, "challenge"), c->challenge, sizeof(c->challenge), &n) &&
                 n == sizeof(c->challenge) &&
                 pk_challenge(&challenges, origin, action, now(), c->challenge, false);
    json_wipe(data);
    return valid && pk_b64_decode(str_field(response, enroll ? "attestationObject" : "authenticatorData"),
                                  c->auth, PK_MAX_AUTH, &c->auth_len);
}

static esp_err_t rejected(httpd_req_t *req)
{
    return http_error(req, 401, "passkey verification failed");
}

static esp_err_t enroll(httpd_req_t *req, cJSON *body, const char *token)
{
    const cJSON *credential = cJSON_GetObjectItemCaseSensitive(body, "credential");
    const cJSON *secret = cJSON_GetObjectItemCaseSensitive(body, "encrypted_secret");
    const char *iv = str_field(secret, "iv"), *ct = str_field(secret, "ciphertext");
    if (!cJSON_IsObject(credential) || !iv || !ct || strlen(iv) > 32 || strlen(ct) > 2048)
        return http_invalid(req);
    if (!vault_authorized(token)) return http_error(req, 401, "invalid or already used bootstrap token");

    pk_entry *e = calloc(1, sizeof(*e));
    ceremony *c = malloc(sizeof(*c));
    esp_err_t result;
    size_t n;
    if (!e || !c) result = unavailable(req);
    else if (!pk_b64_decode(iv, e->secret.iv, sizeof(e->secret.iv), &n) || n != sizeof(e->secret.iv) ||
             !pk_b64_decode(ct, e->secret.ciphertext, sizeof(e->secret.ciphertext), &n) || n <= 16) {
        result = http_error(req, 400, "invalid encrypted secret");
    } else if (!client_data(credential, "enroll", c) ||
               !pk_register(&e->passkey, rp, c->raw_id, c->id_len, c->auth, c->auth_len) ||
               !pk_challenge(&challenges, origin, "enroll", now(), c->challenge, true)) {
        result = rejected(req);
    } else {
        e->secret.size = n;
        esp_err_t saved = vault_add(token, e);
        result = saved == ESP_OK ? http_ok(req) : saved == ESP_ERR_INVALID_ARG ?
                 http_error(req, 400, "credential already enrolled") : http_error(req, 500, "vault error");
    }
    free(c);
    free(e);
    return result;
}

static const pk_entry *assertion(const cJSON *credential, const char *action, ceremony *c)
{
    if (!client_data(credential, action, c)) return NULL;
    const pk_entry *e = vault_find(c->raw_id, c->id_len);
    const cJSON *r = cJSON_GetObjectItemCaseSensitive(credential, "response");
    const cJSON *handle = cJSON_GetObjectItemCaseSensitive(r, "userHandle");
    if (handle && !cJSON_IsNull(handle) &&
        (!cJSON_IsString(handle) || strcmp(handle->valuestring, "ZXNwa20"))) return NULL;
    uint8_t sig[72];
    size_t n;
    uint32_t count;
    if (!e || !pk_b64_decode(str_field(r, "signature"), sig, sizeof(sig), &n) ||
        !pk_verify(&e->passkey, rp, c->auth, c->auth_len, c->client_hash, sig, n, &count) ||
        !pk_challenge(&challenges, origin, action, now(), c->challenge, true) ||
        vault_advance(e, count) != ESP_OK) return NULL;
    return e;
}

static bool parse_allow_unknown(const cJSON *body, bool *allow_unknown)
{
    const cJSON *value = cJSON_GetObjectItemCaseSensitive(body, "allow_unknown");
    if (value && !cJSON_IsBool(value)) return false;
    *allow_unknown = cJSON_IsTrue(value);
    return true;
}

static esp_err_t unlock_error(httpd_req_t *req, keyboard_result result)
{
    if (result == KEYBOARD_BLOCKED_UNLOCKED)
        return http_error(req, 409, "Mac is already unlocked - refusing to type password.");
    if (result == KEYBOARD_BLOCKED_UNKNOWN)
        return http_error(req, 409, "Mac lock state is unknown - confirm FileVault/login-screen override to unlock.");
    return http_error(req, 503, "USB HID device error");
}

static esp_err_t act(httpd_req_t *req, const cJSON *body, bool unlock, bool allow_unknown)
{
    const cJSON *credential = cJSON_GetObjectItemCaseSensitive(body, "credential");
    char *encoded = cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(body, "key_b64"));
    if (!cJSON_IsObject(credential) || (unlock && (!encoded || strlen(encoded) > 64)))
        return http_invalid(req);
    ceremony *c = malloc(sizeof(*c));
    if (!c) return unavailable(req);
    const pk_entry *e = assertion(credential, unlock ? "unlock" : "lock", c);
    free(c);
    if (!e) return rejected(req);

    if (unlock) {
        uint8_t key[32], text[PK_MAX_PASSWORD];
        size_t n;
        bool opened = pk_b64_decode(encoded, key, sizeof(key), &n) && n == sizeof(key) &&
                      pk_open(key, e->passkey.id, e->passkey.id_len, &e->secret, text);
        mbedtls_platform_zeroize(encoded, strlen(encoded));
        mbedtls_platform_zeroize(key, sizeof(key));
        keyboard_result result = opened ? keyboard_unlock(text, e->secret.size - 16, allow_unknown)
                                        : KEYBOARD_ERROR;
        mbedtls_platform_zeroize(text, sizeof(text));
        if (!opened) return http_error(req, 400, "vault key rejected");
        if (result != KEYBOARD_OK) return unlock_error(req, result);
        return http_ok(req);
    }
    bool ok = keyboard_lock();
    return ok ? http_ok(req) : http_error(req, 503, "USB HID device error");
}

// Gate both challenge issuance and assertion consumption with the same HID policy.
static esp_err_t require_unlock_state(httpd_req_t *req, bool allow_unknown, const cJSON *body)
{
    keyboard_result state = keyboard_unlock_state(allow_unknown);
    if (state != KEYBOARD_OK) return unlock_error(req, state);
    if (!strcmp(req->uri, "/api/unlock")) return act(req, body, true, allow_unknown);
    return options(req, "unlock");
}

static esp_err_t post(httpd_req_t *req, cJSON *body)
{
    if (!strcmp(req->uri, "/api/enroll/options") || !strcmp(req->uri, "/api/enroll")) {
        const char *token = str_field(body, "bootstrap_token");
        if (!token || strlen(token) > 128) return http_invalid(req);
        if (!strcmp(req->uri, "/api/enroll")) return enroll(req, body, token);
        if (!vault_authorized(token)) return http_error(req, 401, "invalid or already used bootstrap token");
        return options(req, "enroll");
    }
    if (!strcmp(req->uri, "/api/assert/options")) {
        const char *action = str_field(body, "action");
        if (!action || strlen(action) > 32) return http_invalid(req);
        if (strcmp(action, "unlock") && strcmp(action, "lock")) return http_error(req, 400, "unsupported action");
        if (!strcmp(action, "lock")) return options(req, action);
    } else if (!strcmp(req->uri, "/api/lock")) return act(req, body, false, false);
    else if (strcmp(req->uri, "/api/unlock/options") && strcmp(req->uri, "/api/unlock"))
        return http_error(req, 404, "not found");

    bool allow_unknown;
    if (!parse_allow_unknown(body, &allow_unknown)) return http_invalid(req);
    return require_unlock_state(req, allow_unknown, body);
}

static esp_err_t dispatch(httpd_req_t *req)
{
    if (has_header(req, "Authorization")) return http_reject(req, 403, "authorization not allowed");
    if (req->method == HTTP_GET && !strcmp(req->uri, "/")) {
        httpd_resp_set_type(req, "text/html; charset=utf-8");
        if (httpd_resp_set_hdr(req, "Content-Security-Policy", policy) != ESP_OK)
            return ESP_FAIL;
        return httpd_resp_sendstr(req, ui_start);
    }
    if (!vault_healthy()) return http_reject(req, 503, "service unavailable");
    if (req->method == HTTP_GET && !strcmp(req->uri, "/api/status")) return status(req);
    if (req->method != HTTP_POST) return http_reject(req, 404, "not found");
    char from[sizeof(origin)];
    if (!read_header(req, "Origin", from, sizeof(from)) || strcmp(from, origin))
        return http_reject(req, 403, "invalid origin");
    cJSON *body = json_body(req, 12288);
    if (!body) return http_reject(req, 422, "invalid request body");
    esp_err_t result = post(req, body);
    json_wipe(body);
    return result;
}

esp_err_t human_start(const pk_tls *tls, const char *host)
{
    if (!init_policy()) return ESP_FAIL;
    if (!*host || strlen(host) > PK_MAX_HOST || !strchr(host, '.')) return ESP_ERR_INVALID_ARG;
    for (const char *p = host; *p; p++) {
        if (!islower((unsigned char)*p) && !isdigit((unsigned char)*p) && *p != '.' && *p != '-')
            return ESP_ERR_INVALID_ARG;
    }
    strcpy(rp, host);
    if (CONFIG_ESPKM_HUMAN_PORT == 443) snprintf(origin, sizeof(origin), "https://%s", rp);
    else snprintf(origin, sizeof(origin), "https://%s:%d", rp, CONFIG_ESPKM_HUMAN_PORT);
    // Wi-Fi is running by this point on hardware, providing the RNG entropy source.
    esp_fill_random(challenges.key, sizeof(challenges.key));
    return https_listen(tls, CONFIG_ESPKM_HUMAN_PORT, dispatch);
}
