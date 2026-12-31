# PrimeShim — HP Prime G1 真固件模拟器（PC 端）

在 x86-64 Linux（或 WSL2）上用 `qemu-arm` 跑 HP Prime G1 的**真实固件**
（`armfir.elf` + `PRIME_OS.ROM`），用来在 PC 上测试**后门应用**——也就是由固件
自己的 shellcode loader 装载的那类映像：nbapp 应用、primeLua、primetcc、DOOM……

它不"模拟 HP Prime 的界面"：真固件就是一个 ARM ELF，`qemu-user` 提供 CPU，
PrimeShim 把固件的 SVC / 外设访问改写到 Linux 侧。

> 能验证什么、不能验证什么，见 [`NOTES-fidelity.md`](NOTES-fidelity.md)。
> 一句话：装载、重定位、跳转、画面可以验；**缓存一致性**（真机跑的是 I-cache）
> 和**输入时序**（`GetEventType/SetEventType` 未实现）不能验。

## 两个前端

| 前端 | 怎么跑 | 用途 |
|---|---|---|
| 窗口（SDL2） | `make run-pc` | 手动按键、看画面 |
| 无头 | `python3 nbrun.py --app nbcode --out out/sweep --watch 10` | 自动化：启动、截图、判定 |

无头还有两个小工具：

```bash
python3 run_keys.py out/x.png "0xB1@8,0x0D@10" 14   # 注入按键/触摸 + 截图
python3 fbview.py out/x.png                        # 一帧的文字描述（色块/字符带）
python3 fbdiff.py a.png b.png                      # 两帧差异
python3 tools/bench.py --app sanguosha            # 加载/绘制性能基线（一行 JSON）
```

`nbrun.py` 会写 `report.json`，verdict 是 `ok` / `NO-LAUNCH` / `DIED` /
`STUCK`——判定来自它自己采的证据（画面有没有变、进程活着没），不是固定 sleep。

## 依赖

- x86-64 Linux 或 WSL2
- `arm-linux-gnueabi-gcc`（交叉编译模拟器本体）
- `qemu-arm`（qemu-user）
- SDL2（`libsdl2-dev`，只有窗口前端需要）
- `python3`、`mtools`（`mcopy`/`mdir`，准备设备盘用）

## 准备（仓库里不带的东西）

`.gitignore` 排掉了 661 MB 的本地依赖、固件和设备盘，要自己放：

1. **固件**（20250915 版，带后门）

   ```bash
   tools/fw_extract.py PRIME_APP.DAT -o firmware/20250915/   # -> armfir.elf
   cp PRIME_OS.ROM firmware/20250915/                        # 同目录
   ```

2. **设备盘**（A: 卷 + `C:\DATA`）

   ```bash
   tools/prepare_runtime.sh PRIME_APP.DAT runtime/prime_data
   ```

   脚本里处理了两个坑（FAT16 的 BPB 三个字段是 0、固件要 `A:\dummy.DAT`），
   细节见脚本头注释。

3. **`tools-local/`**——`qemu-arm` 和 ARM sysroot 的本地解包（`nbrun.py` 用
   `tools-local/root/usr/bin/qemu-arm`、`tools-local/root/usr/lib/x86_64-linux-gnu`）。

## 构建

```bash
make               # HOST=pc（默认）：build/pc/primeshim.elf + build/pc/primeshim-sdl
make HOST=device   # 掌机（drm），需要 third_party/
make check         # 两个 HOST 都编
make test          # 原生小测试（device.c）
```

## 运行

```bash
# 无头（推荐；用 tools-local 里自带的 qemu-arm，什么都不用装）
python3 nbrun.py --app nbcode --out out/sweep --watch 10
python3 nbrun.py --all-deployed --out out/sweep --watch 10

# 窗口（SDL2）。系统里有 qemu-arm + /usr/arm-linux-gnueabi 时：
make run-pc

# 没有系统 qemu 的话，用 tools-local 里那套（SDL2 也在里面）：
LD_LIBRARY_PATH=$PWD/tools-local/root/usr/lib/x86_64-linux-gnu \
build/pc/primeshim-sdl \
  tools-local/root/usr/bin/qemu-arm -B 0x100000000 \
  -E LD_LIBRARY_PATH=$PWD/tools-local/root/usr/lib/x86_64-linux-gnu \
  -L $PWD/tools-local/root/usr/arm-linux-gnueabi \
  build/pc/primeshim.elf --firmware firmware/20250915/armfir.elf
```

WSL2 走 WSLg 的 wayland 时：

```bash
SDL_VIDEODRIVER=wayland SDL_RENDER_DRIVER=software \
WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/run/user/1000 make run-pc
```

## 后门（debug 设备）

固件把调试接口暴露成一个叫 `debug` 的文件，三条命令：读内存 / 写内存 / 调函数
（`0` / `1` / `2`，见 `src/platform/debug_device.c`）。**所有 loader 都用它**：
primeLua 的 launcher、primetcc、nbapp 的 `main.py`——把映像写进固件堆，然后跳进去。

要让"堆里的代码"跑起来，模拟器做了四件事（细节见
[`docs/HEAP_LOADED_APPS.md`](docs/HEAP_LOADED_APPS.md)）：

1. 堆页 `mprotect` 成可执行（`make_heap_page_executable`）；
2. SVC 跳板就近分配（`trampoline_near`，±30 MB 内，`PRIMESHIM_TRACE_HEAP=1` 可看绑定）；
3. CP15 缓存指令（`mcr/mrc p15`）在 qemu-user 下跳过（没有协处理器）；
4. 交出去的 `FILE*` 全部记账、校验（防 glibc `invalid stdio handle` 直接 abort）。

## 目录

```
src/            模拟器本体（device/filesystem/keyboard/timer/runtime_patcher…）
src/platform/   debug_device（后门）、rom_stub、unimplemented、lcd_*
src/host/       sdl_host.c（窗口前端）
include/        头文件
tools/          fw_extract.py、prepare_runtime.sh、generate_shim.py、interruptmap.txt…
tools/bench.py  加载/绘制性能基线（读应用的 load_s 与 paint n=20，打印一行 JSON）
nbrun.py        无头驱动（启动→按键→截图→判定，写 report.json）
run_keys.py     单次注入按键/触摸并截图
fbview/fbdiff/fbband.py   帧的文字描述 / 差异 / 字符带
NOTES-fidelity.md         能力边界（必读）
docs/                     细节文档
tests/          宿主侧自检（device_test.c：驱动注册表与 open/ioctl/close 分派；`make test`）
```

## 已知坑

- `A:\dummy.DAT` 必须在（`prepare_runtime.sh` 会放），否则固件起来是空壳（没字、没提示）。
- 模拟器里的**按键行为不可信**：`GetEventType`/`SetEventType` 没实现，事件路径是桩。
- 缓存不模拟：`qemu-user` 不管 I-cache/D-cache，而"写代码再执行"恰恰依赖它——
  真机上的缓存一致性只能真机验。
- `armfir.elf` 之外的 ROM 半区（约 5 MB）缺失，按地址调用的固件函数只能打桩。
