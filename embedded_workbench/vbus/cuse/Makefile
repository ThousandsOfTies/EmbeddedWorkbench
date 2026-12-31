CC      ?= gcc
CFLAGS  ?= -std=c11 -Wall -Wextra -Werror -O2 -D_FILE_OFFSET_BITS=64
FUSE_CFLAGS = -I/usr/include/fuse3
FUSE_LIBS   = -lfuse3 -lpthread
BIN_DIR ?= .

.PHONY: all check clean

all: $(BIN_DIR)/evv-cuse-i2c $(BIN_DIR)/evv-cuse-spi

$(BIN_DIR)/evv-cuse-i2c: cuse_i2c.c vbus_c.c vbus_c.h i2c_rdwr_plan.h
	mkdir -p $(BIN_DIR)
	$(CC) $(CFLAGS) $(FUSE_CFLAGS) -o $@ cuse_i2c.c vbus_c.c $(FUSE_LIBS)

$(BIN_DIR)/evv-cuse-spi: cuse_spi.c vbus_c.c vbus_c.h
	mkdir -p $(BIN_DIR)
	$(CC) $(CFLAGS) $(FUSE_CFLAGS) -o $@ cuse_spi.c vbus_c.c $(FUSE_LIBS)

# Pure protocol unit tests; no CUSE device or root privileges required.
check:
	$(CC) $(CFLAGS) -o /tmp/evv-test-vbus-c test_vbus_c.c vbus_c.c -lpthread
	/tmp/evv-test-vbus-c
	rm -f /tmp/evv-test-vbus-c

clean:
	rm -f $(BIN_DIR)/evv-cuse-i2c $(BIN_DIR)/evv-cuse-spi /tmp/evv-test-vbus-c
