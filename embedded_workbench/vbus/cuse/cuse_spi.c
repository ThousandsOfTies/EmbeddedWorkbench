/*
 * cuse_spi.c — Raw v1 SPI bus adapter (D) over Linux CUSE.
 *
 * Replaces separate display/RFID stubs with one bus-scoped spidev daemon.
 * Forwards raw MOSI/MISO transfers and synchronized D/C GPIO state over
 * protocol v1 TCP JSON Lines to any external virtual controller (C).
 */

#define FUSE_USE_VERSION 31
#define _POSIX_C_SOURCE 200809L

#include <fuse3/cuse_lowlevel.h>
#include <fuse3/fuse_opt.h>

#include <linux/spi/spidev.h>

#include <dirent.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/uio.h>

#include "vbus_c.h"

#define MAX_XFERS 64

static uint8_t  g_spi_mode  = 0;
static uint8_t  g_spi_lsb   = 0;
static uint8_t  g_spi_bits  = 8;
static uint32_t g_spi_speed = 10000000;
static uint32_t g_spi_mode32 = 0;

static int g_dc_line = -1;
static int g_timeout_ms = VBUS_DEFAULT_TIMEOUT_MS;
static vbus_spi_bus_t g_bus;

static void parse_listen(const char *spec, char *host, size_t host_cap, uint16_t *port) {
    const char *colon = strrchr(spec, ':');
    if (!colon) {
        strncpy(host, spec, host_cap - 1);
        host[host_cap - 1] = '\0';
        *port = 0;
        return;
    }
    size_t hlen = (size_t)(colon - spec);
    if (hlen >= host_cap) hlen = host_cap - 1;
    memcpy(host, spec, hlen);
    host[hlen] = '\0';
    *port = (uint16_t)strtoul(colon + 1, NULL, 10);
}

/* Sample D/C line level from gpio-sim sysfs synchronously with the SPI transfer. */
static int sample_dc_level(void) {
    if (g_dc_line < 0) return -1;
    const char *plat = "/sys/devices/platform";
    DIR *d = opendir(plat);
    if (!d) return -1;
    struct dirent *ent;
    int level = -1;
    while ((ent = readdir(d)) != NULL && level < 0) {
        if (strncmp(ent->d_name, "gpio-sim.", 9) != 0) continue;
        char sim_dir[512];
        snprintf(sim_dir, sizeof(sim_dir), "%s/%s", plat, ent->d_name);
        DIR *sd = opendir(sim_dir);
        if (!sd) continue;
        struct dirent *sent;
        while ((sent = readdir(sd)) != NULL && level < 0) {
            if (strncmp(sent->d_name, "gpiochip", 8) != 0) continue;
            char val_path[1024];
            int n = snprintf(val_path, sizeof(val_path), "%s/%s/sim_gpio%d/value", sim_dir, sent->d_name, g_dc_line);
            if (n < 0 || (size_t)n >= sizeof(val_path)) continue;
            FILE *fp = fopen(val_path, "r");
            if (!fp) continue;
            int ch = fgetc(fp);
            fclose(fp);
            if (ch == '0' || ch == '1') level = (ch == '1') ? 1 : 0;
        }
        closedir(sd);
    }
    closedir(d);
    return level;
}

static void spi_open(fuse_req_t req, struct fuse_file_info *fi) {
    fuse_reply_open(req, fi);
}

static void spi_release(fuse_req_t req, struct fuse_file_info *fi) {
    (void)fi;
    fuse_reply_err(req, 0);
}

static void spi_write(fuse_req_t req, const char *buf, size_t size, off_t off, struct fuse_file_info *fi) {
    (void)off;
    (void)fi;
    if (size == 0 || size > VBUS_MAX_SPI_BYTES) {
        fuse_reply_err(req, EINVAL);
        return;
    }
    int dc = sample_dc_level();
    int rc = vbus_spi_transfer(
        &g_bus, (const uint8_t *)buf, NULL, size, dc, false, true, g_spi_mode & 3, g_spi_speed, g_timeout_ms
    );
    if (rc != 0) {
        fuse_reply_err(req, -rc);
    } else {
        fuse_reply_write(req, size);
    }
}

static void scalar_rd(fuse_req_t req, void *arg, size_t out_bufsz, const void *val, size_t sz) {
    if (out_bufsz == 0) {
        struct iovec out = { .iov_base = arg, .iov_len = sz };
        fuse_reply_ioctl_retry(req, NULL, 0, &out, 1);
        return;
    }
    fuse_reply_ioctl(req, 0, val, sz);
}

static void scalar_wr(fuse_req_t req, void *arg, const void *in_buf, size_t in_bufsz, void *dst, size_t sz) {
    if (in_bufsz < sz) {
        struct iovec in = { .iov_base = arg, .iov_len = sz };
        fuse_reply_ioctl_retry(req, &in, 1, NULL, 0);
        return;
    }
    memcpy(dst, in_buf, sz);
    fuse_reply_ioctl(req, 0, NULL, 0);
}

static void handle_spi_message(fuse_req_t req, int cmd, void *arg,
                               const void *in_buf, size_t in_bufsz, size_t out_bufsz) {
    (void)out_bufsz;
    size_t arr_size = _IOC_SIZE((unsigned)cmd);
    int n = (int)(arr_size / sizeof(struct spi_ioc_transfer));
    if (n <= 0 || n > MAX_XFERS) {
        fuse_reply_err(req, EINVAL);
        return;
    }

    if (in_bufsz < arr_size) {
        struct iovec in = { .iov_base = arg, .iov_len = arr_size };
        fuse_reply_ioctl_retry(req, &in, 1, NULL, 0);
        return;
    }

    const struct spi_ioc_transfer *tr = in_buf;
    size_t tx_total = 0;
    for (int i = 0; i < n; ++i) {
        if (tr[i].tx_buf) tx_total += tr[i].len;
    }

    if (in_bufsz < arr_size + tx_total) {
        struct iovec in_iov[1 + MAX_XFERS];
        struct iovec out_iov[MAX_XFERS];
        int ic = 0, oc = 0;
        in_iov[ic++] = (struct iovec){ .iov_base = arg, .iov_len = arr_size };
        for (int i = 0; i < n; ++i) {
            if (tr[i].tx_buf) {
                in_iov[ic++] = (struct iovec){ .iov_base = (void *)(uintptr_t)tr[i].tx_buf, .iov_len = tr[i].len };
            }
            if (tr[i].rx_buf) {
                out_iov[oc++] = (struct iovec){ .iov_base = (void *)(uintptr_t)tr[i].rx_buf, .iov_len = tr[i].len };
            }
        }
        fuse_reply_ioctl_retry(req, in_iov, (size_t)ic, oc ? out_iov : NULL, (size_t)oc);
        return;
    }

    const uint8_t *tx_cursor = (const uint8_t *)in_buf + arr_size;
    size_t rx_total = 0;
    size_t total_len = 0;
    for (int i = 0; i < n; ++i) {
        if (tr[i].rx_buf) rx_total += tr[i].len;
        total_len += tr[i].len;
    }

    uint8_t *out = rx_total ? malloc(rx_total) : NULL;
    if (rx_total && !out) {
        fuse_reply_err(req, ENOMEM);
        return;
    }
    size_t out_pos = 0;
    int dc = sample_dc_level();

    for (int i = 0; i < n; ++i) {
        size_t len = tr[i].len;
        if (len == 0) continue;
        const uint8_t *tx = tr[i].tx_buf ? tx_cursor : NULL;
        uint8_t *rx = tr[i].rx_buf ? (out + out_pos) : NULL;
        bool release = (i == n - 1) ? !tr[i].cs_change : (tr[i].cs_change != 0);
        uint32_t hz = tr[i].speed_hz ? tr[i].speed_hz : g_spi_speed;

        int rc = vbus_spi_transfer(
            &g_bus, tx, rx, len, dc, tr[i].rx_buf != 0, release, g_spi_mode & 3, hz, g_timeout_ms
        );
        if (rc != 0) {
            free(out);
            fuse_reply_err(req, -rc);
            return;
        }
        if (tr[i].rx_buf) out_pos += len;
        if (tr[i].tx_buf) tx_cursor += len;
    }

    fuse_reply_ioctl(req, (int)total_len, out, out_pos);
    free(out);
}

static void spi_ioctl(fuse_req_t req, int cmd, void *arg,
                      struct fuse_file_info *fi, unsigned flags,
                      const void *in_buf, size_t in_bufsz, size_t out_bufsz) {
    (void)fi;
    (void)flags;

    if (_IOC_TYPE((unsigned)cmd) != SPI_IOC_MAGIC) {
        fuse_reply_err(req, ENOTTY);
        return;
    }
    unsigned nr = _IOC_NR((unsigned)cmd);
    if (nr == 0) {
        handle_spi_message(req, cmd, arg, in_buf, in_bufsz, out_bufsz);
        return;
    }
    int is_read = (_IOC_DIR((unsigned)cmd) & _IOC_READ) != 0;
    switch (nr) {
    case 1:
        if (is_read) scalar_rd(req, arg, out_bufsz, &g_spi_mode, sizeof(g_spi_mode));
        else         scalar_wr(req, arg, in_buf, in_bufsz, &g_spi_mode, sizeof(g_spi_mode));
        break;
    case 2:
        if (is_read) scalar_rd(req, arg, out_bufsz, &g_spi_lsb, sizeof(g_spi_lsb));
        else         scalar_wr(req, arg, in_buf, in_bufsz, &g_spi_lsb, sizeof(g_spi_lsb));
        break;
    case 3:
        if (is_read) scalar_rd(req, arg, out_bufsz, &g_spi_bits, sizeof(g_spi_bits));
        else         scalar_wr(req, arg, in_buf, in_bufsz, &g_spi_bits, sizeof(g_spi_bits));
        break;
    case 4:
        if (is_read) scalar_rd(req, arg, out_bufsz, &g_spi_speed, sizeof(g_spi_speed));
        else         scalar_wr(req, arg, in_buf, in_bufsz, &g_spi_speed, sizeof(g_spi_speed));
        break;
    case 5:
        if (is_read) scalar_rd(req, arg, out_bufsz, &g_spi_mode32, sizeof(g_spi_mode32));
        else         scalar_wr(req, arg, in_buf, in_bufsz, &g_spi_mode32, sizeof(g_spi_mode32));
        break;
    default:
        fuse_reply_err(req, ENOTTY);
        break;
    }
}

static const struct cuse_lowlevel_ops spi_clops = {
    .open    = spi_open,
    .release = spi_release,
    .write   = spi_write,
    .ioctl   = spi_ioctl,
};

int main(int argc, char *argv[]) {
    const char *devname = "spidev0.0";
    const char *listen = "127.0.0.1:0";
    const char *port_file = NULL;

    char **fuse_argv = malloc((size_t)(argc + 1) * sizeof(char *));
    if (!fuse_argv) return 1;
    int fuse_argc = 0;
    fuse_argv[fuse_argc++] = argv[0];
    for (int i = 1; i < argc; ++i) {
        if (strncmp(argv[i], "--devname=", 10) == 0) {
            devname = argv[i] + 10;
        } else if (strncmp(argv[i], "--dc-line=", 10) == 0) {
            g_dc_line = atoi(argv[i] + 10);
        } else if (strncmp(argv[i], "--listen=", 9) == 0) {
            listen = argv[i] + 9;
        } else if (strncmp(argv[i], "--port-file=", 12) == 0) {
            port_file = argv[i] + 12;
        } else if (strncmp(argv[i], "--timeout-ms=", 13) == 0) {
            g_timeout_ms = atoi(argv[i] + 13);
        } else {
            fuse_argv[fuse_argc++] = argv[i];
        }
    }
    fuse_argv[fuse_argc] = NULL;

    char host[64];
    uint16_t port = 0;
    parse_listen(listen, host, sizeof(host), &port);

    int rc = vbus_spi_start(&g_bus, host, port, port_file);
    if (rc != 0) {
        fprintf(stderr, "[evv-cuse-spi] failed to start v1 TCP adapter: %s\n", strerror(-rc));
        free(fuse_argv);
        return 1;
    }

    char dev_name_buf[64];
    snprintf(dev_name_buf, sizeof(dev_name_buf), "DEVNAME=%s", devname);
    const char *dev_info_argv[] = { dev_name_buf };

    struct cuse_info ci = {
        .dev_major     = 0,
        .dev_minor     = 0,
        .dev_info_argc = 1,
        .dev_info_argv = dev_info_argv,
        .flags         = CUSE_UNRESTRICTED_IOCTL,
    };
    struct fuse_args args = FUSE_ARGS_INIT(fuse_argc, fuse_argv);
    fprintf(stderr, "[evv-cuse-spi] /dev/%s (dc_line=%d) -> v1 tcp://%s:%u\n",
            devname, g_dc_line, host, (unsigned)g_bus.bound_port);
    int ret = cuse_lowlevel_main(args.argc, args.argv, &ci, &spi_clops, NULL);
    vbus_spi_close(&g_bus);
    free(fuse_argv);
    return ret;
}
