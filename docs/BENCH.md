# 性能基线 / 测试覆盖

> 何时看这份：想比较「这次改动让应用变快/变慢了吗」，或者想知道 `nbverify.sh`
> 到底验了什么、没验什么。

## 1. `tools/bench.py` —— 一条命令的加载 / 绘制基线

`bench.py` 用 `nbrun.Run` 启动一个应用（默认 `sanguosha`），等它把
`load_s=` 写进日志，再读 `paint n=20 text=… fill=…` 那几行，打印**一行 JSON**
（同时写 `<out>/bench.json`）。

```bash
cd primeshim
python3 tools/bench.py                       # 默认 sanguosha，--watch 30
python3 tools/bench.py --app sanguosha --out out/bench
python3 tools/bench.py --app sanguosha --key none   # 只看 load_s，不刺激重画
```

数字的来源是应用自己的日志（`<app>.hpappdir/log.txt`）：

| 日志行 | 含义 |
|---|---|
| `heap size=… load_s=<秒>` | 装载 + 首帧，**墙钟**秒（`nb_time_get`，1 s 分辨率） |
| `paint n=20 text=<次> fill=<次>` | 每 20 帧累计的 host 文字 / 填充调用数 |

`bench.py` 只在 `nb_dirty`（invalidate）时才重画的应用上需要「敲门」：sanguosha
加载完停在「请按'确定'开始」的静止画面，所以载入后每轮敲一下 `--key`（默认
`enter`）直到攒够 `--min-blocks` 个 paint 块；`--key none` 就只看加载。

### 当前基线（2026-12-31，本机）

`sanguosha`（默认参数，连跑两次一致）：

```json
{"alive": true, "app": "sanguosha", "boot_s": 12.0, "crash": null,
 "fill_per_frame": 10.0, "fill_total": 200, "load_s": 1, "ok": true,
 "paint_blocks": 1, "paint_frames": 20, "presses": 11,
 "text_per_frame": 14.4, "text_total": 288, "wall_load_s": 0.8}
```

- `boot_s` = 固件启动到 HOME 可用（`nbrun.boot` 实测）
- `wall_load_s` = launch 回到读到 `load_s=` 的等待（含轮询）；应用自己报的
  `load_s` 只有 1 s 分辨率（`nb_time_get` 只到秒），要更细得靠 `wall_load_s`
- `text_per_frame` / `fill_per_frame` = 每帧 host 调用数（`total / 20`）
- `presses` = 载入后为了凑满 20 帧敲了多少次键（同参数下可复现）

> 注意：`nb_millis()` 只在 `nb_delay()` 里走，**不是墙钟**——不能拿它量耗时
> （这也是为什么基线用 `load_s`/`wall_load_s` 和 host 调用数，而不是 ms）。
> 单次 `paint n=20` 的 20 帧跨越状态切换，数值是「这 20 帧的平均」；比较时
> 保持同样的参数（`--watch` / `--key`）才有意义。

## 2. 现有测试实测（2027-01-01）

| 命令 | 结果 |
|---|---|
| `make -C nb-code test-host` | **585 checks, 0 failure(s)** |
| `make -C nb-code test-strings` | ok（用户可见字符串里没有 F1..F6） |
| `make -C toolchain/sdk test` → `./build/host_test` | OK（arena 分配器） |
| `make -C primeshim test` → `build/tests/device-test` | **134 checks, 0 failure(s)**（`tests/device_test.c`：驱动注册表 + open/ioctl/close 分派） |
| `python3 primeshim/tools/bench.py` | 见上，`ok: true` |

> 2026-12-31 时 `make -C primeshim test` 是坏的：Makefile 的 `test:` 目标引用
> `tests/device_test.c`，而那个文件不在仓库里。现在文件补上了（只编
> `src/device.c` + `src/log.c`，不需要交叉工具链，也不进模拟器）。

## 3. `toolchain/tools/nbverify.sh` 的覆盖

`nbverify.sh`（不带 `--quick`）按顺序跑：

**永远跑（`--quick` 也跑）**

1. 模块文件存在性：`nb-freetype`、`nblua`、`nbtcc`、`nbui`、`libmath`、
   `superchinese`、`nbfont` 七个 `.nbl`（只看有没有，不看内容）。
2. 逐目录 `make`：`toolchain/examples/*`（8 个）、
   `nb-package-index/src/libs/*`（3 个：nbfont/nbterm/superchinese）、
   `nb-package-index/src/apps/*`（12 个）、`nb-package-index/experiments/*`（1 个）
   ——共 24 个带 Makefile 的目录（含 `sanguosha` 目录但没有 Makefile，跳过）。
3. 模块头判据：扫 `**/build/**/*.nb[el]` 的 28 字节头（bss_end ≤ 8 MB、
   relocs ≤ 8192、entries ≠ 0）。
4. 不许有 VFP/NEON：`objdump -d` 扫 `**/build/**/*.elf`（放行 unwinder 的
   `__gnu_Unwind_{Save,Restore}_VFP`）。
5. 模块 ABI：`nbabi.py check toolchain/abi` 过 8 个模块
   （nb-freetype、nbui、**nmd**、libmath、nblua、nbtcc、superchinese、nbfont；
   缺一个算失败）。
6. 版本一致性：`nbversion.py --check`。
7. 宿主侧自检（2e，不碰模拟器）：`nb-code` 的 `test-strings` 与 `test-host`
   （585 checks）、`toolchain/sdk` 的 `make test`（`build/host_test`）、
   `primeshim` 的 `make test`（`build/tests/device-test`，134 checks）。

**模拟器段（`--quick` 跳过）**

8. 把 6 组 `.nbl`（nb-freetype、nbui、nmd、nblua、libmath、nbtcc）同步到
   `runtime/prime_data/C/nblibs`。
9. 部署 `nbhello`、`nbstress` 到 `C:\DATA`；`nbrun.py --app nbstress --watch 55`
   只看 verdict 不是 `CRASH`。
10. nbstress 稳定性：`nbstress.hpappdir/log.txt` 的 `RESULT` 要 `pass 30 fail 0`。
11. nmarkdown 引擎：`make -f Makefile.nmd`、`SELFTEST=1 APP=nmdsf` 构建并
    跑 `nbrun.py --app nmdsf --watch 20`，读 `nmdsf.txt` 要 `p ≥ 4 && rc = 0`；
    `leak.txt` 若是 STAGE 构建则要 `fwlive=0 fall=0`。

### 它没覆盖的（缺口）

- **nb-code**：`test-emu`（`tests/test_emu.py` 模拟器 harness）仍没被 nbverify
  调用（`test-host` / `test-strings` 已进 2e）。
- **nb-pkg**：`tests/test_nbpkg.py`、`tests/test_device.py` 没被调用。
- **nb-sanguosha**：不在 nbverify 里（GPL，不在 `nb-package-index`）；也没有自己的
  测试目标，只有 `bench.py` 能跑。
- **nb-lang**（lua/tcc）：只按模块构建/ABI 检查，`prime-tcc/tests` 等不跑。
- 其余应用（cube3d/nbdash/scdemo/…）只 `make`，不冒烟；真机验收清单也还没有。
- **性能基线**：nbverify 没有性能项；`bench.py` 是单独跑的。
- `nb-manager` 的 `check` 目标也不在 nbverify 里。
