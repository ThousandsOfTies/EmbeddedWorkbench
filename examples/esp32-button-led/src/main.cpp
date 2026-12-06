#include "board.h"
#include "button_led.h"

namespace {
ButtonLed app;
}

void setup() {
  board::begin();
  board::set_led(app.led_on());
}

void loop() {
  if (app.update(board::button_pressed(), board::now_ms())) {
    board::set_led(app.led_on());
  }
  board::idle();
}
