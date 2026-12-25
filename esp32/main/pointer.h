#pragma once

#include <stdbool.h>
#include <stdint.h>

// This is the only HID capability visible to the agent HTTP handlers.
typedef enum { POINTER_OK, POINTER_BUSY, POINTER_LIMIT, POINTER_ERROR } pointer_result;

bool pointer_ready(void);
pointer_result pointer_click(double x, double y, uint8_t mask, bool twice);
void mac_state_set(bool locked);
const char *mac_state_get(void);
