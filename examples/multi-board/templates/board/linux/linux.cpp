#include <chrono>
#include <cstdio>
#include <cstring>
#include <thread>

#include <fcntl.h>
#include <linux/gpio.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include "blink.h"
#include "pins.h"

namespace {
int request_line(int chip, int line, std::uint64_t flags) {
  gpio_v2_line_request request{};
  request.offsets[0] = line;
  request.num_lines = 1;
  request.config.flags = flags;
  std::strcpy(request.consumer, "evv-blink");
  if (ioctl(chip, GPIO_V2_GET_LINE_IOCTL, &request) < 0) return -1;
  return request.fd;
}

void print_interval(const Blink& app) {
  std::printf("Blink interval: %lu ms\n", static_cast<unsigned long>(app.interval_ms()));
  std::fflush(stdout);
}
}

int main(int argc, char** argv) {
  if (argc == 2 && std::strcmp(argv[1], "--help") == 0) {
    std::puts("Usage: blink [--gpiochip /dev/gpiochipN]");
    return 0;
  }
  if (argc != 1 && (argc != 3 || std::strcmp(argv[1], "--gpiochip") != 0)) {
    std::fputs("Usage: blink [--gpiochip /dev/gpiochipN]\n", stderr);
    return 2;
  }
  const char* device = argc == 3 ? argv[2] : pins::gpiochip;
  int button = -1;
  int led = -1;
  if (pins::button >= 0 || pins::led >= 0) {
    const int chip = open(device, O_RDONLY | O_CLOEXEC);
    if (chip < 0) {
      std::perror(device);
      return 1;
    }
    if (pins::button >= 0) {
      button = request_line(chip, pins::button, GPIO_V2_LINE_FLAG_INPUT |
                            GPIO_V2_LINE_FLAG_ACTIVE_LOW | GPIO_V2_LINE_FLAG_BIAS_PULL_UP);
      if (button < 0) {
        std::perror("request button GPIO");
        return 1;
      }
    }
    if (pins::led >= 0) {
      led = request_line(chip, pins::led, GPIO_V2_LINE_FLAG_OUTPUT);
      if (led < 0) {
        std::perror("request LED GPIO");
        return 1;
      }
    }
    close(chip);
  }

  using namespace std::chrono;
  const auto start = steady_clock::now();
  Blink app;
  print_interval(app);
  while (true) {
    gpio_v2_line_values input{};
    input.mask = 1;
    if (button >= 0 && ioctl(button, GPIO_V2_LINE_GET_VALUES_IOCTL, &input) < 0) {
      std::perror("read button GPIO");
      return 1;
    }
    const auto elapsed = duration_cast<milliseconds>(steady_clock::now() - start);
    const auto previous_interval = app.interval_ms();
    if (app.update(input.bits != 0, static_cast<std::uint32_t>(elapsed.count())) && led >= 0) {
      gpio_v2_line_values output{};
      output.mask = 1;
      output.bits = app.led_on();
      if (ioctl(led, GPIO_V2_LINE_SET_VALUES_IOCTL, &output) < 0) {
        std::perror("write LED GPIO");
        return 1;
      }
    }
    if (app.interval_ms() != previous_interval) print_interval(app);
    std::this_thread::sleep_for(milliseconds(1));
  }
}
