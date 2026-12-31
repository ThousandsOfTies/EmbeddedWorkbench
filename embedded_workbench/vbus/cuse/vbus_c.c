#define _POSIX_C_SOURCE 200809L

#include "vbus_c.h"

#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

/* ------------------------------------------------------------------ */
/* Helpers                                                             */
/* ------------------------------------------------------------------ */

static int64_t monotonic_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void close_fd(int fd) {
    if (fd >= 0) {
        shutdown(fd, SHUT_RDWR);
        close(fd);
    }
}

static void set_nodelay(int fd) {
    int one = 1;
    (void)setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
}

static int bind_listener(const char *host, uint16_t port, uint16_t *out_port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    if (!host || !host[0]) host = "127.0.0.1";
    if (inet_pton(AF_INET, host, &addr.sin_addr) != 1) {
        close(fd);
        errno = EINVAL;
        return -1;
    }

    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(fd);
        return -1;
    }
    if (listen(fd, 16) < 0) {
        close(fd);
        return -1;
    }

    socklen_t alen = sizeof(addr);
    if (getsockname(fd, (struct sockaddr *)&addr, &alen) < 0) {
        close(fd);
        return -1;
    }
    *out_port = ntohs(addr.sin_port);
    return fd;
}

static int publish_endpoint(const char *host, uint16_t port, const char *port_file) {
    if (!host || !host[0]) host = "127.0.0.1";
    printf("EVV LISTEN tcp://%s:%u\n", host, (unsigned)port);
    fflush(stdout);

    if (!port_file || !port_file[0]) return 0;
    size_t tmp_len = strlen(port_file) + 16;
    char *tmp = malloc(tmp_len);
    if (!tmp) return -ENOMEM;
    snprintf(tmp, tmp_len, "%s.tmp.%ld", port_file, (long)getpid());
    FILE *fp = fopen(tmp, "wb");
    if (!fp) {
        int e = errno;
        free(tmp);
        return -e;
    }
    fprintf(fp, "tcp://%s:%u\n", host, (unsigned)port);
    if (fflush(fp) != 0 || fclose(fp) != 0) {
        int e = errno ? errno : EIO;
        unlink(tmp);
        free(tmp);
        return -e;
    }
    if (rename(tmp, port_file) != 0) {
        int e = errno;
        unlink(tmp);
        free(tmp);
        return -e;
    }
    free(tmp);
    return 0;
}

static int send_all(int fd, const uint8_t *buf, size_t len, int timeout_ms) {
    int64_t deadline = monotonic_ms() + timeout_ms;
    size_t sent = 0;
    while (sent < len) {
        int64_t rem = deadline - monotonic_ms();
        if (rem <= 0) return -ETIMEDOUT;
        struct pollfd pfd = { .fd = fd, .events = POLLOUT, .revents = 0 };
        int pr = poll(&pfd, 1, (int)rem);
        if (pr < 0) {
            if (errno == EINTR) continue;
            return -EIO;
        }
        if (pr == 0) return -ETIMEDOUT;
        ssize_t n = send(fd, buf + sent, len - sent, MSG_NOSIGNAL);
        if (n < 0) {
            if (errno == EINTR) continue;
            return -EIO;
        }
        sent += (size_t)n;
    }
    return 0;
}

static int recv_line(int fd, char *buf, size_t cap, int timeout_ms) {
    int64_t deadline = monotonic_ms() + timeout_ms;
    size_t pos = 0;
    while (pos + 1 < cap) {
        int64_t rem = deadline - monotonic_ms();
        if (rem <= 0) return -ETIMEDOUT;
        struct pollfd pfd = { .fd = fd, .events = POLLIN, .revents = 0 };
        int pr = poll(&pfd, 1, (int)rem);
        if (pr < 0) {
            if (errno == EINTR) continue;
            return -EIO;
        }
        if (pr == 0) return -ETIMEDOUT;
        char ch = 0;
        ssize_t n = recv(fd, &ch, 1, 0);
        if (n < 0) {
            if (errno == EINTR) continue;
            return -EIO;
        }
        if (n == 0) return -EIO;
        if (ch == '\n') {
            buf[pos] = '\0';
            if (pos == 0) return -EINVAL;
            if ((uint8_t)buf[0] == 0xef && pos >= 3 &&
                (uint8_t)buf[1] == 0xbb && (uint8_t)buf[2] == 0xbf) {
                return -EINVAL;
            }
            return (int)pos;
        }
        buf[pos++] = ch;
    }
    return -EINVAL;
}

int vbus_error_to_errno(const char *code) {
    if (!code) return EIO;
    if (strcmp(code, "BUSY") == 0) return EBUSY;
    if (strcmp(code, "DENIED") == 0) return EACCES;
    if (strcmp(code, "INVALID") == 0) return EINVAL;
    if (strcmp(code, "UNSUPPORTED") == 0) return EOPNOTSUPP;
    if (strcmp(code, "NACK_ADDR") == 0) return ENXIO;
    if (strcmp(code, "NACK_DATA") == 0) return EREMOTEIO;
    if (strcmp(code, "TIMEOUT") == 0) return ETIMEDOUT;
    if (strcmp(code, "DISCONNECTED") == 0) return EIO;
    return EIO;
}

/* ------------------------------------------------------------------ */
/* Minimal strict JSON helpers for protocol v1                         */
/* ------------------------------------------------------------------ */

static const char *skip_ws(const char *p) {
    while (*p == ' ' || *p == '\t' || *p == '\r') ++p;
    return p;
}

static bool parse_uint_range(const char **pp, unsigned long min_v, unsigned long max_v, unsigned long *out) {
    const char *p = skip_ws(*pp);
    if (!isdigit((unsigned char)*p)) return false;
    char *end = NULL;
    errno = 0;
    unsigned long v = strtoul(p, &end, 10);
    if (errno != 0 || end == p || v < min_v || v > max_v) return false;
    *out = v;
    *pp = end;
    return true;
}

static int parse_error_obj(const char *line) {
    const char *p = skip_ws(line);
    if (strncmp(p, "{\"error\":\"", 10) != 0) return 0;
    p += 10;
    const char *end = strchr(p, '"');
    if (!end || (size_t)(end - p) >= 32) return -EINVAL;
    char code[32];
    memcpy(code, p, (size_t)(end - p));
    code[end - p] = '\0';
    p = skip_ws(end + 1);
    if (*p != '}') return -EINVAL;
    p = skip_ws(p + 1);
    if (*p != '\0') return -EINVAL;
    return -vbus_error_to_errno(code);
}

static bool is_ok_true(const char *line) {
    const char *p = skip_ws(line);
    if (strncmp(p, "{", 1) != 0) return false;
    p = skip_ws(p + 1);
    if (strncmp(p, "\"ok\"", 4) != 0) return false;
    p = skip_ws(p + 4);
    if (*p != ':') return false;
    p = skip_ws(p + 1);
    if (strncmp(p, "true", 4) != 0) return false;
    p = skip_ws(p + 4);
    if (*p != '}') return false;
    p = skip_ws(p + 1);
    return *p == '\0';
}

/* Parse exact {"address":0..127} with no unknown keys. */
static int parse_i2c_registration(const char *line, uint8_t *out_addr) {
    const char *p = skip_ws(line);
    if (*p != '{') return -EINVAL;
    p = skip_ws(p + 1);
    if (strncmp(p, "\"address\"", 9) != 0) return -EINVAL;
    p = skip_ws(p + 9);
    if (*p != ':') return -EINVAL;
    p = skip_ws(p + 1);
    unsigned long addr = 0;
    if (!parse_uint_range(&p, 0, 127, &addr)) return -EINVAL;
    p = skip_ws(p);
    if (*p != '}') return -EINVAL;
    p = skip_ws(p + 1);
    if (*p != '\0') return -EINVAL;
    *out_addr = (uint8_t)addr;
    return 0;
}

/* Parse exact {"reads":[[b0,b1,...],...]} matching expected read lengths. */
static int parse_i2c_reads(const char *line,
                           const vbus_i2c_msg_t *msgs,
                           size_t nmsgs,
                           uint8_t *read_buf,
                           size_t read_cap) {
    const char *p = skip_ws(line);
    if (*p != '{') return -EINVAL;
    p = skip_ws(p + 1);
    if (strncmp(p, "\"reads\"", 7) != 0) return -EINVAL;
    p = skip_ws(p + 7);
    if (*p != ':') return -EINVAL;
    p = skip_ws(p + 1);
    if (*p != '[') return -EINVAL;
    ++p;

    size_t out_pos = 0;
    size_t read_idx = 0;
    for (size_t i = 0; i < nmsgs; ++i) {
        if (!msgs[i].is_read) continue;
        if (read_idx > 0) {
            p = skip_ws(p);
            if (*p != ',') return -EINVAL;
            ++p;
        }
        p = skip_ws(p);
        if (*p != '[') return -EINVAL;
        ++p;
        if (out_pos + msgs[i].len > read_cap) return -EINVAL;
        for (size_t b = 0; b < msgs[i].len; ++b) {
            if (b > 0) {
                p = skip_ws(p);
                if (*p != ',') return -EINVAL;
                ++p;
            }
            unsigned long v = 0;
            if (!parse_uint_range(&p, 0, 255, &v)) return -EINVAL;
            read_buf[out_pos++] = (uint8_t)v;
        }
        p = skip_ws(p);
        if (*p != ']') return -EINVAL;
        ++p;
        ++read_idx;
    }

    p = skip_ws(p);
    if (*p != ']') return -EINVAL;
    p = skip_ws(p + 1);
    if (*p != '}') return -EINVAL;
    p = skip_ws(p + 1);
    if (*p != '\0') return -EINVAL;
    return 0;
}

/* Parse exact {"data":[b0,b1,...]} with exact expected length. */
static int parse_spi_data(const char *line, uint8_t *rx, size_t expected_len) {
    const char *p = skip_ws(line);
    if (*p != '{') return -EINVAL;
    p = skip_ws(p + 1);
    if (strncmp(p, "\"data\"", 6) != 0) return -EINVAL;
    p = skip_ws(p + 6);
    if (*p != ':') return -EINVAL;
    p = skip_ws(p + 1);
    if (*p != '[') return -EINVAL;
    ++p;
    for (size_t b = 0; b < expected_len; ++b) {
        if (b > 0) {
            p = skip_ws(p);
            if (*p != ',') return -EINVAL;
            ++p;
        }
        unsigned long v = 0;
        if (!parse_uint_range(&p, 0, 255, &v)) return -EINVAL;
        if (rx) rx[b] = (uint8_t)v;
    }
    p = skip_ws(p);
    if (*p != ']') return -EINVAL;
    p = skip_ws(p + 1);
    if (*p != '}') return -EINVAL;
    p = skip_ws(p + 1);
    if (*p != '\0') return -EINVAL;
    return 0;
}

/* Dynamic byte buffer builder */
typedef struct {
    uint8_t *data;
    size_t len;
    size_t cap;
} byte_buf_t;

static int buf_reserve(byte_buf_t *b, size_t extra) {
    if (b->len + extra <= b->cap) return 0;
    size_t ncap = b->cap ? b->cap * 2 : 256;
    while (ncap < b->len + extra) ncap *= 2;
    if (ncap > VBUS_MAX_LINE_BYTES + 2) return -EINVAL;
    uint8_t *p = realloc(b->data, ncap);
    if (!p) return -ENOMEM;
    b->data = p;
    b->cap = ncap;
    return 0;
}

static int buf_append_str(byte_buf_t *b, const char *s) {
    size_t n = strlen(s);
    int err = buf_reserve(b, n);
    if (err) return err;
    memcpy(b->data + b->len, s, n);
    b->len += n;
    return 0;
}

static int buf_append_bytes_json(byte_buf_t *b, const uint8_t *src, size_t len) {
    int err = buf_append_str(b, "[");
    if (err) return err;
    char num[8];
    for (size_t i = 0; i < len; ++i) {
        int n = snprintf(num, sizeof(num), i == 0 ? "%u" : ",%u", (unsigned)src[i]);
        err = buf_reserve(b, (size_t)n);
        if (err) return err;
        memcpy(b->data + b->len, num, (size_t)n);
        b->len += (size_t)n;
    }
    return buf_append_str(b, "]");
}

/* ------------------------------------------------------------------ */
/* I2C bus adapter D                                                   */
/* ------------------------------------------------------------------ */

static void *i2c_accept_loop(void *arg) {
    vbus_i2c_bus_t *bus = arg;
    char line[1024];
    while (!bus->closing) {
        struct pollfd pfd = { .fd = bus->listen_fd, .events = POLLIN, .revents = 0 };
        int pr = poll(&pfd, 1, 100);
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (pr == 0) continue;
        int conn = accept(bus->listen_fd, NULL, NULL);
        if (conn < 0) {
            if (bus->closing) break;
            continue;
        }
        set_nodelay(conn);

        int r = recv_line(conn, line, sizeof(line), 5000);
        if (r < 0) {
            close_fd(conn);
            continue;
        }
        uint8_t addr = 0;
        if (parse_i2c_registration(line, &addr) != 0) {
            const char *resp = "{\"error\":\"INVALID\"}\n";
            (void)send_all(conn, (const uint8_t *)resp, strlen(resp), 1000);
            close_fd(conn);
            continue;
        }

        bool busy = false;
        pthread_mutex_lock(&bus->lock);
        if (bus->peer_fd[addr] >= 0) {
            busy = true;
        } else {
            bus->peer_fd[addr] = conn;
        }
        pthread_mutex_unlock(&bus->lock);

        if (busy) {
            const char *resp = "{\"error\":\"BUSY\"}\n";
            (void)send_all(conn, (const uint8_t *)resp, strlen(resp), 1000);
            close_fd(conn);
            continue;
        }

        const char *ok = "{\"ok\":true}\n";
        if (send_all(conn, (const uint8_t *)ok, strlen(ok), 1000) != 0) {
            pthread_mutex_lock(&bus->lock);
            if (bus->peer_fd[addr] == conn) bus->peer_fd[addr] = -1;
            pthread_mutex_unlock(&bus->lock);
            close_fd(conn);
        }
    }
    return NULL;
}

int vbus_i2c_start(vbus_i2c_bus_t *bus, const char *host, uint16_t port, const char *port_file) {
    memset(bus, 0, sizeof(*bus));
    bus->listen_fd = -1;
    for (int i = 0; i < 128; ++i) bus->peer_fd[i] = -1;
    pthread_mutex_init(&bus->lock, NULL);
    pthread_mutex_init(&bus->bus_lock, NULL);

    uint16_t bound = 0;
    bus->listen_fd = bind_listener(host, port, &bound);
    if (bus->listen_fd < 0) return -errno;
    bus->bound_port = bound;

    int perr = publish_endpoint(host, bound, port_file);
    if (perr != 0) {
        close_fd(bus->listen_fd);
        bus->listen_fd = -1;
        return perr;
    }

    if (pthread_create(&bus->accept_thread, NULL, i2c_accept_loop, bus) != 0) {
        int e = errno;
        close_fd(bus->listen_fd);
        bus->listen_fd = -1;
        return -e;
    }
    return 0;
}

int vbus_i2c_transfer(vbus_i2c_bus_t *bus,
                      uint8_t addr,
                      const vbus_i2c_msg_t *msgs,
                      size_t nmsgs,
                      uint8_t *read_buf,
                      size_t read_cap,
                      int timeout_ms) {
    if (addr > 0x7f || !msgs || nmsgs == 0 || nmsgs > VBUS_MAX_I2C_MSGS) return -EINVAL;
    if (timeout_ms < 1 || timeout_ms > 60000) return -EINVAL;

    byte_buf_t req = {0};
    bool has_read = false;
    int err = buf_append_str(&req, "{\"messages\":[");
    for (size_t i = 0; !err && i < nmsgs; ++i) {
        if (i > 0) err = buf_append_str(&req, ",");
        if (err) break;
        if (msgs[i].is_read) {
            has_read = true;
            char tmp[48];
            snprintf(tmp, sizeof(tmp), "{\"read\":%zu}", msgs[i].len);
            err = buf_append_str(&req, tmp);
        } else {
            err = buf_append_str(&req, "{\"write\":");
            if (!err) err = buf_append_bytes_json(&req, msgs[i].write_data, msgs[i].len);
            if (!err) err = buf_append_str(&req, "}");
        }
    }
    if (!err) err = buf_append_str(&req, "]}\n");
    if (err) {
        free(req.data);
        return err;
    }

    pthread_mutex_lock(&bus->bus_lock);
    pthread_mutex_lock(&bus->lock);
    int fd = bus->peer_fd[addr];
    pthread_mutex_unlock(&bus->lock);
    if (fd < 0) {
        pthread_mutex_unlock(&bus->bus_lock);
        free(req.data);
        return -ENXIO;
    }

    char *resp = malloc(VBUS_MAX_LINE_BYTES + 2);
    if (!resp) {
        pthread_mutex_unlock(&bus->bus_lock);
        free(req.data);
        return -ENOMEM;
    }

    err = send_all(fd, req.data, req.len, timeout_ms);
    if (!err) {
        int r = recv_line(fd, resp, VBUS_MAX_LINE_BYTES + 2, timeout_ms);
        if (r < 0) err = r;
    }
    if (!err) {
        int remote_err = parse_error_obj(resp);
        if (remote_err != 0) {
            err = remote_err;
        } else if (!has_read) {
            if (!is_ok_true(resp)) err = -EINVAL;
        } else {
            err = parse_i2c_reads(resp, msgs, nmsgs, read_buf, read_cap);
        }
    }

    if (err == -ETIMEDOUT || err == -EIO || err == -EINVAL) {
        pthread_mutex_lock(&bus->lock);
        if (bus->peer_fd[addr] == fd) bus->peer_fd[addr] = -1;
        pthread_mutex_unlock(&bus->lock);
        close_fd(fd);
    }

    free(resp);
    free(req.data);
    pthread_mutex_unlock(&bus->bus_lock);
    return err;
}

void vbus_i2c_close(vbus_i2c_bus_t *bus) {
    bus->closing = 1;
    if (bus->listen_fd >= 0) {
        close_fd(bus->listen_fd);
        bus->listen_fd = -1;
    }
    if (bus->accept_thread) {
        pthread_join(bus->accept_thread, NULL);
        bus->accept_thread = 0;
    }
    pthread_mutex_lock(&bus->lock);
    for (int i = 0; i < 128; ++i) {
        if (bus->peer_fd[i] >= 0) {
            close_fd(bus->peer_fd[i]);
            bus->peer_fd[i] = -1;
        }
    }
    pthread_mutex_unlock(&bus->lock);
    pthread_mutex_destroy(&bus->lock);
    pthread_mutex_destroy(&bus->bus_lock);
}

/* ------------------------------------------------------------------ */
/* SPI bus adapter D (single client per CS)                            */
/* ------------------------------------------------------------------ */

static void *spi_accept_loop(void *arg) {
    vbus_spi_bus_t *bus = arg;
    while (!bus->closing) {
        struct pollfd pfd = { .fd = bus->listen_fd, .events = POLLIN, .revents = 0 };
        int pr = poll(&pfd, 1, 100);
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (pr == 0) continue;
        int conn = accept(bus->listen_fd, NULL, NULL);
        if (conn < 0) {
            if (bus->closing) break;
            continue;
        }
        set_nodelay(conn);

        pthread_mutex_lock(&bus->lock);
        if (bus->peer_fd >= 0) {
            pthread_mutex_unlock(&bus->lock);
            close_fd(conn);
            continue;
        }
        bus->peer_fd = conn;
        pthread_mutex_unlock(&bus->lock);
    }
    return NULL;
}

int vbus_spi_start(vbus_spi_bus_t *bus, const char *host, uint16_t port, const char *port_file) {
    memset(bus, 0, sizeof(*bus));
    bus->listen_fd = -1;
    bus->peer_fd = -1;
    pthread_mutex_init(&bus->lock, NULL);
    pthread_mutex_init(&bus->bus_lock, NULL);

    uint16_t bound = 0;
    bus->listen_fd = bind_listener(host, port, &bound);
    if (bus->listen_fd < 0) return -errno;
    bus->bound_port = bound;

    int perr = publish_endpoint(host, bound, port_file);
    if (perr != 0) {
        close_fd(bus->listen_fd);
        bus->listen_fd = -1;
        return perr;
    }

    if (pthread_create(&bus->accept_thread, NULL, spi_accept_loop, bus) != 0) {
        int e = errno;
        close_fd(bus->listen_fd);
        bus->listen_fd = -1;
        return -e;
    }
    return 0;
}

int vbus_spi_transfer(vbus_spi_bus_t *bus,
                      const uint8_t *tx,
                      uint8_t *rx,
                      size_t len,
                      int dc,
                      bool read_miso,
                      bool release,
                      int mode,
                      uint32_t hz,
                      int timeout_ms) {
    if (len == 0 || len > VBUS_MAX_SPI_BYTES) return -EINVAL;
    if (timeout_ms < 1 || timeout_ms > 60000) return -EINVAL;

    byte_buf_t req = {0};
    uint8_t *zeros = NULL;
    const uint8_t *src = tx;
    if (!src) {
        zeros = calloc(len, 1);
        if (!zeros) return -ENOMEM;
        src = zeros;
    }

    int err = buf_append_str(&req, "{\"data\":");
    if (!err) err = buf_append_bytes_json(&req, src, len);
    free(zeros);

    char meta[128];
    if (!err && (dc == 0 || dc == 1)) {
        snprintf(meta, sizeof(meta), ",\"dc\":%d", dc);
        err = buf_append_str(&req, meta);
    }
    if (!err && read_miso) err = buf_append_str(&req, ",\"read\":true");
    if (!err && !release) err = buf_append_str(&req, ",\"release\":false");
    if (!err && mode >= 0 && mode <= 3) {
        snprintf(meta, sizeof(meta), ",\"mode\":%d", mode);
        err = buf_append_str(&req, meta);
    }
    if (!err && hz > 0) {
        snprintf(meta, sizeof(meta), ",\"hz\":%u", (unsigned)hz);
        err = buf_append_str(&req, meta);
    }
    if (!err) err = buf_append_str(&req, "}\n");
    if (err) {
        free(req.data);
        return err;
    }

    pthread_mutex_lock(&bus->bus_lock);
    pthread_mutex_lock(&bus->lock);
    int fd = bus->peer_fd;
    pthread_mutex_unlock(&bus->lock);
    if (fd < 0) {
        pthread_mutex_unlock(&bus->bus_lock);
        free(req.data);
        return -EIO;
    }

    char *resp = malloc(VBUS_MAX_LINE_BYTES + 2);
    if (!resp) {
        pthread_mutex_unlock(&bus->bus_lock);
        free(req.data);
        return -ENOMEM;
    }

    err = send_all(fd, req.data, req.len, timeout_ms);
    if (!err) {
        int r = recv_line(fd, resp, VBUS_MAX_LINE_BYTES + 2, timeout_ms);
        if (r < 0) err = r;
    }
    if (!err) {
        int remote_err = parse_error_obj(resp);
        if (remote_err != 0) {
            err = remote_err;
        } else if (read_miso) {
            err = parse_spi_data(resp, rx, len);
        } else {
            if (!is_ok_true(resp)) err = -EINVAL;
        }
    }

    if (err != 0) {
        pthread_mutex_lock(&bus->lock);
        if (bus->peer_fd == fd) bus->peer_fd = -1;
        pthread_mutex_unlock(&bus->lock);
        close_fd(fd);
    }

    free(resp);
    free(req.data);
    pthread_mutex_unlock(&bus->bus_lock);
    return err;
}

void vbus_spi_close(vbus_spi_bus_t *bus) {
    bus->closing = 1;
    if (bus->listen_fd >= 0) {
        close_fd(bus->listen_fd);
        bus->listen_fd = -1;
    }
    if (bus->accept_thread) {
        pthread_join(bus->accept_thread, NULL);
        bus->accept_thread = 0;
    }
    pthread_mutex_lock(&bus->lock);
    if (bus->peer_fd >= 0) {
        close_fd(bus->peer_fd);
        bus->peer_fd = -1;
    }
    pthread_mutex_unlock(&bus->lock);
    pthread_mutex_destroy(&bus->lock);
    pthread_mutex_destroy(&bus->bus_lock);
}
