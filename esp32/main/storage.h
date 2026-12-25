#pragma once

#include "esp_err.h"
#include "nvs.h"

#include "webauthn.h"

#define PK_MAX_CREDENTIALS 4

typedef struct {
    pk_passkey passkey;
    pk_sealed secret;
} pk_entry;

esp_err_t storage_init(nvs_handle_t *factory);
esp_err_t provision_blob(nvs_handle_t factory, const char *name, void *out, size_t n);
esp_err_t provision_pem(nvs_handle_t factory, const char *name, uint8_t **out, size_t *len);
esp_err_t vault_init(nvs_handle_t factory, const char *rp_id);
bool vault_healthy(void);
unsigned vault_count(void);
bool vault_pending(void);
bool vault_authorized(const char *token);
const pk_entry *vault_entry(unsigned index);
const pk_entry *vault_find(const uint8_t *id, size_t n);
esp_err_t vault_add(const char *token, const pk_entry *entry);
esp_err_t vault_advance(const pk_entry *entry, uint32_t count);
