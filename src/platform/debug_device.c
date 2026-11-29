/* debug_device.c -- the firmware's "debug" device, which every loader in this
 * ecosystem uses and PrimeShim did not have.
 *
 * THE PROTOCOL is a stream of little-endian 12-byte packets written to a file
 * called "debug"; the answer comes back in the FIRST WORD OF THE CALLER'S
 * BUFFER, which is why `call()` in every launcher does
 *
 *     self.f.write(buf)
 *     return struct.unpack_from("<I", buf, 0)[0]     # buf, not a read()
 *
 * Three operations:
 *
 *     0  addr               read_mem:  the following read(n) returns n bytes
 *     1  addr   value       write_mem: 4 bytes, in place
 *     2  fn     argc  args  call:      run guest code, result in args[0] slot
 *
 * WHY IT MATTERS: without it a launcher's `call()` returns the opcode (2) and
 * every subsequent write goes to address 2 -- which corrupts the shim's own
 * heap and reports as "malloc(): invalid size".  That is exactly how the first
 * attempt at the shared runtime died, and it would have looked like a bug in
 * the runtime.
 */
#include <stdint.h>
#include <string.h>
#include <errno.h>
#include <limits.h>
#include <stdio.h>

#include "log.h"
#include "debug_device.h"

/* a value no real FILE* can be: it is odd, and glibc never hands one out */
#define PS_DEBUG_STREAM ((FILE *)(uintptr_t)0xD3B06ull)

static uint32_t g_pending_addr;      /* read_mem target       */
static uint32_t g_pending_size;      /* bytes still to serve  */
static uint32_t g_last_result;       /* result of the last op */
static uint32_t g_ops;               /* counters, for logs    */

FILE *ps_debug_open(void) {
    g_pending_addr = 0;
    g_pending_size = 0;
    g_last_result = 0;
    return PS_DEBUG_STREAM;
}

int ps_debug_is(FILE *stream) { return stream == PS_DEBUG_STREAM; }

/* Execute guest code.  Same address space, so this is a plain indirect call --
 * and the fault handler is what makes the heap page executable the first time
 * an image is entered. */
static uint32_t guest_call(uint32_t fn, uint32_t argc, const uint32_t *args) {
    uint32_t (*f)(uint32_t, uint32_t, uint32_t, uint32_t);
    uint32_t a0 = argc > 0 ? args[0] : 0;
    uint32_t a1 = argc > 1 ? args[1] : 0;
    uint32_t a2 = argc > 2 ? args[2] : 0;
    uint32_t a3 = argc > 3 ? args[3] : 0;

    if (!fn) return 0;
    f = (uint32_t (*)(uint32_t, uint32_t, uint32_t, uint32_t))(uintptr_t)fn;
    return f(a0, a1, a2, a3);
}

/* `buffer` is the CALLER'S buffer, so writing the answer into it is the whole
 * point -- it is what the firmware driver does. */
size_t ps_debug_write(void *buffer, size_t bytes) {
    uint32_t *p = (uint32_t *)buffer;
    uint32_t op, a, b;

    if (bytes < 12) {
        PS_LOG_WARN("debug", "short packet: %zu bytes", bytes);
        return bytes;
    }
    op = p[0];
    a = p[1];
    b = p[2];
    ++g_ops;
    if (op != 1) PS_LOG_INFO("debug", "op=%u a=0x%08x b=%u", op, a, b);

    switch (op) {
    case 0:                                  /* read_mem: prepare a window */
        g_pending_addr = a;
        g_pending_size = 0;
        g_last_result = a;
        break;
    case 1:                                  /* write_mem: 4 bytes */
        if (a && (a & 3u) == 0) {
            *(volatile uint32_t *)(uintptr_t)a = b;
            g_last_result = b;
        } else {
            PS_LOG_WARN("debug", "write_mem to unaligned or null 0x%08x", a);
            g_last_result = 0;
        }
        break;
    case 2: {                                /* call */
        if (g_ops <= 8)
            fprintf(stderr, "DBG call#%u fn=0x%08x argc=%u a0=0x%08x a1=0x%08x bytes=%zu "
                    "raw=%08x %08x %08x %08x %08x\n", g_ops, a, b, p[3], p[4], bytes,
                    p[0], p[1], p[2], p[3], p[4]);
        uint32_t argc = b > 4u ? 4u : b;
        g_last_result = guest_call(a, argc, &p[3]);
        p[0] = g_last_result;                /* the answer lands in the caller's
                                              * own buffer, like the firmware */
        break;
    }
    default:
        PS_LOG_WARN("debug", "unknown debug op %u", op);
        g_last_result = 0;
        break;
    }
    return bytes;
}

size_t ps_debug_read(void *buffer, size_t bytes) {
    if (!buffer || bytes == 0) return 0;
    memcpy(buffer, (const void *)(uintptr_t)g_pending_addr, bytes);
    g_pending_addr += bytes;
    return bytes;
}

int ps_debug_close(void) {
    g_pending_addr = 0;
    g_pending_size = 0;
    return 0;
}

uint32_t ps_debug_ops(void) { return g_ops; }
