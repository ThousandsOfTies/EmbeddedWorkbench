#include "board_io.h"

#include <cstdio>

#include "pico/stdlib.h"

namespace board {

void begin() { stdio_init_all(); }

void input_pullup(int pin) {
  gpio_init(pin);
  gpio_set_dir(pin, GPIO_IN);
  gpio_pull_up(pin);
}

void output(int pin, bool initial_level) {
  gpio_init(pin);
  gpio_put(pin, initial_level);
  gpio_set_dir(pin, GPIO_OUT);
}

bool read(int pin) { return gpio_get(pin); }
void write(int pin, bool level) { gpio_put(pin, level); }
std::uint32_t now_ms() { return to_ms_since_boot(get_absolute_time()); }
void wait_ms(std::uint32_t duration) { sleep_ms(duration); }
void log_line(const char* text) { std::puts(text); }

}
