cmake_minimum_required(VERSION 3.20)
include("$ENV{PICO_SDK_PATH}/external/pico_sdk_import.cmake")
project(evv_rp2350_firmware LANGUAGES C CXX ASM)
pico_sdk_init()

if(NOT PRODUCT_TARGET OR NOT PRODUCT_SOURCE)
  message(FATAL_ERROR "Set PRODUCT_TARGET and PRODUCT_SOURCE from the Product build")
endif()

add_executable("${PRODUCT_TARGET}" pico.cpp "${PRODUCT_SOURCE}")
target_include_directories("${PRODUCT_TARGET}" PRIVATE
  "${CMAKE_CURRENT_SOURCE_DIR}" ${PRODUCT_INCLUDES})
target_link_libraries("${PRODUCT_TARGET}" PRIVATE pico_stdlib)
pico_enable_stdio_uart("${PRODUCT_TARGET}" 1)
pico_enable_stdio_usb("${PRODUCT_TARGET}" 0)
pico_add_extra_outputs("${PRODUCT_TARGET}")
