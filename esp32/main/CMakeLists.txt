idf_component_register(SRCS "main.c" "crypto.c" "webauthn.c" "reports.c" "hid.c"
                            "network.c" "storage.c" "http.c" "human.c" "agent.c"
                       INCLUDE_DIRS "."
                       EMBED_TXTFILES "static/index.html")
idf_component_get_property(lwip_lib lwip COMPONENT_LIB)
target_include_directories(${lwip_lib} PRIVATE "${CMAKE_CURRENT_LIST_DIR}")
target_compile_definitions(${lwip_lib} PRIVATE ESP_IDF_LWIP_HOOK_FILENAME="espkm_lwip.h")
