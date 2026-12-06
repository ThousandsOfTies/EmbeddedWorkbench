#include <cstdio>

#include "blink.h"
#include "pico/stdlib.h"
#include "pins.h"

namespace {
void print_interval(const Blink& app) {
  std::printf("Blink interval: %lu ms\n", static_cast<unsigned long>(app.interval_ms()));
}
}

int main() {
  stdio_init_all();
  if (pins::button >= 0) {
    gpio_init(pins::button);
    gpio_set_dir(pins::button, GPIO_IN);
    gpio_pull_up(pins::button);
  }
  if (pins::led >= 0) {
    gpio_init(pins::led);
    gpio_put(pins::led, false);
    gpio_set_dir(pins::led, GPIO_OUT);
  }

  Blink app;
  print_interval(app);
  while (true) {
    const bool pressed = pins::button >= 0 && !gpio_get(pins::button);
    const auto previous_interval = app.interval_ms();
    if (app.update(pressed, to_ms_since_boot(get_absolute_time())) && pins::led >= 0) {
      gpio_put(pins::led, app.led_on());
    }
    if (app.interval_ms() != previous_interval) print_interval(app);
    sleep_ms(1);
  }
}
