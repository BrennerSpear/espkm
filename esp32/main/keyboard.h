#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

esp_err_t hid_start(void);
bool keyboard_ready(void);
typedef enum {
    KEYBOARD_OK,
    KEYBOARD_BLOCKED_UNLOCKED,
    KEYBOARD_BLOCKED_UNKNOWN,
    KEYBOARD_ERROR
} keyboard_result;

keyboard_result keyboard_unlock_state(bool allow_unknown);
keyboard_result keyboard_unlock(const uint8_t *text, size_t length, bool allow_unknown);
bool keyboard_lock(void);
