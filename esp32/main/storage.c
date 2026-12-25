#include "storage.h"

#include <stdlib.h>
#include <string.h>
#include <stdio.h>

#include "board_config.h"
#include "esp_efuse.h"
#include "mbedtls/platform_util.h"
#include "nvs_flash.h"

// The factory image is built offline with IDF's HMAC_UP scheme. Use a
// domain-separated XTS key for mutable NVS, so relative offsets never share keys.
esp_err_t storage_init(nvs_handle_t *factory)
{
    nvs_sec_cfg_t keys = {0}, mutable_keys = {0};
    nvs_sec_scheme_t *scheme = nvs_flash_get_default_security_scheme();
    if (!scheme) return ESP_ERR_INVALID_STATE;
    // IDF checks HMAC_UP purpose. Also refuse a readable or replaceable root key.
    const esp_efuse_block_t block = EFUSE_BLK_KEY0 + CONFIG_NVS_SEC_HMAC_EFUSE_KEY_ID;
    if (!esp_efuse_get_key_dis_read(block) || !esp_efuse_get_key_dis_write(block) ||
        !esp_efuse_get_keypurpose_dis_write(block)) return ESP_ERR_INVALID_STATE;
    // nvs_flash_init() can burn a fresh eFuse on an empty device. Never call
    // that path. Only read an already provisioned HMAC key; never auto-erase.
    esp_err_t err = nvs_flash_read_security_cfg_v2(scheme, &keys);
    if (err == ESP_OK && !pk_derive((const uint8_t *)&keys, sizeof(keys),
                                    "espkm/runtime-nvs-xts/v1", (uint8_t *)&mutable_keys,
                                    sizeof(mutable_keys))) err = ESP_FAIL;
    if (err == ESP_OK) err = nvs_flash_secure_init_partition("provision", &keys);
    if (err == ESP_OK) err = nvs_flash_secure_init(&mutable_keys);
    mbedtls_platform_zeroize(&keys, sizeof(keys));
    mbedtls_platform_zeroize(&mutable_keys, sizeof(mutable_keys));
    if (err != ESP_OK) return err;
    err = nvs_open_from_partition("provision", "provision", NVS_READONLY, factory);
    uint32_t format;
    if (err == ESP_OK) err = nvs_get_u32(*factory, "format", &format);
    return err != ESP_OK ? err : format == 1 ? ESP_OK : ESP_ERR_INVALID_VERSION;
}

esp_err_t provision_blob(nvs_handle_t factory, const char *name, void *out, size_t n)
{
    size_t len = n;
    esp_err_t err = nvs_get_blob(factory, name, out, &len);
    return err != ESP_OK ? err : n == len ? ESP_OK : ESP_ERR_INVALID_SIZE;
}

esp_err_t provision_pem(nvs_handle_t factory, const char *name, uint8_t **out, size_t *len)
{
    esp_err_t err = nvs_get_blob(factory, name, NULL, len);
    if (err != ESP_OK) return err;
    if (*len == 0 || *len > 8192) return ESP_ERR_INVALID_SIZE;
    *out = calloc(1, *len + 1);
    if (!*out) return ESP_ERR_NO_MEM;
    err = provision_blob(factory, name, *out, *len);
    (*len)++; // Mbed TLS expects the terminating NUL in the PEM length.
    return err;
}

// A single nvs_set_blob is the atomic boundary for enrollment and spending
// the token. Only the human server task accesses this state after initialization.
#define VAULT_MAGIC 0x45535001u
typedef struct {
    uint32_t magic;
    uint32_t spent_generation;
    uint32_t count;
    uint8_t rp_hash[32];
    char prf_salt[sizeof(PK_PRF_SALT)];
    pk_entry entries[PK_MAX_CREDENTIALS];
} vault_state;

static nvs_handle_t handle;
static vault_state vault;
static uint32_t generation;
static uint8_t bootstrap_hash[32];
static bool healthy;

static esp_err_t save(void)
{
    esp_err_t err = nvs_set_blob(handle, "vault", &vault, sizeof(vault));
    if (err == ESP_OK) err = nvs_commit(handle);
    // Never continue with ambiguous token/counter state after an I/O error.
    healthy = err == ESP_OK;
    return err;
}

esp_err_t vault_init(nvs_handle_t factory, const char *rp_id)
{
    esp_err_t err = provision_blob(factory, "boot_hash", bootstrap_hash, sizeof(bootstrap_hash));
    if (err == ESP_OK) err = nvs_get_u32(factory, "boot_gen", &generation);
    if (err == ESP_OK) err = nvs_open("espkm", NVS_READWRITE, &handle);
    if (err != ESP_OK) return err;
    size_t n = sizeof(vault);
    uint8_t hash[32];
    if (!pk_sha256(rp_id, strlen(rp_id), hash)) return ESP_FAIL;
    err = nvs_get_blob(handle, "vault", &vault, &n);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        memset(&vault, 0, sizeof(vault));
        vault.magic = VAULT_MAGIC;
        memcpy(vault.rp_hash, hash, 32);
        memcpy(vault.prf_salt, PK_PRF_SALT, sizeof(PK_PRF_SALT));
        return save();
    }
    if (err != ESP_OK) return err;
    if (n != sizeof(vault) || vault.magic != VAULT_MAGIC || vault.count > PK_MAX_CREDENTIALS ||
        memcmp(vault.rp_hash, hash, 32) || memcmp(vault.prf_salt, PK_PRF_SALT, sizeof(PK_PRF_SALT)) ||
        (generation && generation < vault.spent_generation)) return ESP_ERR_INVALID_STATE;
    for (unsigned i = 0; i < vault.count; i++) {
        const pk_entry *entry = &vault.entries[i];
        if (!entry->passkey.id_len || entry->passkey.id_len > PK_MAX_ID ||
            entry->secret.size <= 16 || entry->secret.size > sizeof(entry->secret.ciphertext) ||
            !pk_public_key_valid(entry->passkey.cose)) return ESP_ERR_INVALID_STATE;
    }
    healthy = true;
    return ESP_OK;
}

bool vault_healthy(void) { return healthy; }
unsigned vault_count(void) { return healthy ? vault.count : 0; }

bool vault_pending(void)
{
    // Generation zero disables enrollment even if mutable NVS is erased.
    return healthy && generation > 0 && generation > vault.spent_generation &&
           vault.count < PK_MAX_CREDENTIALS;
}

bool vault_authorized(const char *token)
{
    return vault_pending() && pk_token_matches(token, bootstrap_hash);
}

const pk_entry *vault_entry(unsigned i)
{
    return i < vault_count() ? &vault.entries[i] : NULL;
}

const pk_entry *vault_find(const uint8_t *id, size_t n)
{
    for (unsigned i = 0; i < vault_count(); i++) {
        const pk_entry *e = &vault.entries[i];
        if (e->passkey.id_len == n && !memcmp(e->passkey.id, id, n)) return e;
    }
    return NULL;
}

esp_err_t vault_add(const char *token, const pk_entry *entry)
{
    if (!vault_authorized(token) || !entry->passkey.id_len || entry->passkey.id_len > PK_MAX_ID ||
        vault_find(entry->passkey.id, entry->passkey.id_len)) return ESP_ERR_INVALID_ARG;
    vault.entries[vault.count++] = *entry;
    vault.spent_generation = generation;
#if CONFIG_ESPKM_HID_MOCK
    // Synchronize the power-loss fixture with the NVS transaction, without a test route.
    puts("ESPKM_ENROLL_COMMIT");
    fflush(stdout);
#endif
    return save();
}

esp_err_t vault_advance(const pk_entry *entry, uint32_t count)
{
    for (unsigned i = 0; i < vault_count(); i++) {
        if (&vault.entries[i] != entry) continue;
        uint32_t previous = entry->passkey.sign_count;
        if (!previous && !count) return ESP_OK;
        if (count <= previous) return ESP_ERR_INVALID_STATE;
        vault.entries[i].passkey.sign_count = count;
        return save();
    }
    return ESP_ERR_NOT_FOUND;
}
