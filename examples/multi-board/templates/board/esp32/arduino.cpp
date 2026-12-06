#include "board_io.h"

#include <Arduino.h>

namespace board {

void begin() { Serial.begin(115200); }
void input_pullup(int pin) { pinMode(pin, INPUT_PULLUP); }

void output(int pin, bool initial_level) {
  pinMode(pin, OUTPUT);
  write(pin, initial_level);
}

bool read(int pin) { return digitalRead(pin) == HIGH; }
void write(int pin, bool level) { digitalWrite(pin, level ? HIGH : LOW); }
std::uint32_t now_ms() { return ::millis(); }
void wait_ms(std::uint32_t duration) { ::delay(duration); }
void log_line(const char* text) {
  Serial.print(text);
  Serial.write('\n');
}

}
