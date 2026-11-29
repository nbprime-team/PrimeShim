/* unimplemented.c -- make the emulator admit what it cannot model.
 *
 * Every service PrimeShim does not implement used to return 0 and log at DEBUG
 * level -- invisible at the default level.  That is worse than a missing
 * feature: a program asking "which keys are held" gets "none", and a run that
 * cannot possibly match the device looks like a clean pass.
 *
 * DESIGN CONSTRAINT discovered the hard way: these stubs are also called from
 * the firmware's peripheral threads, and the shim's logger is NOT safe there
 * (logging from a worker during boot corrupts the heap: "free(): double free
 * detected in tcache 2").  So this file does three things and nothing else:
 *
 *   - stores the static name of the service in a fixed table (no allocation,
 *     no formatting, no logging);
 *   - reports the whole list ONCE at exit, from the main thread;
 *   - under PRIMESHIM_STRICT=1, stops immediately using write(2) only.
 *
 * The result is honest without making the emulator any more fragile than it
 * already was.
 */
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "log.h"
#include "unimplemented.h"

#define MAX_TRACKED 128

static const char *volatile g_seen[MAX_TRACKED];
static volatile int g_seen_count;
static volatile unsigned long g_calls;
static volatile int g_strict = -1;

void ps_unimplemented(const char *name)
{
    int i, slot;

    ++g_calls;

    for (i = 0; i < g_seen_count; ++i)
        if (g_seen[i] == name)          /* static strings: pointer compare */
            return;

    if (g_strict < 0) {
        const char *env = getenv("PRIMESHIM_STRICT");
        g_strict = (env && (env[0] == '1' || env[0] == 'y' || env[0] == 'Y')) ? 1 : 0;
    }
    if (g_strict) {
        const char *pre = "primeshim: strict: not modelled: ";
        (void)!write(2, pre, strlen(pre));
        (void)!write(2, name, strlen(name));
        (void)!write(2, "\n", 1);
        _exit(2);
    }

    slot = g_seen_count;
    if (slot < MAX_TRACKED) {
        g_seen[slot] = name;
        g_seen_count = slot + 1;
    }

    /* Say it NOW, with write(2) only: no heap, no formatting, no locks.  The
     * exit summary alone is not enough because a test harness usually stops
     * the emulator rather than letting it return from main(). */
    {
        char line[128];
        const char *pre = "primeshim: not modelled: ";
        size_t n = 0, i2;
        for (i2 = 0; pre[i2] && n < sizeof line - 2; ++i2) line[n++] = pre[i2];
        for (i2 = 0; name[i2] && n < sizeof line - 2; ++i2) line[n++] = name[i2];
        line[n++] = '\n';
        (void)!write(2, line, n);
    }
}

int ps_unimplemented_count(void) { return g_seen_count; }

void ps_unimplemented_report(void)
{
    int i;

    if (g_seen_count == 0) {
        PS_LOG_INFO("syscall", "every service this run touched is modelled");
        return;
    }
    PS_LOG_WARN("syscall", "%d service(s) are NOT modelled (%lu call(s)):",
                (int)g_seen_count, g_calls);
    for (i = 0; i < g_seen_count; ++i)
        PS_LOG_WARN("syscall", "  - %s", g_seen[i]);
    PS_LOG_WARN("syscall", "anything that depends on them cannot match hardware");
}
