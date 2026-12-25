#pragma once

#include "crypto.h"

#define PK_COSE_SIZE 77 // canonical EC2 kty, alg, crv, x and y
#define PK_MAX_AUTH 3072

typedef struct {
    uint32_t sign_count;
    uint16_t id_len;
    uint8_t id[PK_MAX_ID];
    uint8_t cose[PK_COSE_SIZE];
    uint8_t be_state; // Former padding: 0 legacy, 1 device-bound, 2 backup-eligible
} pk_passkey;

_Static_assert(sizeof(pk_passkey) == 1108, "persisted passkey layout changed");

bool pk_public_key_valid(const uint8_t cose[PK_COSE_SIZE]);
bool pk_register(pk_passkey *out, const char *rp_id, const uint8_t *raw_id, size_t id_len,
                 const uint8_t *attestation, size_t length);
bool pk_verify(const pk_passkey *stored, const char *rp_id, const uint8_t *auth, size_t auth_len,
               const uint8_t client_hash[32], const uint8_t *signature, size_t signature_len,
               uint32_t *new_count);
