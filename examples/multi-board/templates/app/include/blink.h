#pragma once

#include <cstdint>
#include <cstdio>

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

  // Report the initial interval, then report only changes.
  void log_interval_if_changed(void (*write_line)(const char*)) {
    const auto interval = interval_ms();
    if (interval == last_logged_interval_ms_) return;
    char line[40];
    std::snprintf(line, sizeof(line), "Blink interval: %lu ms",
                  static_cast<unsigned long>(interval));
    last_logged_interval_ms_ = interval;
    write_line(line);
  }

 private:
  ButtonLed speed_button_;
  std::uint32_t last_toggle_ms_ = 0;
  std::uint32_t last_logged_interval_ms_ = 0;
  bool led_on_ = false;
};
