#!/usr/bin/env python3
"""nbrun -- drive the firmware in PrimeShim and judge the result.

One run is: boot, do something, watch, decide.  The decision is made from
evidence the run itself collects, never from a fixed sleep:

    frames    a PNG + raw dump at any moment, plus the SHA of the frame
    idle      "the screen stopped changing" -- the only reliable readiness
              signal the firmware offers, because it has no console
    crash     the guest died (signal) or reported one
    hang      the process is alive but nothing changed for N seconds

Keys are named, not numbered: `key("home")`, and `type("STARTAPP(...)")`
drives the alpha state machine itself, so a mixed-case argument does not
depend on the caller remembering that Home starts uppercase and that F7
cycles empty -> once -> lock.

    nbrun.py --app hello                      # launch, watch, judge
    nbrun.py --script sweep.json --out out/    # many apps, one report
"""

import hashlib
import json
import os
import re
import select
import struct
import subprocess
import sys
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, 'tools-local')
ELF = os.path.join(HERE, 'build/pc/primeshim.elf')
FIRMWARE = os.path.join(HERE, 'firmware/20250915/armfir.elf')
DATA = os.path.join(HERE, 'runtime/prime_data')
W, H, PIX = 320, 240, 4
KEY_GAP = float(os.environ.get('NBRUN_KEY_GAP', '0.26'))
SIZE = W * H * PIX

# ---- key names -----------------------------------------------------------
KEYS = {
    'esc': 0x01, 'left': 0x02, 'up': 0x03, 'right': 0x04, 'down': 0x05,
    'backspace': 0x0C, 'enter': 0x0D, 'space': 0x20,
    'on': 0x83, 'shift': 0x8B, 'alpha': 0xB6,
    'apps': 0xB1, 'home': 0xE047, 'help': 0x95,
    'f1': 0x91, 'f2': 0xB2, 'f3': 0xB3, 'f4': 0xB4, 'f5': 0xB5, 'f6': 0x93,
    '0': 0x30, '1': 0x59, '2': 0x5A, '3': 0x33, '4': 0x55, '5': 0x56,
    '6': 0x57, '7': 0x51, '8': 0x52, '9': 0x53,
    'plus': 0xB9, 'minus': 0xB7, 'times': 0x58, 'div': 0x54,
    'dot': 0xB8, 'comma': 0x4F, 'paren': 0x4E, 'quote': 0x30,
}
# the alpha layer of the keys a device path or an identifier needs
DIGIT = {chr(0x30 + i): 0x30 + i for i in range(10)}

ALPHA = {c: k for c, k in zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ',
                              (0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47,
                               0x48, 0x49, 0x4A, 0x4B, 0x4C, 0x4D, 0x4E,
                               0x4F, 0x50, 0x51, 0x52, 0x53, 0x54, 0x55,
                               0x56, 0x57, 0x58, 0x59, 0x5A))}


class Run:
    def __init__(self, out_dir, tag, log_lines=None):
        self.tag = tag
        self.out = out_dir
        os.makedirs(out_dir, exist_ok=True)
        self.log_path = os.path.join(out_dir, '%s.log' % tag)
        self.frames = 0
        self.events = []
        self.notes = []
        os.makedirs(DATA, exist_ok=True)
        self.fb = os.memfd_create('fb', 0)
        os.ftruncate(self.fb, SIZE)
        self.rd, self.wr = os.pipe()
        env = dict(os.environ)
        env['PRIMESHIM_FRAMEBUFFER_FD'] = str(self.fb)
        env['PRIMESHIM_INPUT_FD'] = str(self.rd)
        env['LD_LIBRARY_PATH'] = TOOLS + '/root/usr/lib/x86_64-linux-gnu'
        # the guest's own printf lands in the firmware's filesystem; echoing it
        # into the shim log is the only way a host-side script can read it
        env['PRIMESHIM_ECHO_GUEST_LOG'] = '1'
        env['PRIMESHIM_LOG_LEVEL'] = log_lines or 'info'
        self.log = open(self.log_path, 'wb')
        self.proc = subprocess.Popen(
            [TOOLS + '/root/usr/bin/qemu-arm', '-B', '0x100000000',
             '-L', TOOLS + '/root/usr/arm-linux-gnueabi',
             ELF, '--firmware', FIRMWARE],
            env=env, pass_fds=(self.fb, self.rd, self.wr),
            cwd=HERE, stdout=self.log, stderr=subprocess.STDOUT)
        self.t0 = time.time()

    # -- raw input ---------------------------------------------------------
    def _send(self, kind, a=0, b=0, c=0):
        try:
            os.write(self.wr, struct.pack('<Iiii', kind, a, b, c))
        except OSError:
            pass

    def key(self, name, hold=0.08):
        code = KEYS[name] if isinstance(name, str) else int(name)
        self._send(1, code, 1, 0)
        time.sleep(hold)
        self._send(1, code, 0, 0)
        self.events.append({'t': round(time.time() - self.t0, 3), 'key': name})
        time.sleep(KEY_GAP)

    def chord(self, *names, hold=0.10):
        codes = [KEYS[n] if isinstance(n, str) else int(n) for n in names]
        for c in codes:
            self._send(1, c, 1, 0)
        time.sleep(hold)
        for c in reversed(codes):
            self._send(1, c, 0, 0)
        self.events.append({'t': round(time.time() - self.t0, 3),
                            'chord': list(names)})
        time.sleep(KEY_GAP)

    def type(self, text):
        """Type `text` into a HOME entry line, case included.

        One character at a time, and each alpha character pays its own F7:
        Home starts uppercase, F7 goes empty -> once-upper, and Shift flips
        that single step to lowercase.  A one-shot is consumed by the key, so
        the state is back to empty afterwards and every character starts from
        the same known place.  Slower than locking the case, and it removes the
        whole class of bug where a wrong lock produces "NBcODE" -- which the
        firmware resolves to nothing and answers with 0.
        """
        for ch in text:
            if 'A' <= ch <= 'Z':
                self.key('alpha'); self.key_resume(ALPHA[ch])
            elif 'a' <= ch <= 'z':
                self.key('alpha'); self.key('shift')
                self.key_resume(ALPHA[ch.upper()])
            elif ch == '(':
                self.key('alpha'); self.key_resume(KEYS['paren'])
            elif ch == '"':
                self.key('alpha'); self.key_resume(KEYS['quote'])
            elif ch.isdigit():
                self.key_resume(ch)
            elif ch == '-':
                self.key_resume('minus')
            elif ch == '.':
                self.key_resume('dot')
            elif ch == ' ':
                self.key_resume('space')
            else:
                raise SystemExit('nbrun: cannot type %r' % ch)

    def reset_alpha(self):
        """Neutral entry line and neutral alpha: Esc twice.

        The first Escape clears the input line, the second clears alpha.  NOT
        three F7s: F7 is a three-state cycle (empty -> single -> lock -> empty),
        so three presses land back in whatever state you were in.  That is the
        trap behind every "NBcODE"-class failure.
        """
        self.key('esc')
        self.key('esc')

    # F7 is a cycle; these are the three states, spelled out so the callers do
    # not have to count presses.
    def alpha_empty(self):
        self.key('alpha')          # lock/unset -> empty (see lock_* to re-enter)

    def lock_upper(self):
        self.key('alpha'); self.key('alpha')        # empty -> single -> lock U

    def lock_lower(self):
        self.key('alpha'); self.key('shift'); self.key('alpha')   # empty -> lock L

    def type_alpha(self, text):
        """Type letters while a case lock is in effect (see lock_upper/lower).

        A capital inside a lowercase run is one Shift, which flips the single
        next keystroke and leaves the lock alone.
        """
        for ch in text:
            if ch.isdigit():
                # digits live on the unshifted layer: leave alpha, press the key
                self.alpha_empty()
                self.key(DIGIT[ch])
                continue
            if not ch.isalpha():
                raise SystemExit('nbrun: %r is not a letter or digit' % ch)
            if ch.isupper():
                self.key_resume(ALPHA[ch])
            else:
                self.key('shift')
                self.key_resume(ALPHA[ch.upper()])

    def type(self, text):
        """Type `text` into a HOME entry line, case included."""
        lower = any(c.islower() for c in text.upper() if c.isalpha()) and \
                any(c.islower() for c in text)
        self.lock_lower() if lower else self.lock_upper()
        for ch in text:
            if ch.isalpha():
                self.type_alpha(ch)
            elif ch.isdigit():
                self.key_resume(ch)
            elif ch == '-':
                self.key_resume('minus')
            elif ch == '.':
                self.key_resume('dot')
            else:
                raise SystemExit('nbrun: cannot type %r' % ch)
        self.alpha_empty()

    def key_resume(self, name, hold=0.06):
        code = KEYS[name] if isinstance(name, str) else int(name)
        self._send(1, code, 1, 0)
        time.sleep(hold)
        self._send(1, code, 0, 0)
        time.sleep(KEY_GAP)

    # -- observation -------------------------------------------------------
    def frame(self):
        d = os.pread(self.fb, SIZE, 0)
        return d

    def hash(self):
        return hashlib.sha256(self.frame()).hexdigest()[:16]

    def png(self, name):
        d = self.frame()
        rows = []
        for y in range(H):
            rgb = bytearray()
            for x in range(W):
                v = d[(y * W + x) * PIX:(y * W + x) * PIX + PIX]
                rgb += bytes((v[2], v[1], v[0]))
            rows.append(b'\x00' + bytes(rgb))

        def chunk(t, body):
            return (struct.pack('>I', len(body)) + t + body +
                    struct.pack('>I', zlib.crc32(t + body) & 0xFFFFFFFF))

        path = os.path.join(self.out, '%s-%s.png' % (self.tag, name))
        with open(path, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n' +
                    chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0)) +
                    chunk(b'IDAT', zlib.compress(b''.join(rows), 6)) +
                    chunk(b'IEND', b''))
        self.frames += 1
        return path

    def alive(self):
        return self.proc.poll() is None

    def crashed(self):
        if not self.alive():
            return 'process exited rc=%s' % self.proc.returncode
        with open(self.log_path, 'rb') as f:
            text = f.read().decode('utf-8', 'replace')
        for pat in ('unhandled SIGSEGV', 'unhandled SIGILL', 'unhandled SIGBUS',
                    'unhandled SIGABRT', 'Fatal error', 'core dumped'):
            if pat in text:
                line = [l for l in text.splitlines() if pat in l][-1]
                return line.strip()[:120]
        return None

    def wait_idle(self, stable=0.6, timeout=25.0, sample=0.15):
        """Wait until the screen stops changing: the firmware's only ready
        signal.  Returns seconds waited, or None on timeout."""
        start = time.time()
        last = self.hash()
        quiet_since = time.time()
        while time.time() - start < timeout:
            time.sleep(sample)
            now = self.hash()
            if now != last:
                last = now
                quiet_since = time.time()
            elif time.time() - quiet_since >= stable:
                return round(time.time() - start, 2)
        self.notes.append('wait_idle timed out after %.1fs' % timeout)
        return None

    def wait_change(self, timeout=12.0, sample=0.12):
        base = self.hash()
        start = time.time()
        while time.time() - start < timeout:
            time.sleep(sample)
            if self.hash() != base:
                return round(time.time() - start, 2)
        return None

    def log_text(self):
        with open(self.log_path, 'rb') as f:
            return f.read().decode('utf-8', 'replace')

    def guest_lines(self):
        return [l.split('] ', 2)[-1] for l in self.log_text().splitlines()
                if 'guestlog' in l]

    def stop(self):
        try:
            self.proc.terminate()
            time.sleep(0.3)
            self.proc.kill()
        except Exception:
            pass
        self.log.close()
        for fd in (self.fb, self.rd, self.wr):
            try:
                os.close(fd)
            except OSError:
                pass

    # -- convenience -------------------------------------------------------
    # -- what is on the screen --------------------------------------------
    def pixel(self, x, y):
        d = os.pread(self.fb, 4, (y * W + x) * PIX)
        return (d[2], d[1], d[0])

    def has_titlebar(self):
        """The firmware draws a blue band across the top of every screen it owns
        (an app that took the LCD over usually does not): the cheapest "the UI
        is up" test there is.

        Sampled at y=2, above the title text -- the text is white and centred,
        so a sample line through it reports "no bar" on a perfectly good
        screen, which is exactly the kind of false negative that makes a boot
        wait time out.  Two of three samples is enough.
        """
        blue = 0
        for x in (40, 160, 280):
            r, g, b = self.pixel(x, 2)
            if b > 120 and b > r + 40 and b > g + 20:
                blue += 1
        return blue >= 2

    def ink_ratio(self, step=4):
        """Fraction of pixels that differ from white.  HOME is mostly blank;
        the application library is a wall of icons, so the two are easy to
        tell apart without reading any text."""
        d = self.frame()
        ink = 0
        total = 0
        for y in range(0, H, step):
            row = y * W * PIX
            for x in range(0, W, step):
                i = row + x * PIX
                if d[i + 2] < 200 or d[i + 1] < 200 or d[i] < 200:
                    ink += 1
                total += 1
        return ink / float(total)

    def boot(self, timeout=90.0, minimum=12.0, settle=2.5):
        """Wait for the firmware to be really, finally up.

        Two traps here, both of which cost a run:
          * the screen has quiet phases during boot, so "it stopped changing"
            is true at 1 s and the keys that follow are swallowed;
          * the very early screen already has a title bar, so a title-bar test
            alone passes before the keyboard exists.
        So: a title bar AND a blank-ish screen AND no change for `settle`
        seconds AND at least `minimum` seconds since start.
        """
        start = time.time()
        quiet = 0.0
        last = self.hash()
        while time.time() - start < timeout:
            time.sleep(0.2)
            now = self.hash()
            if now != last:
                last = now
                quiet = 0.0
                continue
            quiet += 0.2
            elapsed = time.time() - start
            if (quiet >= settle and elapsed >= minimum and
                    self.has_titlebar() and self.ink_ratio() < 0.30):
                self.boot_seconds = round(elapsed, 1)
                return True
        self.notes.append('boot timed out')
        return False



def _step(run, key, expect_change=True, tries=3, timeout=3.0):
    """Press a key and insist the screen answered.

    A swallowed key is a wrong-state bug three steps later, so navigation is
    checked instead of assumed.
    """
    for _ in range(tries):
        h = run.hash()
        run.key(key)
        if not expect_change or run.wait_change(timeout=timeout) is not None:
            return True
        if run.hash() != h:
            return True
    return False


def reach_home(run, tries=3):
    """Make sure a HOME entry line is in front of us, and touch nothing else.

    The firmware boots INTO home: its title shows the selected application, so
    the title text alone does not say "home", but a title bar plus a nearly
    blank screen does.  Navigation keys are deliberately NOT pressed -- every
    extra Esc walks into the current application, and Apps/Home leave a
    modifier behind that turns the next typed command into "*"-separated
    nonsense.  Keys are only sent when there is no title bar at all, i.e. the
    guest is inside an application that owns the LCD.
    """
    for _ in range(tries):
        if run.has_titlebar() and run.ink_ratio() < 0.30:
            return True
        run.key('on')
        time.sleep(0.9)
        if run.has_titlebar() and run.ink_ratio() < 0.30:
            return True
        run.key('esc')
        time.sleep(0.9)
    return run.has_titlebar() and run.ink_ratio() < 0.30


def launch(run, app):
    """reach HOME, then STARTAPP(<app>) the way a user would."""
    if not reach_home(run):
        return False
    run.reset_alpha()
    run.lock_upper()
    run.type_alpha('STARTAPP')
    run.alpha_empty()
    # the () key inserts both brackets on its own layer; with alpha held it is
    # the letter N, which is how "STARTAPP" ended up as "STARTAPPN".
    run.key('paren')
    run.key('alpha'); run.key('quote')       # the "" key inserts both quotes
    run.type(app)                            # locks the case it needs itself
    if os.environ.get('NBRUN_TRACE_TYPING'):
        run.png('0-typed')
    run.key('enter')
    time.sleep(0.3)
    run.key('enter')
    return True


def one_app(app, out_dir, watch=6.0):
    """Boot, launch `app`, watch it, try to leave, judge stability."""
    rec = {'app': app}
    run = Run(out_dir, app)
    try:
        if not run.boot():
            rec['boot'] = 'timeout'
            run.png('boot-fail')
            rec['verdict'] = 'FAIL(boot)'
            return rec
        rec['boot'] = 'ok'
        rec['boot_seconds'] = getattr(run, 'boot_seconds', None)
        before = run.hash()
        t_launch = time.time()
        rec['reached_home'] = launch(run, app)
        rec['launch_s'] = round(time.time() - t_launch, 2)
        rec['settle_s'] = run.wait_idle(stable=1.0, timeout=20.0)
        rec['launched'] = run.hash() != before
        rec['ink_after_launch'] = round(run.ink_ratio(), 3)
        run.png('1-launched')
        crash = run.crashed()
        if crash:
            rec['crash_at_launch'] = crash
        hashes = [run.hash()]
        t_end = time.time() + watch
        while time.time() < t_end:
            time.sleep(0.8)
            h = run.hash()
            if h != hashes[-1]:
                hashes.append(h)
            if not run.alive():
                break
        run.png('2-running')
        rec['distinct_frames_running'] = len(hashes)
        rec['alive_after_watch'] = run.alive()
        crash = run.crashed()
        if crash:
            rec['crash_running'] = crash
        steps = []
        for name in ('on', 'esc', 'esc'):
            h = run.hash()
            run.key(name)
            moved = run.wait_change(timeout=4.0) is not None
            steps.append({'key': name, 'moved': moved,
                          'changed': run.hash() != h})
        rec['exit_steps'] = steps
        run.png('3-after-exit')
        run.key('apps')
        rec['responsive_after_exit'] = run.wait_change(timeout=6.0) is not None
        run.png('4-responsive')
        crash = run.crashed()
        if crash:
            rec['crash_after_exit'] = crash
        rec['alive_at_end'] = run.alive()
        rec['guest_tail'] = run.guest_lines()[-4:]
    finally:
        run.stop()
    if any(k in rec for k in ('crash_at_launch', 'crash_running',
                              'crash_after_exit')):
        rec['verdict'] = 'CRASH'
    elif not rec.get('launched'):
        rec['verdict'] = 'NO-LAUNCH'
    elif not rec.get('alive_after_watch'):
        rec['verdict'] = 'DIED(running)'
    elif not rec.get('responsive_after_exit'):
        rec['verdict'] = 'STUCK(after exit)'
    else:
        rec['verdict'] = 'ok'
    return rec


def main(argv):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--app', action='append', default=[])
    ap.add_argument('--all-deployed', action='store_true')
    ap.add_argument('--out', default=os.path.join(HERE, 'out/sweep'))
    ap.add_argument('--watch', type=float, default=6.0)
    args = ap.parse_args(argv)

    apps = list(args.app)
    if args.all_deployed:
        apps = sorted(d[:-9] for d in os.listdir(os.path.join(DATA, 'C/DATA'))
                      if d.endswith('.hpappdir') and not d.startswith('&'))
    if not apps:
        ap.error('give --app NAME or --all-deployed')

    results = []
    os.makedirs(args.out, exist_ok=True)
    for app in apps:
        print('=== %s' % app, flush=True)
        rec = one_app(app, args.out, watch=args.watch)
        results.append(rec)
        print('    %-18s boot=%ss launched=%s frames=%s resp=%s'
              % (rec.get('verdict'), rec.get('boot_seconds'),
                 rec.get('launched'), rec.get('distinct_frames_running'),
                 rec.get('responsive_after_exit')), flush=True)
        with open(os.path.join(args.out, 'report.json'), 'w') as f:
            json.dump(results, f, indent=1, ensure_ascii=False)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
