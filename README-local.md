# PrimeShim 工作副本（本地，不入库）

真固件在 PC 上跑起来的地方。900 MB 左右，绝大多数是本地解包的工具链和固件数据，
所以它**不是**仓库的一部分——代码改动已经推到

- `nbprime-team/PrimeShim` 分支 `nbprime/headless-bringup`（模拟器修复 + 这套工具）
- `nbprime-team/nb-code` 分支 `primeshim-bringup`（launcher 与 `EMULATOR=1` 构建）

技术细节见 `PrimeShim/docs/HEAP_LOADED_APPS.md`。

## 目录

| 路径 | 内容 |
| --- | --- |
| `src/` `include/` `Makefile` | PrimeShim 源码，与推上去的分支一致 |
| `build/pc/primeshim.elf` | guest（`qemu-arm` 跑的 ARM ELF） |
| `build/pc/primeshim-sdl` | 宿主窗口（WSLg 下要用 wayland 驱动） |
| `firmware/20250915/armfir.elf` | 从 `PRIME_APP.DAT` 解出的固件 |
| `runtime/prime_data/` | A:–E: 盘；`C/DATA/nbCode.hpappdir` 是装好的 nbCode |
| `tools-local/` | 本地解包的 `arm-linux-gnueabi-gcc`、`qemu-arm`、SDL2 |
| `out/` | 截图 |

## 跑一次

```bash
python3 run_keys.py out/x.png "<键序列>" 36 "22.0,30.0"
```

键序列是 `码@秒` 的列表。启动 nbCode 用的完整序列见 `--help` 里的说明或
`run_keys.py` 顶部注释；要点是 F9(Apps) → F10(Home) → 三次 Esc 清输入与 alpha →
`F7 F7` 归空 → 输入 `STARTAPP("nbCode")` → 两次回车。

## 只看文本的验证

`fbview.py`（颜色直方图 + 亮度图）、`fbband.py`（1:1 字符带）、`fbdiff.py`
（两帧差异）。没有图形界面、或者读不了图的时候，靠它们判断"画出来了没有"和
"按键进去了没有"。

## 重新构建 guest

```bash
T=tools-local
export PATH=$T/root/usr/bin:$PATH
export LD_LIBRARY_PATH=$T/root/usr/lib/x86_64-linux-gnu
make HOST=pc CROSS_COMPILE=arm-linux-gnueabi- \
     QEMU_ARM=$T/root/usr/bin/qemu-arm \
     ARM_SYSROOT=$T/root/usr/arm-linux-gnueabi \
     FIRMWARE=$PWD/firmware/20250915/armfir.elf \
     DATA_DIR=$PWD/runtime/prime_data \
     LDFLAGS="-march=armv5te -no-pie --sysroot=$T/root" \
     build/pc/primeshim.elf
```

窗口版把最后一行的目标换成 `build/pc/primeshim-sdl`，运行时要
`SDL_VIDEODRIVER=wayland SDL_RENDER_DRIVER=software
WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/run/user/1000`（WSL2 上 `DISPLAY=:0`
不可用）。

## nbCode 侧

`nb-code` 的 `EMULATOR=1` 只是放宽 `port/nb_screen.c` 里那条"LCD 必须在 G1 SDRAM"
的硬件断言；结构体布局两边一致，别的都没动。构建：

```bash
make EMULATOR=1 UNIFONT_HEX=/path/to/unifont-17.0.04.hex
```
