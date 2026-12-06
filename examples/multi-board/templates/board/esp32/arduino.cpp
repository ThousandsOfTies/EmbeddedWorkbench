#include <Arduino.h>

#include "blink.h"
#include "pins.h"

namespace {
Blink app;

void print_interval() {
  Serial.printf("Blink interval: %lu ms\n", static_cast<unsigned long>(app.interval_ms()));
}
}

void setup() {
  Serial.begin(115200);
  if (pins::button >= 0) pinMode(pins::button, INPUT_PULLUP);
  if (pins::led >= 0) {
    pinMode(pins::led, OUTPUT);
    digitalWrite(pins::led, LOW);
  }
  print_interval();
}

void loop() {
  const bool pressed = pins::button >= 0 && digitalRead(pins::button) == LOW;
  const auto previous_interval = app.interval_ms();
  if (app.update(pressed, millis()) && pins::led >= 0) {
    digitalWrite(pins::led, app.led_on() ? HIGH : LOW);
  }
  if (app.interval_ms() != previous_interval) {
    print_interval();
  }
  delay(1);
}
