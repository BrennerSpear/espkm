#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum { PK_KEYBOARD = 0, PK_POINTER = 1 } pk_device;
typedef struct {
    bool (*send)(pk_device device, const uint8_t *frame, size_t length, unsigned timeout_ms);
    void (*wait)(unsigned milliseconds);
} pk_hid_io;

// Credit in microseconds keeps the rate exact without a floating-point clock.
typedef struct {
    int64_t updated;
    int64_t credit;
} pk_bucket;
#define PK_BUCKET_INIT {0, 8 * 250000}
bool pk_allow_click(pk_bucket *bucket, int64_t now, bool twice);
bool pk_state_fresh(int64_t updated, int64_t now);

extern const uint8_t pk_keyboard_descriptor[63];
extern const uint8_t pk_pointer_descriptor[58];

bool pk_wake(const pk_hid_io *io);
bool pk_lock(const pk_hid_io *io);
bool pk_type(const pk_hid_io *io, const uint8_t *text, size_t length, bool enter);
bool pk_click(const pk_hid_io *io, double x, double y, uint8_t mask, bool twice);
