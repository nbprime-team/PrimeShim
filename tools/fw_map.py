#!/usr/bin/env python3
"""fw_map -- produce the firmware service map from the images we have.

Three address levels, all verified against the real files:

  1. SVC stub table, inside the application image (loadable at 0x30600000):
         stub(id) = 0x30600000 + 0x1FBCAC + 12 * (id - 0x10000)
     Native code reaches a service with `svc id`; the firmware lands here.

  2. Handler pointer table, inside the 1 MB OS ROM at 0x30000000:
         handler(id) = 0x3007F45C + 4 * (id - 0x10000)
     This is what code that has no svc (Python via the debug device) calls.

  3. The handler itself: 0x3000xxxx .. 0x300FFFFF.

Output: build/fw/firmware-services.csv (never into a docs directory -- see
the project rule that AI must not write docs).
"""
import struct, sys, os

HERE = os.path.dirname(os.path.abspath(__file__))
SHIM = os.path.dirname(HERE)
ELF = os.path.join(SHIM, 'firmware/20250915/armfir.elf')
ROM = os.path.join(SHIM, 'firmware/20250915/PRIME_OS.ROM')
REG = os.path.join(SHIM, 'build/pc/generated/syscall_registry.inc')

IMAGE_BASE, TABLE_OFF, STRIDE, ID_MIN = 0x30600000, 0x1FBCAC, 12, 0x10000
ROM_BASE, PTR_OFF = 0x30000000, 0x7F45C


def load():
    img = open(ELF, 'rb').read()[0x34:0x34 + 7725196]
    rom = open(ROM, 'rb').read()
    names = {}
    if os.path.exists(REG):
        for line in open(REG):
            m = line.strip()
            if m.startswith('PRIMESHIM_SYSCALL('):
                parts = m[len('PRIMESHIM_SYSCALL('):].rstrip(');').split(',')
                names[int(parts[0].strip().rstrip('uU'), 16)] = parts[1].strip()
    return img, rom, names


def main():
    img, rom, names = load()
    i32 = lambda o: struct.unpack_from('<I', img, o)[0]
    r32 = lambda o: struct.unpack_from('<I', rom, o)[0]

    rows = []
    for ident in range(ID_MIN, ID_MIN + 0x3E3):
        stub = TABLE_OFF + STRIDE * (ident - ID_MIN)
        w0 = i32(stub)
        w1 = i32(stub + 4)
        w2 = i32(stub + 8)
        if w1 != 0xE92D4000 or (w2 & 0x0F000000) != 0x0F000000:
            continue
        form = 'A'
        target = 0
        if (w0 & 0xFF000000) == 0xEA000000:          # branch veneer
            imm = w0 & 0x00FFFFFF
            if imm & 0x800000:
                imm -= 0x1000000
            target = (stub + 8 + (imm << 2)) & 0xFFFFFFFF
            form = 'B'
        handler = r32(PTR_OFF + 4 * (ident - ID_MIN))
        ok = ROM_BASE <= handler < ROM_BASE + 0x100000
        rows.append((ident, names.get(ident, ''),
                     IMAGE_BASE + stub, form, target,
                     handler if ok else 0))

    out_dir = os.environ.get('FW_MAP_OUT', os.path.join(SHIM, 'build', 'fw'))
    os.makedirs(out_dir, exist_ok=True)
    out_csv = os.path.join(out_dir, 'firmware-services.csv')
    with open(out_csv, 'w') as f:
        f.write('svc_id,stub_addr,stub_form,veneer_target,handler_addr,name\n')
        for ident, name, stub, form, target, handler in rows:
            f.write('0x%05X,0x%08X,%s,%s,0x%08X,%s\n' %
                    (ident, stub, form,
                     '0x%08X' % target if target else '', handler, name))
    print('wrote %s (%d services)' % (out_csv, len(rows)))

    named = sum(1 for r in rows if r[1])
    ven = sum(1 for r in rows if r[3] == 'B')
    withh = sum(1 for r in rows if r[5])
    print('named: %d ; veneer (form B): %d ; handler known: %d' % (named, ven, withh))
    return 0


sys.exit(main())
