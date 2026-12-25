#pragma once

#include <stdbool.h>
#include "esp_err.h"
#include "nvs.h"

esp_err_t network_start(nvs_handle_t factory);
bool network_permitted(int fd);
