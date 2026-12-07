#include <cstdio>
#include <cstring>
#include <system_error>

#include "blink.h"
#include "board_io.h"
#include "pins.h"

int main(int argc, char** argv) {
  if (argc != 1) {
    const bool help = argc == 2 && std::strcmp(argv[1], "--help") == 0;
    std::fputs("Usage: blink\n", help ? stdout : stderr);
    return help ? 0 : 2;
  }

  try {
    Blink app;
    board::set_gpiochip(pins::gpiochip);
    board::begin();
    if (pins::button >= 0) board::input_pullup(pins::button);
    if (pins::led >= 0) board::output(pins::led, app.led_on());
    app.log_interval_if_changed(board::log_line);
    for (;;) {
      const bool pressed = pins::button >= 0 && !board::read(pins::button);
      if (app.update(pressed, board::now_ms()) && pins::led >= 0) {
        board::write(pins::led, app.led_on());
      }
      app.log_interval_if_changed(board::log_line);
      board::wait_ms(1);
    }
  } catch (const std::system_error& error) {
    std::fprintf(stderr, "%s\n", error.what());
    return 1;
  }
}
