#pragma once

#include <stdbool.h>
#include <stdint.h>

bool pk_token_matches(const char *token, const uint8_t expected[32]);
