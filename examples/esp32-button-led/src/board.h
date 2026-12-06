#pragma once

#include <cstdint>

namespace board {
void begin();
bool button_pressed();
std::uint32_t now_ms();
void set_led(bool on);
void idle();
}  // namespace board
