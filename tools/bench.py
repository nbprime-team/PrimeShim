#!/usr/bin/env python3
"""bench -- 一条命令拿到一个应用的「加载耗时 + 每帧 host 调用数」基线。

数字全部来自应用自己写进 `<app>.hpappdir/log.txt` 的日志：

    heap size=... used=... peak=... load_s=<秒>          # 装载 + 首帧，墙钟秒
    paint n=20 text=<次> fill=<次>                       # 每 20 帧累计的 host 调用数

所以这里只做三件事：用 nbrun 启动应用、等它把 `load_s=` 写出来、再把
`paint n=20` 那几行加总。最后打印**一行 JSON**（键固定、可直接 diff / 存档），
并写一份到 `<out>/bench.json`。

sanguosha 加载完停在「请按'确定'开始」的静止画面，不按键就不重画（g_dirty
只在 invalidate 时置位），所以载入后会敲几下沉 `--key`（默认 enter）直到攒够
`--min-blocks` 个 paint 块；`--key none` 则只看加载、不刺激重画。

用法：

    python3 tools/bench.py                                # 默认 sanguosha
    python3 tools/bench.py --app sanguosha --watch 30
    python3 tools/bench.py --app sanguosha --key none     # 只看 load_s

若模拟器数据目录里没有 `<app>.hpappdir`，打印提示并以 3 退出（跳过，不是失败）。

字段：
    load_s            应用 log 里的 load_s（墙钟秒，1 s 分辨率）
    wall_load_s       从 launch 返回到读到 load_s 的实际等待秒数（含轮询误差）
    paint_blocks      log 里 paint n=20 的块数（块数 × 20 = 观察到的帧数）
    paint_frames      这些块累计的帧数
    text_total        这 N 帧的 host 文字调用总数；fill_total 同理
    text_per_frame    每帧 host 文字调用数（text_total / paint_frames）
    fill_per_frame    每帧 host 填充调用数
    boot_s            固件启动到 HOME 可用的秒数（nbrun.boot 的实测）
    presses           载入后为了触发重画敲了多少次键
    ok                拿到了 load_s 且至少有一个 paint 块
"""

import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PRIMESHIM = os.path.dirname(HERE)          # primeshim/
sys.path.insert(0, PRIMESHIM)
import nbrun  # noqa: E402

LOAD_RE = re.compile(r'load_s=(\d+)')
PAINT_RE = re.compile(r'paint n=(\d+) text=(\d+) fill=(\d+)')


def app_log(app):
    return os.path.join(nbrun.DATA, 'C', 'DATA', app + '.hpappdir', 'log.txt')


def read_text(path):
    try:
        with open(path, 'rb') as f:
            return f.read().decode('utf-8', 'replace')
    except OSError:
        return ''


def parse(log_text):
    """从应用 log 里取出 load_s 与 paint n=20 块，加总成可比较的字段。"""
    m = LOAD_RE.search(log_text)
    blocks = [(int(n), int(t), int(f))
              for n, t, f in PAINT_RE.findall(log_text)]
    frames = sum(n for n, _, _ in blocks)
    text = sum(t for _, t, _ in blocks)
    fill = sum(f for _, _, f in blocks)
    return {
        'load_s': int(m.group(1)) if m else None,
        'paint_blocks': len(blocks),
        'paint_frames': frames,
        'text_total': text,
        'fill_total': fill,
        'text_per_frame': round(text / frames, 2) if frames else None,
        'fill_per_frame': round(fill / frames, 2) if frames else None,
    }


def main(argv):
    ap = argparse.ArgumentParser(description='应用加载/绘制性能基线')
    ap.add_argument('--app', default='sanguosha')
    ap.add_argument('--out', default=os.path.join(PRIMESHIM, 'out', 'bench'))
    ap.add_argument('--watch', type=float, default=30.0,
                    help='载入后最多观察多少秒（攒 paint 块 / 敲键）')
    ap.add_argument('--load-timeout', type=float, default=180.0)
    ap.add_argument('--key', default='enter',
                    help="载入后敲的键名（nbrun.KEYS），'none' 表示不敲")
    ap.add_argument('--min-blocks', type=int, default=1,
                    help='攒够这么多 paint n=20 块就停（默认 1）')
    args = ap.parse_args(argv)

    appdir = os.path.join(nbrun.DATA, 'C', 'DATA', args.app + '.hpappdir')
    if not os.path.isdir(appdir):
        print('bench: skip %s —— 模拟器数据目录里没有 %s'
              % (args.app, appdir), file=sys.stderr)
        return 3

    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    log_path = app_log(args.app)
    try:                                     # 上一次运行的日志会留着 load_s=，
        os.remove(log_path)                  # 不删就会立刻读到旧值
    except OSError:
        pass

    rec = {'app': args.app, 'presses': 0}
    run = nbrun.Run(out, 'bench-' + args.app)
    try:
        if not run.boot():
            rec['ok'] = False
            rec['error'] = 'boot timeout'
        elif not nbrun.launch(run, args.app):
            rec['ok'] = False
            rec['error'] = 'could not reach HOME'
        else:
            rec['boot_s'] = getattr(run, 'boot_seconds', None)
            t0 = time.time()
            while time.time() - t0 < args.load_timeout:
                if LOAD_RE.search(read_text(log_path)):
                    break
                if not run.alive():
                    break
                time.sleep(0.2)
            rec['wall_load_s'] = round(time.time() - t0, 2)

            t1 = time.time()
            while time.time() - t1 < args.watch:
                if not run.alive():
                    break
                if len(PAINT_RE.findall(read_text(log_path))) >= args.min_blocks:
                    break
                if args.key != 'none':
                    run.key(args.key)
                    rec['presses'] += 1
                else:
                    time.sleep(0.5)
            rec['alive'] = run.alive()
            rec['crash'] = run.crashed()
            time.sleep(0.3)                  # 最后一次 log_flush
            rec.update(parse(read_text(log_path)))
            rec['ok'] = bool(rec.get('load_s') is not None and
                             rec.get('paint_blocks'))
    finally:
        run.stop()

    line = json.dumps(rec, ensure_ascii=False, sort_keys=True)
    with open(os.path.join(out, 'bench.json'), 'w', encoding='utf-8') as f:
        f.write(line + '\n')
    print(line)
    return 0 if rec.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
