#pragma once

#include <cstdint>

#include "button_led.h"

class Blink {
 public:
  // Returns true when the output state changes.
  bool update(bool pressed, std::uint32_t now_ms) {
    if (speed_button_.update(pressed, now_ms)) {
      last_toggle_ms_ = now_ms;
    }
    if (now_ms - last_toggle_ms_ < interval_ms()) {
      return false;
    }
    last_toggle_ms_ = now_ms;
    led_on_ = !led_on_;
    return true;
  }

  bool led_on() const { return led_on_; }
  std::uint32_t interval_ms() const { return speed_button_.led_on() ? 125 : 500; }

 private:
  ButtonLed speed_button_;
  std::uint32_t last_toggle_ms_ = 0;
  bool led_on_ = false;
};
