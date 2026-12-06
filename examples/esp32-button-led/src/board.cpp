#include <Arduino.h>

#include "board.h"
#include "pins.h"

namespace board {
void begin() {
  if (pins::button >= 0) pinMode(pins::button, INPUT_PULLUP);
  if (pins::led >= 0) pinMode(pins::led, OUTPUT);
  Serial.begin(115200);
}

bool button_pressed() { return pins::button >= 0 && digitalRead(pins::button) == LOW; }

std::uint32_t now_ms() { return millis(); }

void set_led(bool on) {
  if (pins::led < 0) return;
  digitalWrite(pins::led, on ? HIGH : LOW);
  Serial.println(on ? "LED ON" : "LED OFF");
}

void idle() { delay(1); }
}  // namespace board
