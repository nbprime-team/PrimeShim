#ifndef PRIMESHIM_DEBUG_DEVICE_H
#define PRIMESHIM_DEBUG_DEVICE_H
#include <stdio.h>
#include <stddef.h>
#include <stdint.h>
FILE *ps_debug_open(void);
int   ps_debug_is(FILE *stream);
size_t ps_debug_write(void *buffer, size_t bytes);
size_t ps_debug_read(void *buffer, size_t bytes);
int   ps_debug_close(void);
uint32_t ps_debug_ops(void);
#endif
