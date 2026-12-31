#ifndef EVV_VBUS_C_H
#define EVV_VBUS_C_H

#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define VBUS_MAX_LINE_BYTES 1048576U
#define VBUS_MAX_I2C_MSGS   42U
#define VBUS_MAX_SPI_BYTES  131072U
#define VBUS_DEFAULT_TIMEOUT_MS 1000

typedef struct {
    bool is_read;
    const uint8_t *write_data;
    size_t len;
} vbus_i2c_msg_t;

typedef struct {
    int listen_fd;
    uint16_t bound_port;
    int peer_fd[128];
    pthread_mutex_t lock;
    pthread_mutex_t bus_lock;
    pthread_t accept_thread;
    volatile int closing;
} vbus_i2c_bus_t;

typedef struct {
    int listen_fd;
    uint16_t bound_port;
    int peer_fd;
    pthread_mutex_t lock;
    pthread_mutex_t bus_lock;
    pthread_t accept_thread;
    volatile int closing;
} vbus_spi_bus_t;

int vbus_error_to_errno(const char *code);

int vbus_i2c_start(vbus_i2c_bus_t *bus, const char *host, uint16_t port, const char *port_file);
int vbus_i2c_transfer(vbus_i2c_bus_t *bus,
                      uint8_t addr,
                      const vbus_i2c_msg_t *msgs,
                      size_t nmsgs,
                      uint8_t *read_buf,
                      size_t read_cap,
                      int timeout_ms);
void vbus_i2c_close(vbus_i2c_bus_t *bus);

int vbus_spi_start(vbus_spi_bus_t *bus, const char *host, uint16_t port, const char *port_file);
int vbus_spi_transfer(vbus_spi_bus_t *bus,
                      const uint8_t *tx,
                      uint8_t *rx,
                      size_t len,
                      int dc,
                      bool read_miso,
                      bool release,
                      int mode,
                      uint32_t hz,
                      int timeout_ms);
void vbus_spi_close(vbus_spi_bus_t *bus);

#endif
