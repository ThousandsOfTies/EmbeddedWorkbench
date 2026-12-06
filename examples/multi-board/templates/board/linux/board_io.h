#pragma once

#include <cstdint>

namespace board {

void set_gpiochip(const char* path);
void begin();
void input_pullup(int pin);
void output(int pin, bool initial_level);
bool read(int pin);
void write(int pin, bool level);
std::uint32_t now_ms();
void wait_ms(std::uint32_t duration);
void log_line(const char* text);

}
