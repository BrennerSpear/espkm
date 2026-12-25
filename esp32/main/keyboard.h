#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

esp_err_t hid_start(void);
bool keyboard_ready(void);
bool keyboard_unlock(const uint8_t *text, size_t length);
bool keyboard_lock(void);
