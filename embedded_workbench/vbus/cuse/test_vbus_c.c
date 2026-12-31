#define _POSIX_C_SOURCE 200809L

#include "vbus_c.h"

#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static void sleep_ms(long ms) {
    struct timespec ts = { .tv_sec = ms / 1000, .tv_nsec = (ms % 1000) * 1000000L };
    nanosleep(&ts, NULL);
}

static int connect_local(uint16_t port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    assert(fd >= 0);
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    assert(inet_pton(AF_INET, "127.0.0.1", &addr.sin_addr) == 1);
    assert(connect(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0);
    return fd;
}

static void *i2c_client_worker(void *arg) {
    uint16_t port = *(uint16_t *)arg;
    int fd = connect_local(port);
    const char *reg = "{\"address\":64}\n";
    assert(send(fd, reg, strlen(reg), 0) == (ssize_t)strlen(reg));
    char buf[512];
    ssize_t n = recv(fd, buf, sizeof(buf) - 1, 0);
    assert(n > 0);
    buf[n] = '\0';
    assert(strcmp(buf, "{\"ok\":true}\n") == 0);

    n = recv(fd, buf, sizeof(buf) - 1, 0);
    assert(n > 0);
    buf[n] = '\0';
    assert(strstr(buf, "\"write\":[6]") != NULL && strstr(buf, "\"read\":1") != NULL);
    const char *reply = "{\"reads\":[[42]]}\n";
    assert(send(fd, reply, strlen(reply), 0) == (ssize_t)strlen(reply));
    close(fd);
    return NULL;
}

static void test_i2c(void) {
    vbus_i2c_bus_t bus;
    assert(vbus_i2c_start(&bus, "127.0.0.1", 0, NULL) == 0);
    uint16_t port = bus.bound_port;

    /* Unregistered address -> ENXIO */
    uint8_t dummy = 0;
    vbus_i2c_msg_t rm = { .is_read = true, .len = 1 };
    assert(vbus_i2c_transfer(&bus, 0x41, &rm, 1, &dummy, 1, 500) == -ENXIO);

    pthread_t th;
    assert(pthread_create(&th, NULL, i2c_client_worker, &port) == 0);
    sleep_ms(50);

    /* Duplicate 0x40 -> BUSY */
    int dup = connect_local(port);
    const char *reg = "{\"address\":64}\n";
    assert(send(dup, reg, strlen(reg), 0) == (ssize_t)strlen(reg));
    char resp[128];
    ssize_t n = recv(dup, resp, sizeof(resp) - 1, 0);
    assert(n > 0);
    resp[n] = '\0';
    assert(strcmp(resp, "{\"error\":\"BUSY\"}\n") == 0);
    close(dup);

    uint8_t w = 6;
    uint8_t out = 0;
    vbus_i2c_msg_t msgs[2] = {
        { .is_read = false, .write_data = &w, .len = 1 },
        { .is_read = true, .write_data = NULL, .len = 1 },
    };
    assert(vbus_i2c_transfer(&bus, 0x40, msgs, 2, &out, 1, 1000) == 0);
    assert(out == 42);

    pthread_join(th, NULL);
    vbus_i2c_close(&bus);
}

static void *spi_client_worker(void *arg) {
    uint16_t port = *(uint16_t *)arg;
    int fd = connect_local(port);
    char buf[512];
    ssize_t n = recv(fd, buf, sizeof(buf) - 1, 0);
    assert(n > 0);
    buf[n] = '\0';
    assert(strstr(buf, "\"read\":true") != NULL);
    const char *reply = "{\"data\":[171]}\n";
    assert(send(fd, reply, strlen(reply), 0) == (ssize_t)strlen(reply));
    close(fd);
    return NULL;
}

static void test_spi(void) {
    vbus_spi_bus_t bus;
    assert(vbus_spi_start(&bus, "127.0.0.1", 0, NULL) == 0);
    uint16_t port = bus.bound_port;

    pthread_t th;
    assert(pthread_create(&th, NULL, spi_client_worker, &port) == 0);
    sleep_ms(50);

    uint8_t tx = 0x00, rx = 0x00;
    assert(vbus_spi_transfer(&bus, &tx, &rx, 1, 0, true, false, 0, 10000000, 1000) == 0);
    assert(rx == 0xAB);

    pthread_join(th, NULL);
    vbus_spi_close(&bus);
}

int main(void) {
    test_i2c();
    test_spi();
    printf("PASS: test_vbus_c\n");
    return 0;
}
