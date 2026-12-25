#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "token.h"

#define PK_MAX_PASSWORD 1024
#define PK_MAX_ID 1023
#define PK_MAX_HOST 253
#define PK_MAX_ORIGIN (8 + PK_MAX_HOST + 6)
#define PK_PRF_SALT "espkm-vault-v1"
#define PK_CHALLENGE_SIZE 40
#define PK_REPLAY_SLOTS 64

typedef struct {
    uint8_t iv[12];
    uint16_t size; // Includes the 16-byte GCM tag
    uint8_t ciphertext[PK_MAX_PASSWORD + 16];
} pk_sealed;

typedef struct {
    uint8_t key[32];
    struct {
        uint8_t nonce[16];
        uint64_t expires;
    } spent[PK_REPLAY_SLOTS];
} pk_challenges;

bool pk_sha256(const void *bytes, size_t n, uint8_t out[32]);
bool pk_derive(const uint8_t *material, size_t len, const char *info, uint8_t *out, size_t out_len);
bool pk_seal(const uint8_t key[32], const uint8_t *id, size_t id_len, const uint8_t iv[12],
             const uint8_t *text, size_t len, pk_sealed *out);
bool pk_open(const uint8_t key[32], const uint8_t *id, size_t id_len,
             const pk_sealed *sealed, uint8_t text[PK_MAX_PASSWORD]);
bool pk_b64_encode(const uint8_t *bytes, size_t n, char *out, size_t cap);
bool pk_b64_decode(const char *s, uint8_t *bytes, size_t cap, size_t *length);

// One owner (the synchronous human HTTPS task) serializes issue/check/spend.
bool pk_issue(const pk_challenges *state, const char *origin, const char *action, uint64_t now,
              const uint8_t nonce[16], uint8_t challenge[PK_CHALLENGE_SIZE]);
bool pk_challenge(pk_challenges *state, const char *origin, const char *action, uint64_t now,
                  const uint8_t challenge[PK_CHALLENGE_SIZE], bool spend);
