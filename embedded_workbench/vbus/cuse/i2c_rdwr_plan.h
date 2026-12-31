#ifndef EVV_VBUS_I2C_RDWR_PLAN_H
#define EVV_VBUS_I2C_RDWR_PLAN_H

#include <errno.h>
#include <linux/i2c.h>
#include <linux/i2c-dev.h>
#include <stddef.h>
#include <stdint.h>

/* Match the limits of Linux i2c-dev and protocol v1. */
#define EVV_I2C_RDWR_MESSAGE_BYTES_MAX 65535U
#define EVV_I2C_RDWR_TOTAL_BYTES_MAX   131072U
#define EVV_I2C_RDWR_MSGS_MAX          42U

typedef struct {
    size_t input_bytes;
    size_t output_bytes;
    size_t input_iov_count;
    size_t output_iov_count;
    uint16_t address;
} i2c_rdwr_plan_t;

static inline int i2c_rdwr_make_plan(const struct i2c_msg *msgs,
                                     uint32_t nmsgs,
                                     i2c_rdwr_plan_t *plan) {
    if (!msgs || !plan || nmsgs == 0 || nmsgs > EVV_I2C_RDWR_MSGS_MAX || nmsgs > I2C_RDWR_IOCTL_MAX_MSGS) {
        return EINVAL;
    }

    plan->input_bytes = sizeof(struct i2c_rdwr_ioctl_data)
                      + nmsgs * sizeof(struct i2c_msg);
    plan->output_bytes = 0;
    plan->input_iov_count = 2;
    plan->output_iov_count = 0;
    plan->address = msgs[0].addr;

    size_t total_write = 0;
    for (uint32_t i = 0; i < nmsgs; ++i) {
        const struct i2c_msg *msg = &msgs[i];

        if (msg->addr > 0x7f) {
            return EINVAL;
        }
        /* Protocol v1 scopes each transaction to a single 7-bit address. */
        if (msg->addr != plan->address) {
            return EOPNOTSUPP;
        }
        if (msg->flags & ~I2C_M_RD) {
            return EOPNOTSUPP;
        }
        /* Zero-length probes are outside protocol v1 scope. */
        if (msg->len == 0) {
            return EOPNOTSUPP;
        }
        _Static_assert(sizeof(((struct i2c_msg *)0)->len) == sizeof(uint16_t) &&
                           EVV_I2C_RDWR_MESSAGE_BYTES_MAX == UINT16_MAX,
                       "i2c_msg.len upper bound must match EVV_I2C_RDWR_MESSAGE_BYTES_MAX");
        if (!msg->buf) {
            return EFAULT;
        }

        if (msg->flags & I2C_M_RD) {
            plan->output_bytes += msg->len;
            if (plan->output_bytes > EVV_I2C_RDWR_TOTAL_BYTES_MAX) {
                return EINVAL;
            }
            ++plan->output_iov_count;
        } else {
            total_write += msg->len;
            if (total_write > EVV_I2C_RDWR_TOTAL_BYTES_MAX) {
                return EINVAL;
            }
            plan->input_bytes += msg->len;
            ++plan->input_iov_count;
        }
    }

    return 0;
}

#endif
