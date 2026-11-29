#!/bin/sh
# prepare_runtime.sh -- build the A: volume the PC profile boots from.
#
# TWO THINGS HERE ARE NOT OBVIOUS, and both of them cost an afternoon once:
#
#   1. The A: volume inside PRIME_APP.DAT is a FAT16 that starts at 0x2000, but
#      its BPB has zero heads, zero sectors-per-track and zero total sectors.
#      mtools refuses to mount that ("zero number of heads or sectors"), so the
#      three fields are patched before copying.  Nothing else in the image is
#      touched.
#
#   2. The firmware opens A:\dummy.DAT.  HP does not ship it: the same bytes
#      live at programs/misc/armfir.dat, and the calculator's own installer
#      publishes them under the second name.  Without it the firmware boots to
#      an empty shell -- no font, no help text, no strings at all.
#
# usage: tools/prepare_runtime.sh <PRIME_APP.DAT> <runtime/prime_data>
set -e

FW=${1:?usage: prepare_runtime.sh PRIME_APP.DAT runtime/prime_data}
DATA=${2:?usage: prepare_runtime.sh PRIME_APP.DAT runtime/prime_data}
MTools=${MTOOLS:-}

for tool in mcopy mdir; do
    command -v "$tool" >/dev/null 2>&1 || {
        echo "$0: $tool not found; set MTOOLS to a directory containing it" >&2
        exit 1
    }
done

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

python3 - "$FW" "$work/a.img" <<'PY'
import struct, sys

source, out = sys.argv[1], sys.argv[2]
with open(source, 'rb') as f:
    f.seek(0x2000)
    boot = bytearray(f.read(512))
if boot[54:57] != b'FAT':
    sys.exit('no FAT signature at 0x2000+54: not the A: volume')
with open(source, 'rb') as f:
    f.seek(0x2000)
    image = bytearray(f.read())
sectors = len(image) // 512
struct.pack_into('<H', image, 24, 63)                     # sectors per track
struct.pack_into('<H', image, 26, 255)                    # heads
struct.pack_into('<H', image, 19, sectors if sectors < 65536 else 0)
struct.pack_into('<I', image, 32, sectors)                # total sectors (32)
with open(out, 'wb') as f:
    f.write(image)
print('A: image %d sectors (%d KiB) from %s' % (sectors, sectors // 2, source))
PY

mkdir -p "$DATA/A"
rm -rf "$DATA/A"/*
mcopy -s -i "$work/a.img" ::/ "$DATA/A/"

src="$DATA/A/programs/misc/armfir.dat"
[ -f "$src" ] || { echo "$0: $src missing: is this the right image?" >&2; exit 1; }
cp -f "$src" "$DATA/A/dummy.DAT"

printf 'A: volume ready: %s files, dummy.DAT %s bytes\n' \
    "$(find "$DATA/A" -type f | wc -l)" "$(stat -c %s "$DATA/A/dummy.DAT")"
