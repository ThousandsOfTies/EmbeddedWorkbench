#pragma once

#include <cstdint>

class ButtonLed {
 public:
  // Returns true only when a debounced press changes the LED.
  bool update(bool pressed, std::uint32_t now_ms) {
    if (pressed != last_sample_) {
      last_sample_ = pressed;
      last_change_ms_ = now_ms;
    }

    if (pressed == stable_pressed_ || now_ms - last_change_ms_ < debounce_ms_) {
      return false;
    }

    stable_pressed_ = pressed;
    if (!stable_pressed_) {
      return false;
    }

    led_on_ = !led_on_;
    return true;
  }

  bool led_on() const { return led_on_; }

 private:
  static constexpr std::uint32_t debounce_ms_ = 25;
  bool last_sample_ = false;
  bool stable_pressed_ = false;
  bool led_on_ = false;
  std::uint32_t last_change_ms_ = 0;
};
