/* device_test.c -- 宿主侧自检：设备驱动注册表与 open/ioctl/close 分派
 *
 * 跑法：`make test`（只编 src/device.c 与 src/log.c，不需要交叉工具链、
 * 不需要固件，也不进模拟器）。它验的是 device.c 里那些"错了就静默"的
 * 契约：
 *
 *   * 驱动按 guest 路径的最后一段匹配，ASCII 大小写不敏感；
 *   * 重复注册同名驱动被拒（EEXIST），非法驱动被拒（EINVAL）；
 *   * 注册表 32 个、开句柄表 64 个，满了要报 ENOSPC / EMFILE 而不是覆盖；
 *   * ioctl 拿到的 context 必须是 open 时那一个，result 必须写出去；
 *   * 关掉的句柄不能再用（EBADF），空句柄关闭是 no-op。
 */
#include "device.h"
#include "log.h"

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static int checks;
static int failures;

static void check_impl(int ok, const char *expr, int line)
{
    ++checks;
    if (!ok) {
        ++failures;
        printf("FAIL line %d: %s\n", line, expr);
    }
}

#define CHECK(expr) check_impl((expr) ? 1 : 0, #expr, __LINE__)

/* ------------------------------------------------------------------ */
/* 一个假驱动：记录被调用了几次、拿到的 context/请求/输入输出是否对得上 */
/* ------------------------------------------------------------------ */
typedef struct fake_context {
    uint32_t tag;
} fake_context_t;

static fake_context_t fake_contexts[128];
static int fake_open_count;
static int fake_close_count;
static void *fake_last_closed;
static int fake_open_status;          /* <0 表示 open 失败 */
static int32_t fake_ioctl_status;
static uint32_t fake_last_request;
static uint32_t fake_last_input_size;
static uint32_t fake_last_output_size;
static const void *fake_last_input;
static void *fake_last_context;
static uint32_t fake_ioctl_calls;

static int32_t fake_open(void **context)
{
    fake_context_t *ctx;

    ++fake_open_count;
    if (fake_open_status < 0) {
        errno = EACCES;
        return fake_open_status;
    }
    if (fake_open_count >= (int)(sizeof(fake_contexts) / sizeof(fake_contexts[0])))
        return -1;
    ctx = &fake_contexts[fake_open_count];
    ctx->tag = 0xC0DE0000u + (uint32_t)fake_open_count;
    *context = ctx;
    return 0;
}

static void fake_close(void *context)
{
    ++fake_close_count;
    fake_last_closed = context;
}

static int32_t fake_ioctl(void *context, uint32_t request, const void *input,
                          uint32_t input_size, void *output, uint32_t output_size)
{
    ++fake_ioctl_calls;
    fake_last_context = context;
    fake_last_request = request;
    fake_last_input = input;
    fake_last_input_size = input_size;
    fake_last_output_size = output_size;
    if (output && output_size >= sizeof(uint32_t)) {
        uint32_t value = 0x5A5A0000u | (request & 0xFFFFu);
        memcpy(output, &value, sizeof(value));
    }
    return fake_ioctl_status;
}

static const primeshim_device_driver_t fake_driver = {
    "USB", fake_open, fake_close, fake_ioctl
};

static const primeshim_device_driver_t broken_driver = {
    "BROKEN", fake_open, fake_close, fake_ioctl
};

static const primeshim_device_driver_t duplicate_driver = {
    "usb", fake_open, fake_close, fake_ioctl
};

int main(void)
{
    uint32_t handle, handle2;
    uint32_t result = 0xDEADBEEFu;
    uint32_t input = 0x11223344u;
    uint32_t output = 0;
    int fill_count = 0;
    int i;
    uint32_t handles[64];

    primeshim_log_init();
    primeshim_log_set_level(PRIMESHIM_LOG_OFF);

    /* ---- 注册表的拒绝面 ---- */
    errno = 0;
    CHECK(device_driver_register(NULL) == -1);
    CHECK(errno == EINVAL);
    errno = 0;
    {
        primeshim_device_driver_t bad = { NULL, fake_open, fake_close, fake_ioctl };
        CHECK(device_driver_register(&bad) == -1);
        CHECK(errno == EINVAL);
    }
    errno = 0;
    {
        primeshim_device_driver_t bad = { "", fake_open, fake_close, fake_ioctl };
        CHECK(device_driver_register(&bad) == -1);
        CHECK(errno == EINVAL);
    }
    errno = 0;
    {
        /* io_control 是必填的：没有它驱动什么也做不了 */
        primeshim_device_driver_t bad = { "NOVTABLE", fake_open, fake_close, NULL };
        CHECK(device_driver_register(&bad) == -1);
        CHECK(errno == EINVAL);
    }

    CHECK(device_driver_register(&fake_driver) == 0);
    /* 同名（大小写不敏感）再注册一次必须被拒 */
    errno = 0;
    CHECK(device_driver_register(&duplicate_driver) == -1);
    CHECK(errno == EEXIST);
    CHECK(device_driver_register(&broken_driver) == 0);

    /* ---- open 的拒绝面 ---- */
    errno = 0;
    CHECK(device_open(NULL) == 0);
    CHECK(errno == EINVAL);

    errno = 0;
    CHECK(device_open("\\??\\CLOCK") == 0);
    CHECK(errno == ENODEV);

    errno = 0;
    CHECK(device_open("") == 0);
    CHECK(errno == ENODEV);

    /* 路径只看最后一段，且大小写不敏感 */
    CHECK(fake_open_count == 0);
    handle = device_open("\\\\?\\USB");
    CHECK(handle != 0);
    CHECK(fake_open_count == 1);
    handle2 = device_open("/dev/usb");
    CHECK(handle2 != 0);
    CHECK(handle2 != handle);
    CHECK(fake_open_count == 2);
    {
        uint32_t handle3 = device_open("USB");
        CHECK(handle3 != 0);
        CHECK(handle3 != handle && handle3 != handle2);
        CHECK(device_close(handle3) == 1);
    }

    /* ---- ioctl 分派 ---- */
    fake_ioctl_status = 0;
    output = 0;
    result = 0xDEADBEEFu;
    CHECK(device_io_control(handle, 0x1234, &input, sizeof(input), &output,
                            sizeof(output), &result) == 0);
    CHECK(fake_ioctl_calls == 1);
    /* context 必须是 open 时交出去的那一个（改坏了就打到别的设备上） */
    CHECK(fake_last_context == (void *)&fake_contexts[1]);
    CHECK(fake_last_request == 0x1234);
    CHECK(fake_last_input == &input);
    CHECK(fake_last_input_size == sizeof(input));
    CHECK(fake_last_output_size == sizeof(output));
    CHECK(output == (0x5A5A1234u));
    CHECK(result == 0);
    /* 另一个句柄拿到的 context 不一样 */
    CHECK(device_io_control(handle2, 0x2222, NULL, 0, &output, sizeof(output),
                            &result) == 0);
    CHECK(fake_last_context == (void *)&fake_contexts[2]);
    CHECK(result == 0);
    CHECK(device_io_control(handle2, 0x0001, NULL, 0, NULL, 0, NULL) == 0);

    /* handle2 的活干完了：关掉，后面数句柄表时才是干净的一张表 */
    CHECK(device_close(handle2) == 1);

    /* 驱动返回非 0：ioctl 的返回值与 *result 都要原样带出来 */
    fake_ioctl_status = -5;
    result = 0;
    CHECK(device_io_control(handle, 0x3333, NULL, 0, NULL, 0, &result) == -5);
    CHECK(result == (uint32_t)-5);
    fake_ioctl_status = 0;

    /* 无效句柄：返回 0、errno=EBADF，result 被清 0，驱动不被调用 */
    {
        uint32_t calls_before = fake_ioctl_calls;
        result = 0xDEADBEEFu;
        errno = 0;
        CHECK(device_io_control(0xFFFFFFu, 0x4444, NULL, 0, NULL, 0, &result) == 0);
        CHECK(errno == EBADF);
        CHECK(result == 0);
        CHECK(fake_ioctl_calls == calls_before);
    }

    /* 关了就不能再用；关两次第二次是 0（不重复调用驱动） */
    {
        int closes_before = fake_close_count;
        CHECK(device_close(handle) == 1);
        CHECK(fake_close_count == closes_before + 1);
        CHECK(fake_last_closed == (void *)&fake_contexts[1]);
        errno = 0;
        CHECK(device_close(handle) == 0);
        CHECK(errno == EBADF);
        CHECK(fake_close_count == closes_before + 1);
        errno = 0;
        CHECK(device_io_control(handle, 0x5555, NULL, 0, NULL, 0, NULL) == 0);
        CHECK(errno == EBADF);
    }
    /* 空句柄的关闭是 no-op，不算错 */
    CHECK(device_close(0) == 0);

    /* ---- open 失败的驱动：不得留下句柄 ---- */
    fake_open_status = -1;
    errno = 0;
    CHECK(device_open("\\\\?\\BROKEN") == 0);
    CHECK(errno == EACCES);
    /* 失败后仍然可以正常开别的设备（没有把句柄表搞乱） */
    fake_open_status = 0;
    {
        uint32_t recovered = device_open("USB");
        CHECK(recovered != 0);
        CHECK(device_close(recovered) == 1);
    }

    /* ---- 句柄表满（64）：报 EMFILE，不覆盖已有句柄 ---- */
    memset(handles, 0, sizeof(handles));
    for (i = 0; i < 64; ++i) {
        handles[i] = device_open("USB");
        if (!handles[i]) break;
    }
    CHECK(i == 64);
    errno = 0;
    CHECK(device_open("USB") == 0);
    CHECK(errno == EMFILE);
    /* 关一个就又能开一个 */
    CHECK(device_close(handles[0]) == 1);
    {
        uint32_t again = device_open("USB");
        CHECK(again != 0);
        handles[0] = again;
    }
    for (i = 0; i < 64; ++i) CHECK(device_close(handles[i]) == 1);

    /* ---- 驱动表满（32）：报 ENOSPC ---- */
    {
        /* 驱动名与描述符必须活得比注册表久，所以放 static */
        static char texts[64][16];
        static primeshim_device_driver_t drivers[64];
        for (i = 0; i < 64; ++i) {
            snprintf(texts[i], sizeof(texts[i]), "dev%02d", i);
            drivers[i].name = texts[i];
            drivers[i].open = fake_open;
            drivers[i].close = fake_close;
            drivers[i].io_control = fake_ioctl;
            errno = 0;
            if (device_driver_register(&drivers[i]) != 0) {
                CHECK(errno == ENOSPC);
                break;
            }
            ++fill_count;
        }
    }
    /* 一共 2 个（USB/BROKEN）+ fill_count == 32 */
    CHECK(fill_count > 0);
    CHECK(fill_count == 30);
    /* 表是满的：再注册一个还是 ENOSPC */
    {
        static char extra_text[] = "dev-overflow";
        static primeshim_device_driver_t extra;
        extra.name = extra_text;
        extra.open = fake_open;
        extra.close = fake_close;
        extra.io_control = fake_ioctl;
        errno = 0;
        CHECK(device_driver_register(&extra) == -1);
        CHECK(errno == ENOSPC);
    }
    printf("%d checks, %d failure(s)\n", checks, failures);
    return failures ? 1 : 0;
}
