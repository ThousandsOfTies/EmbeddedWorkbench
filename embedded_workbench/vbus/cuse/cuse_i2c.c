/*
 * cuse_i2c.c — Raw v1 I2C bus adapter (D) over Linux CUSE.
 *
 * Exposes /dev/i2c-N and forwards raw I2C transactions as v1 JSON Lines
 * over a bus-scoped loopback TCP server. Zero IC-specific logic lives here;
 * virtual controllers (PCA9685, VL53L0X, SSD1306, etc.) connect as clients C.
 */

#define FUSE_USE_VERSION 31
#define _POSIX_C_SOURCE 200809L

#include <fuse3/cuse_lowlevel.h>
#include <fuse3/fuse_opt.h>

#include <linux/i2c.h>
#include <linux/i2c-dev.h>

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/uio.h>

#include "i2c_rdwr_plan.h"
#include "vbus_c.h"

typedef struct {
    uint16_t slave_addr;
    bool addr_set;
} i2c_session_t;

static vbus_i2c_bus_t g_bus;
static int g_timeout_ms = VBUS_DEFAULT_TIMEOUT_MS;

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

static void i2c_open(fuse_req_t req, struct fuse_file_info *fi) {
    i2c_session_t *s = calloc(1, sizeof(*s));
    if (!s) {
        fuse_reply_err(req, ENOMEM);
        return;
    }
    fi->fh = (uint64_t)(uintptr_t)s;
    fuse_reply_open(req, fi);
}

static void i2c_release(fuse_req_t req, struct fuse_file_info *fi) {
    free((void *)(uintptr_t)fi->fh);
    fuse_reply_err(req, 0);
}

static void i2c_read(fuse_req_t req, size_t size, off_t off, struct fuse_file_info *fi) {
    (void)off;
    i2c_session_t *s = (i2c_session_t *)(uintptr_t)fi->fh;
    if (!s->addr_set) {
        fuse_reply_err(req, EINVAL);
        return;
    }
    if (size == 0 || size > EVV_I2C_RDWR_MESSAGE_BYTES_MAX) {
        fuse_reply_err(req, size == 0 ? EOPNOTSUPP : EINVAL);
        return;
    }
    uint8_t *buf = malloc(size);
    if (!buf) {
        fuse_reply_err(req, ENOMEM);
        return;
    }
    vbus_i2c_msg_t msg = { .is_read = true, .write_data = NULL, .len = size };
    int rc = vbus_i2c_transfer(&g_bus, (uint8_t)s->slave_addr, &msg, 1, buf, size, g_timeout_ms);
    if (rc != 0) {
        fuse_reply_err(req, -rc);
    } else {
        fuse_reply_buf(req, (const char *)buf, size);
    }
    free(buf);
}

static void i2c_write(fuse_req_t req, const char *buf, size_t size, off_t off, struct fuse_file_info *fi) {
    (void)off;
    i2c_session_t *s = (i2c_session_t *)(uintptr_t)fi->fh;
    if (!s->addr_set) {
        fuse_reply_err(req, EINVAL);
        return;
    }
    if (size == 0 || size > EVV_I2C_RDWR_MESSAGE_BYTES_MAX) {
        fuse_reply_err(req, size == 0 ? EOPNOTSUPP : EINVAL);
        return;
    }
    vbus_i2c_msg_t msg = { .is_read = false, .write_data = (const uint8_t *)buf, .len = size };
    int rc = vbus_i2c_transfer(&g_bus, (uint8_t)s->slave_addr, &msg, 1, NULL, 0, g_timeout_ms);
    if (rc != 0) {
        fuse_reply_err(req, -rc);
    } else {
        fuse_reply_write(req, size);
    }
}

static void handle_i2c_rdwr(fuse_req_t req,
                            struct fuse_file_info *fi,
                            void *arg,
                            const void *in_buf,
                            size_t in_bufsz,
                            size_t out_bufsz) {
    if (in_bufsz < sizeof(struct i2c_rdwr_ioctl_data)) {
        struct iovec header_iov = { .iov_base = arg, .iov_len = sizeof(struct i2c_rdwr_ioctl_data) };
        fuse_reply_ioctl_retry(req, &header_iov, 1, NULL, 0);
        return;
    }

    const struct i2c_rdwr_ioctl_data *header = in_buf;
    if (!header->msgs || header->nmsgs == 0 || header->nmsgs > EVV_I2C_RDWR_MSGS_MAX) {
        fuse_reply_err(req, EINVAL);
        return;
    }

    size_t desc_bytes = header->nmsgs * sizeof(struct i2c_msg);
    size_t fixed_in = sizeof(*header) + desc_bytes;
    if (in_bufsz < fixed_in) {
        struct iovec in_iov[2] = {
            { .iov_base = arg, .iov_len = sizeof(*header) },
            { .iov_base = header->msgs, .iov_len = desc_bytes },
        };
        fuse_reply_ioctl_retry(req, in_iov, 2, NULL, 0);
        return;
    }

    const struct i2c_msg *msgs = (const struct i2c_msg *)((const uint8_t *)in_buf + sizeof(*header));
    i2c_rdwr_plan_t plan;
    int plan_err = i2c_rdwr_make_plan(msgs, header->nmsgs, &plan);
    if (plan_err != 0) {
        fuse_reply_err(req, plan_err);
        return;
    }

    if (in_bufsz < plan.input_bytes || out_bufsz < plan.output_bytes) {
        struct iovec in_iov[2 + EVV_I2C_RDWR_MSGS_MAX];
        struct iovec out_iov[EVV_I2C_RDWR_MSGS_MAX];
        size_t ic = 0, oc = 0;
        in_iov[ic++] = (struct iovec){ .iov_base = arg, .iov_len = sizeof(*header) };
        in_iov[ic++] = (struct iovec){ .iov_base = header->msgs, .iov_len = desc_bytes };
        for (uint32_t i = 0; i < header->nmsgs; ++i) {
            if (msgs[i].flags & I2C_M_RD) {
                out_iov[oc++] = (struct iovec){ .iov_base = msgs[i].buf, .iov_len = msgs[i].len };
            } else {
                in_iov[ic++] = (struct iovec){ .iov_base = msgs[i].buf, .iov_len = msgs[i].len };
            }
        }
        fuse_reply_ioctl_retry(req, in_iov, ic, oc ? out_iov : NULL, oc);
        return;
    }

    vbus_i2c_msg_t vmsgs[EVV_I2C_RDWR_MSGS_MAX];
    const uint8_t *wcursor = (const uint8_t *)in_buf + fixed_in;
    for (uint32_t i = 0; i < header->nmsgs; ++i) {
        if (msgs[i].flags & I2C_M_RD) {
            vmsgs[i] = (vbus_i2c_msg_t){ .is_read = true, .write_data = NULL, .len = msgs[i].len };
        } else {
            vmsgs[i] = (vbus_i2c_msg_t){ .is_read = false, .write_data = wcursor, .len = msgs[i].len };
            wcursor += msgs[i].len;
        }
    }

    uint8_t *read_data = plan.output_bytes ? malloc(plan.output_bytes) : NULL;
    if (plan.output_bytes && !read_data) {
        fuse_reply_err(req, ENOMEM);
        return;
    }

    i2c_session_t *s = (i2c_session_t *)(uintptr_t)fi->fh;
    s->slave_addr = plan.address;
    s->addr_set = true;

    int rc = vbus_i2c_transfer(
        &g_bus, (uint8_t)plan.address, vmsgs, header->nmsgs, read_data, plan.output_bytes, g_timeout_ms
    );
    if (rc != 0) {
        fuse_reply_err(req, -rc);
    } else {
        fuse_reply_ioctl(req, (int)header->nmsgs, read_data, plan.output_bytes);
    }
    free(read_data);
}

static void i2c_ioctl(fuse_req_t req, int cmd, void *arg,
                      struct fuse_file_info *fi, unsigned flags,
                      const void *in_buf, size_t in_bufsz, size_t out_bufsz) {
    if (flags & FUSE_IOCTL_COMPAT) {
        fuse_reply_err(req, ENOSYS);
        return;
    }
    i2c_session_t *s = (i2c_session_t *)(uintptr_t)fi->fh;

    switch ((unsigned long)cmd) {
    case I2C_SLAVE:
    case I2C_SLAVE_FORCE:
        if ((uintptr_t)arg > 0x7f) {
            fuse_reply_err(req, EINVAL);
            break;
        }
        s->slave_addr = (uint16_t)(uintptr_t)arg;
        s->addr_set = true;
        fuse_reply_ioctl(req, 0, NULL, 0);
        break;
    case I2C_RDWR:
        handle_i2c_rdwr(req, fi, arg, in_buf, in_bufsz, out_bufsz);
        break;
    case I2C_FUNCS: {
        const unsigned long funcs = I2C_FUNC_I2C;
        if (out_bufsz < sizeof(funcs)) {
            struct iovec out_iov = { .iov_base = arg, .iov_len = sizeof(funcs) };
            fuse_reply_ioctl_retry(req, NULL, 0, &out_iov, 1);
        } else {
            fuse_reply_ioctl(req, 0, &funcs, sizeof(funcs));
        }
        break;
    }
    case I2C_SMBUS:
        fuse_reply_err(req, EOPNOTSUPP);
        break;
    default:
        fuse_reply_err(req, ENOTTY);
        break;
    }
}

static const struct cuse_lowlevel_ops i2c_clops = {
    .open    = i2c_open,
    .release = i2c_release,
    .read    = i2c_read,
    .write   = i2c_write,
    .ioctl   = i2c_ioctl,
};

int main(int argc, char *argv[]) {
    const char *devname = "i2c-1";
    const char *listen = "127.0.0.1:0";
    const char *port_file = NULL;

    char **fuse_argv = malloc((size_t)(argc + 1) * sizeof(char *));
    if (!fuse_argv) return 1;
    int fuse_argc = 0;
    fuse_argv[fuse_argc++] = argv[0];
    for (int i = 1; i < argc; ++i) {
        if (strncmp(argv[i], "--devname=", 10) == 0) {
            devname = argv[i] + 10;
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

    int rc = vbus_i2c_start(&g_bus, host, port, port_file);
    if (rc != 0) {
        fprintf(stderr, "[evv-cuse-i2c] failed to start v1 TCP adapter: %s\n", strerror(-rc));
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
    fprintf(stderr, "[evv-cuse-i2c] /dev/%s -> v1 tcp://%s:%u\n", devname, host, (unsigned)g_bus.bound_port);
    int ret = cuse_lowlevel_main(args.argc, args.argv, &ci, &i2c_clops, NULL);
    vbus_i2c_close(&g_bus);
    free(fuse_argv);
    return ret;
}
