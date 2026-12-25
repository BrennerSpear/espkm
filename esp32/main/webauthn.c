#include "webauthn.h"

#include <string.h>

#include "mbedtls/ecdsa.h"
#include "mbedtls/sha256.h"

// Definite-length, shortest-form CBOR only. No heap allocations or unbounded recursion.
typedef struct {
    const uint8_t *p;
    size_t n;
} cursor;

static bool take(cursor *c, size_t len, cursor *out)
{
    if (len > c->n) return false;
    if (out) *out = (cursor){c->p, len};
    c->p += len;
    c->n -= len;
    return true;
}

static bool head(cursor *c, unsigned major, uint32_t *value)
{
    if (!c->n || (*c->p >> 5) != major) return false;
    unsigned info = *c->p & 31;
    take(c, 1, NULL);
    if (info < 24) {
        *value = info;
        return true;
    }
    if (info > 26) return false;
    unsigned len = 1U << (info - 24);
    cursor body;
    if (!take(c, len, &body)) return false;
    uint32_t v = 0;
    for (unsigned i = 0; i < len; i++) v = (v << 8) | body.p[i];
    if (v < 24 || (len == 2 && v <= UINT8_MAX) || (len == 4 && v <= UINT16_MAX)) return false;
    *value = v;
    return true;
}

static bool string(cursor *c, unsigned major, cursor *out)
{
    uint32_t n;
    return head(c, major, &n) && take(c, n, out);
}

static bool equal(cursor value, const char *text)
{
    return value.n == strlen(text) && memcmp(value.p, text, value.n) == 0;
}

// Extensions are covered by the signature, but never authorize an action.
// Accept bounded CTAP2 maps (including hmac-secret), with unique text labels.
static bool extension_object(cursor *c, unsigned depth)
{
    if (!c->n || depth > 4) return false;
    unsigned major = *c->p >> 5;
    uint32_t n;
    if (!head(c, major, &n)) return false;
    if (major < 2) return true;
    if (major < 4) return take(c, n, NULL);
    if (major == 7) return n == 20 || n == 21 || n == 22;
    if (major > 5 || n > 16) return false;
    cursor labels[16];
    for (uint32_t i = 0; i < n; i++) {
        if (major == 5) {
            if (!string(c, 3, &labels[i]) || !labels[i].n || labels[i].n > 64) return false;
            for (uint32_t j = 0; j < i; j++) {
                if (labels[j].n == labels[i].n &&
                    !memcmp(labels[i].p, labels[j].p, labels[j].n)) return false;
            }
        }
        if (!extension_object(c, depth + 1)) return false;
    }
    return true;
}

static bool finish(cursor *auth, uint8_t flags)
{
    if (flags & 0x80) {
        if (!auth->n || *auth->p >> 5 != 5 || !extension_object(auth, 0)) return false;
    }
    return auth->n == 0;
}

static bool header(cursor *auth, const char *rp_id, bool enroll, uint8_t *flags, uint32_t *count)
{
    cursor h;
    uint8_t hash[32];
    if (!take(auth, 37, &h) || !pk_sha256(rp_id, strlen(rp_id), hash) ||
        memcmp(hash, h.p, 32)) return false;
    uint8_t f = h.p[32];
    // Require UP and UV, AT only on create, and BS only if BE. Reject reserved flags.
    if ((f & 0x05) != 0x05 || !!(f & 0x40) != enroll || (f & 0x22) ||
        ((f & 0x10) && !(f & 0x08))) return false;
    *flags = f;
    *count = (uint32_t)h.p[33] << 24 | (uint32_t)h.p[34] << 16 |
             (uint32_t)h.p[35] << 8 | h.p[36];
    return true;
}

static bool load_key(const uint8_t cose[PK_COSE_SIZE], mbedtls_ecdsa_context *ctx)
{
    // The only offered algorithm has one CTAP2 canonical COSE_Key shape.
    // {1: 2 (EC2), 3: -7 (ES256), -1: 1 (P-256), -2: bstr32, -3: bstr32}.
    static const uint8_t x_header[] = {0xa5, 1, 2, 3, 0x26, 0x20, 1, 0x21, 0x58, 32};
    static const uint8_t y_header[] = {0x22, 0x58, 32};
    _Static_assert(sizeof(x_header) + sizeof(y_header) + 64 == PK_COSE_SIZE, "COSE length");
    const uint8_t *x = cose + sizeof(x_header);
    const uint8_t *y = x + 32 + sizeof(y_header);
    if (memcmp(cose, x_header, sizeof(x_header)) || memcmp(x + 32, y_header, sizeof(y_header)))
        return false;
    uint8_t point[65] = {4}; // Uncompressed SEC1
    memcpy(point + 1, x, 32);
    memcpy(point + 33, y, 32);
    mbedtls_ecp_group group;
    mbedtls_ecp_point q;
    mbedtls_ecp_group_init(&group);
    mbedtls_ecp_point_init(&q);
    bool ok = !mbedtls_ecp_group_load(&group, MBEDTLS_ECP_DP_SECP256R1) &&
              !mbedtls_ecp_point_read_binary(&group, &q, point, sizeof(point)) &&
              !mbedtls_ecp_check_pubkey(&group, &q) &&
              !mbedtls_ecp_set_public_key(MBEDTLS_ECP_DP_SECP256R1, ctx, &q);
    mbedtls_ecp_point_free(&q);
    mbedtls_ecp_group_free(&group);
    return ok;
}

bool pk_public_key_valid(const uint8_t cose[PK_COSE_SIZE])
{
    mbedtls_ecdsa_context ctx;
    mbedtls_ecdsa_init(&ctx);
    bool ok = load_key(cose, &ctx);
    mbedtls_ecdsa_free(&ctx);
    return ok;
}

bool pk_register(pk_passkey *out, const char *rp_id, const uint8_t *raw_id, size_t id_len,
                 const uint8_t *attestation, size_t length)
{
    if (!id_len || id_len > PK_MAX_ID || length > PK_MAX_AUTH) return false;
    cursor obj = {attestation, length}, auth = {0};
    uint32_t fields;
    if (!head(&obj, 5, &fields) || fields != 3) return false;
    unsigned seen = 0;
    for (unsigned i = 0; i < fields; i++) {
        cursor name, fmt;
        uint32_t count;
        if (!string(&obj, 3, &name)) return false;
        if (equal(name, "fmt")) {
            if (!string(&obj, 3, &fmt) || !equal(fmt, "none")) return false;
            seen |= 1;
        } else if (equal(name, "attStmt")) {
            if (!head(&obj, 5, &count) || count) return false;
            seen |= 2;
        } else if (equal(name, "authData")) {
            if (!string(&obj, 2, &auth)) return false;
            seen |= 4;
        } else return false;
    }
    if (obj.n || seen != 7) return false;
    cursor length_bytes, id, cose;
    uint8_t flags;
    uint32_t count;
    if (!header(&auth, rp_id, true, &flags, &count) || !take(&auth, 16, NULL) ||
        !take(&auth, 2, &length_bytes) ||
        ((size_t)length_bytes.p[0] << 8 | length_bytes.p[1]) != id_len ||
        !take(&auth, id_len, &id) || memcmp(id.p, raw_id, id_len) ||
        !take(&auth, PK_COSE_SIZE, &cose) || !finish(&auth, flags) ||
        !pk_public_key_valid(cose.p)) return false;
    out->sign_count = count;
    out->be_state = (flags & 0x08) ? 2 : 1;
    out->id_len = id_len;
    memcpy(out->id, id.p, id_len);
    memcpy(out->cose, cose.p, PK_COSE_SIZE);
    return true;
}

bool pk_verify(const pk_passkey *stored, const char *rp_id, const uint8_t *auth, size_t auth_len,
               const uint8_t client_hash[32], const uint8_t *signature, size_t signature_len,
               uint32_t *new_count)
{
    cursor c = {auth, auth_len};
    uint8_t flags, digest[32];
    uint32_t count;
    if (auth_len > PK_MAX_AUTH || signature_len < 8 || signature_len > 72 ||
        !header(&c, rp_id, false, &flags, &count) || !finish(&c, flags) ||
        (stored->be_state && stored->be_state != ((flags & 0x08) ? 2 : 1)) ||
        (stored->sign_count && count <= stored->sign_count)) return false;
    mbedtls_sha256_context sha;
    mbedtls_sha256_init(&sha);
    bool ok = !mbedtls_sha256_starts(&sha, 0) &&
              !mbedtls_sha256_update(&sha, auth, auth_len) &&
              !mbedtls_sha256_update(&sha, client_hash, 32) &&
              !mbedtls_sha256_finish(&sha, digest);
    mbedtls_sha256_free(&sha);
    mbedtls_ecdsa_context key;
    mbedtls_ecdsa_init(&key);
    ok = ok && load_key(stored->cose, &key) &&
         !mbedtls_ecdsa_read_signature(&key, digest, sizeof(digest), signature, signature_len);
    mbedtls_ecdsa_free(&key);
    if (ok) *new_count = count;
    return ok;
}
