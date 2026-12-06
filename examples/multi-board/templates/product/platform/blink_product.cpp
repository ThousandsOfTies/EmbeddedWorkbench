#include <cstdio>

#ifdef __linux__
#include <cstring>
#include <system_error>
#endif

#include "blink.h"
#include "board_io.h"
#include "pins.h"

namespace {

Blink app;

void log_interval() {
  char line[40];
  std::snprintf(line, sizeof(line), "Blink interval: %lu ms",
                static_cast<unsigned long>(app.interval_ms()));
  board::log_line(line);
}

void start() {
  board::begin();
  if (pins::button >= 0) board::input_pullup(pins::button);
  if (pins::led >= 0) board::output(pins::led, app.led_on());
  log_interval();
}

void tick() {
  const bool pressed = pins::button >= 0 && !board::read(pins::button);
  const auto previous_interval = app.interval_ms();
  if (app.update(pressed, board::now_ms()) && pins::led >= 0) {
    board::write(pins::led, app.led_on());
  }
  if (app.interval_ms() != previous_interval) log_interval();
  board::wait_ms(1);
}

}

#ifdef ARDUINO
void setup() { start(); }
void loop() { tick(); }
#elif defined(__linux__)
int main(int argc, char** argv) {
  constexpr char usage[] = "Usage: blink [--gpiochip /dev/gpiochipN]\n";
  if (argc == 2 && std::strcmp(argv[1], "--help") == 0) {
    std::fputs(usage, stdout);
    return 0;
  }
  if (argc != 1 && (argc != 3 || std::strcmp(argv[1], "--gpiochip") != 0)) {
    std::fputs(usage, stderr);
    return 2;
  }
  try {
    board::set_gpiochip(argc == 3 ? argv[2] : pins::gpiochip);
    start();
    for (;;) tick();
  } catch (const std::system_error& error) {
    std::fprintf(stderr, "%s\n", error.what());
    return 1;
  }
}
#else
int main() {
  start();
  for (;;) tick();
}
#endif
