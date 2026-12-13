/* rom_stub.c -- stand-ins for the OS ROM half of the firmware.
 *
 * The firmware is two halves: the application image we load at 0x30600000, and
 * the OS ROM below it at 0x30000000.  Programs that need the ROM half reach
 * those functions by absolute address -- PrimeONS does, and so does our loader
 * when it flushes the caches after writing an image.
 *
 * Without this page an emulated run dies on the first such read (SIGSEGV at
 * 0x3007e824), so a program that works on hardware looked broken here.  The
 * three functions we provide are the CP15 cache operations, which qemu-user does
 * not model anyway: their correct emulation is "do nothing, return".
 *
 * The byte patterns matter: callers verify them before calling (PrimeONS raises
 * M1_ROM_API_MISMATCH, our loader skips the flush).  So we write the real
 * instruction sequences, not a bare "bx lr":
 *
 *   clean_line    mcr p15,0,r0,c7,c10,1 ; bx lr
 *   drain         mov r0,#0 ; mcr p15,0,r0,c7,c10,4 ; bx lr
 *   invalidate_i  mov r0,#0 ; mcr p15,0,r0,c7,c5,0  ; bx lr
 */
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

#include "log.h"
#include "rom_stub.h"

#define ROM_BASE   0x30000000u
#define ROM_WINDOW 0x00100000u          /* the OS ROM is exactly 1 MB        */

#define OFF_CLEAN_LINE   0x0007E824u
#define OFF_DRAIN        0x0007E854u
#define OFF_INVALIDATE_I 0x0007E7E4u

static void put(uint8_t *rom, uint32_t off, const uint32_t *words, int n)
{
    memcpy(rom + off, words, (size_t)n * 4u);
}

/* Load the real OS ROM image if we can find it.
 *
 * Corrections to an earlier assumption of mine: the firmware package is
 * PRIME_APP.DAT (the application image at 0x30600000) plus PRIME_OS.ROM, which
 * is a 1 MB image mapped at 0x30000000 with file offset == address.  There is
 * no further "missing half" -- 0x30100000..0x305fffff simply has nothing in it.
 * So the ROM half can be emulated with real code instead of stubs, which is
 * what programs that call it by absolute address (PrimeONS, and our loader's
 * cache flush) actually need.
 */
static int load_real_rom(const char *path, void *dst)
{
    FILE *f;
    size_t n;

    if (!path || !*path) return 0;
    f = fopen(path, "rb");
    if (!f) return 0;
    n = fread(dst, 1, ROM_WINDOW, f);
    fclose(f);
    if (n < 0x80000) {
        PS_LOG_WARN("rom", "%s is only %zu bytes; ignoring", path, n);
        return 0;
    }
    PS_LOG_INFO("rom", "OS ROM image loaded from %s (%zu bytes)", path, n);
    return 1;
}

int ps_rom_stub_install(const char *rom_path)
{
    const uint32_t clean[]      = {0xEE070F3Au, 0xE12FFF1Eu};              /* mcr; bx lr */
    const uint32_t drain[]      = {0xE3A00000u, 0xEE070F9Au, 0xE12FFF1Eu}; /* mov;mcr;bx */
    const uint32_t invalidate[] = {0xE3A00000u, 0xEE070F15u, 0xE12FFF1Eu};
    void *m;

    m = mmap((void *)(uintptr_t)ROM_BASE, ROM_WINDOW,
             PROT_READ | PROT_WRITE | PROT_EXEC,
             MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    if (m == MAP_FAILED) {
        if (errno == EEXIST) {
            PS_LOG_INFO("rom", "OS ROM window already mapped, left alone");
            return 1;
        }
        PS_LOG_WARN("rom", "cannot map the OS ROM window: %s", strerror(errno));
        return 0;
    }
    if ((uintptr_t)m != ROM_BASE) {
        PS_LOG_WARN("rom", "OS ROM window landed at %p, expected 0x%08x",
                    m, ROM_BASE);
        munmap(m, ROM_WINDOW);
        return 0;
    }

    if (load_real_rom(rom_path, m)) {
        /* sanity: the cache API we call must be where the image says it is */
        if (((const uint32_t *)m)[OFF_CLEAN_LINE / 4] != clean[0])
            PS_LOG_WARN("rom", "clean_line does not look like code; "
                        "cache flush will be skipped by the loader");
        return 1;
    }

    put(m, OFF_CLEAN_LINE, clean, 2);
    put(m, OFF_DRAIN, drain, 3);
    put(m, OFF_INVALIDATE_I, invalidate, 3);

    PS_LOG_INFO("rom", "OS ROM window at 0x%08x: cache API stubbed (%u KB)",
                ROM_BASE, (unsigned)(ROM_WINDOW / 1024));
    PS_LOG_INFO("rom", "set PRIMESHIM_OS_ROM=<path to PRIME_OS.ROM> to load the real one");
    return 1;
}
