#include "crypto.h"

#include <stdlib.h>
#include <string.h>

#include "mbedtls/base64.h"
#include "mbedtls/constant_time.h"
#include "mbedtls/gcm.h"
#include "mbedtls/hkdf.h"
#include "mbedtls/md.h"
#include "mbedtls/platform_util.h"
#include "mbedtls/sha256.h"

bool pk_sha256(const void *bytes, size_t n, uint8_t out[32])
{
    return mbedtls_sha256(bytes, n, out, 0) == 0;
}

bool pk_token_matches(const char *token, const uint8_t expected[32])
{
    uint8_t hash[32];
    bool ok = token && *token && strlen(token) <= 128 && pk_sha256(token, strlen(token), hash) &&
              mbedtls_ct_memcmp(hash, expected, 32) == 0;
    mbedtls_platform_zeroize(hash, sizeof(hash));
    return ok;
}

bool pk_derive(const uint8_t *material, size_t len, const char *info, uint8_t *out, size_t out_len)
{
    return mbedtls_hkdf(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), NULL, 0, material, len,
                        (const uint8_t *)info, strlen(info), out, out_len) == 0;
}

static bool printable(const uint8_t *bytes, size_t len)
{
    if (!len || len > PK_MAX_PASSWORD) return false;
    for (size_t i = 0; i < len; i++) {
        if (bytes[i] < 32 || bytes[i] > 126) return false;
    }
    return true;
}

// Protocol reference for host interoperability tests. The phone performs sealing.
// The device never accepts a plaintext password, a PRF secret, or a raw PRF result.
bool pk_seal(const uint8_t key[32], const uint8_t *id, size_t id_len, const uint8_t iv[12],
             const uint8_t *text, size_t len, pk_sealed *out)
{
    if (!id_len || id_len > PK_MAX_ID || !printable(text, len)) return false;
    mbedtls_gcm_context ctx;
    mbedtls_gcm_init(&ctx);
    memcpy(out->iv, iv, 12);
    out->size = len + 16;
    bool ok = mbedtls_gcm_setkey(&ctx, MBEDTLS_CIPHER_ID_AES, key, 256) == 0 &&
              mbedtls_gcm_crypt_and_tag(&ctx, MBEDTLS_GCM_ENCRYPT, len, iv, 12, id, id_len, text,
                                        out->ciphertext, 16, out->ciphertext + len) == 0;
    mbedtls_gcm_free(&ctx);
    return ok;
}

bool pk_open(const uint8_t key[32], const uint8_t *id, size_t id_len,
             const pk_sealed *sealed, uint8_t text[PK_MAX_PASSWORD])
{
    mbedtls_platform_zeroize(text, PK_MAX_PASSWORD);
    if (!id_len || id_len > PK_MAX_ID || sealed->size <= 16 ||
        sealed->size > sizeof(sealed->ciphertext)) return false;
    mbedtls_gcm_context ctx;
    mbedtls_gcm_init(&ctx);
    size_t n = sealed->size - 16;
    bool ok = mbedtls_gcm_setkey(&ctx, MBEDTLS_CIPHER_ID_AES, key, 256) == 0 &&
              mbedtls_gcm_auth_decrypt(&ctx, n, sealed->iv, sizeof(sealed->iv), id, id_len,
                                       sealed->ciphertext + n, 16, sealed->ciphertext, text) == 0 &&
              printable(text, n);
    mbedtls_gcm_free(&ctx);
    if (!ok) mbedtls_platform_zeroize(text, PK_MAX_PASSWORD);
    return ok;
}

bool pk_b64_encode(const uint8_t *bytes, size_t n, char *out, size_t cap)
{
    size_t len;
    if (!n || mbedtls_base64_encode((uint8_t *)out, cap, &len, bytes, n) || len >= cap) return false;
    for (size_t i = 0; i < len; i++) {
        if (out[i] == '+') out[i] = '-';
        if (out[i] == '/') out[i] = '_';
        if (out[i] == '=') out[i] = 0;
    }
    out[len] = 0;
    return true;
}

bool pk_b64_decode(const char *s, uint8_t *bytes, size_t cap, size_t *length)
{
    if (!s || !*s) return false;
    size_t n = strlen(s);
    if (n % 4 == 1 || n > ((cap * 4 + 2) / 3)) return false;
    size_t padded = (n + 3) & ~(size_t)3;
    uint8_t *tmp = malloc(padded);
    if (!tmp) return false;
    bool ok = false;
    int last = 0;
    for (size_t i = 0; i < n; i++) {
        char c = s[i];
        if (c >= 'a' && c <= 'z') last = c - 'a' + 26;
        else if (c >= 'A' && c <= 'Z') last = c - 'A';
        else if (c >= '0' && c <= '9') last = c - '0' + 52;
        else if (c == '-') last = 62;
        else if (c == '_') last = 63;
        else goto done;
        tmp[i] = c == '-' ? '+' : c == '_' ? '/' : c;
    }
    // An identifier must have a single spelling, including its unused low bits.
    if ((n % 4 == 2 && (last & 15)) || (n % 4 == 3 && (last & 3))) goto done;
    memset(tmp + n, '=', padded - n);
    ok = mbedtls_base64_decode(bytes, cap, length, tmp, padded) == 0;
done:
    mbedtls_platform_zeroize(tmp, padded);
    free(tmp);
    return ok;
}

// Wire format: nonce[16], big-endian expiry[8], HMAC(body || 00 || action || 00 || origin)[:16].
static bool challenge_mac(const uint8_t key[32], const uint8_t *body, const char *action,
                          const char *origin, uint8_t mac[32])
{
    uint8_t message[24 + 1 + 6 + 1 + PK_MAX_ORIGIN];
    size_t a = strlen(action), o = strlen(origin);
    if (a > 6 || o > PK_MAX_ORIGIN || (!a || !o)) return false;
    memcpy(message, body, 24);
    message[24] = 0;
    memcpy(message + 25, action, a + 1);
    memcpy(message + 26 + a, origin, o);
    return mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), key, 32,
                          message, 26 + a + o, mac) == 0;
}

bool pk_issue(const pk_challenges *state, const char *origin, const char *action, uint64_t now,
              const uint8_t nonce[16], uint8_t challenge[PK_CHALLENGE_SIZE])
{
    memcpy(challenge, nonce, 16);
    uint64_t expires = now + 300;
    for (unsigned i = 0; i < 8; i++) challenge[23 - i] = (uint8_t)(expires >> (8 * i));
    uint8_t mac[32];
    if (!challenge_mac(state->key, challenge, action, origin, mac)) return false;
    memcpy(challenge + 24, mac, 16);
    return true;
}

bool pk_challenge(pk_challenges *state, const char *origin, const char *action, uint64_t now,
                  const uint8_t challenge[PK_CHALLENGE_SIZE], bool spend)
{
    uint8_t mac[32];
    if (!challenge_mac(state->key, challenge, action, origin, mac) ||
        mbedtls_ct_memcmp(mac, challenge + 24, 16)) return false;
    uint64_t expiry = 0;
    for (int i = 16; i < 24; i++) expiry = (expiry << 8) | challenge[i];
    if (expiry <= now) return false;
    unsigned slot = PK_REPLAY_SLOTS;
    for (unsigned i = 0; i < PK_REPLAY_SLOTS; i++) {
        if (state->spent[i].expires <= now) slot = i;
        else if (mbedtls_ct_memcmp(state->spent[i].nonce, challenge, 16) == 0) return false;
    }
    if (spend) {
        if (slot == PK_REPLAY_SLOTS) {
            // Only verified ceremonies can fill this cache. Retire all outstanding
            // challenges together instead of evicting any still-replayable nonce.
            uint8_t next[32];
            if (!pk_derive(state->key, 32, "espkm/challenge-rotation", next, sizeof(next))) return false;
            mbedtls_platform_zeroize(state, sizeof(*state));
            memcpy(state->key, next, 32);
            mbedtls_platform_zeroize(next, sizeof(next));
        } else {
            memcpy(state->spent[slot].nonce, challenge, 16);
            state->spent[slot].expires = expiry;
        }
    }
    return true;
}
