#!/usr/bin/env python3
"""
mhgu_voice.py - ganti slot suara di file voice .arc Monster Hunter Generations Ultimate (Switch)

Contoh:
    python mhgu_voice.py 01.arc 01_baru.arc 0=serang1.wav 1=serang2.mp3 3=damage.wav
    python mhgu_voice.py 06.arc 06_baru.arc --no-rev 5=serang.wav 5rev=serang_rev.wav
    python mhgu_voice.py 20.arc 20_baru.arc --replace-dir new_voice\\20 --gain-factor 1.5
    python mhgu_voice.py 01.arc --info                # lihat isi dan durasi tiap slot
    python mhgu_voice.py 01.arc --dump keluar/        # simpan semua slot jadi WAV

Kebutuhan: Python 3, numpy, scipy. Untuk MP3 / format lain perlu ffmpeg di PATH.

Format yang dipakai (hasil analisis file asli):
  - .arc  : header 12 byte ('ARC\\0', versi, jumlah file), lalu tabel 80 byte per file
            (nama 64 byte, hash ekstensi, ukuran zlib, ukuran asli | 0x40000000, offset).
            Data mulai di offset 0x8000, setiap file di-zlib dan ditaruh berurutan.
  - klip  : header 0x78 byte + audio DSP-ADPCM mono 48 kHz (frame 8 byte = 14 sample),
            koefisien prediksi (16 x int16) ada di offset 0x18.
Tabel suara (SBKR/SRQR) tidak menyimpan panjang klip, jadi panjang klip bebas.
Klip yang jauh lebih panjang dari aslinya (< 0.5 detik) berisiko terpotong di game.
"""
import argparse, math, os, struct, subprocess, sys, tempfile, wave, zlib
import numpy as np
from scipy.signal import resample_poly

WAV_EXT = 0x79C47B59          # hash ekstensi klip suara
RATE = 48000
TARGET_RMS, KNEE, CEIL = 9000.0, 18000.0, 31500.0   # penyamaan volume + soft limiter


# ---------------------------------------------------------------- arc
def load_arc(path):
    with open(path, 'rb') as source:
        d = source.read()
    if d[:4] != b'ARC\0':
        sys.exit('Bukan file .arc yang dikenal: ' + path)
    n = struct.unpack('<H', d[6:8])[0]
    ents = []
    for i in range(n):
        o = 12 + i * 80
        name = d[o:o + 64].split(b'\0')[0].decode(errors='replace')
        ext, cs, ds, off = struct.unpack('<IIII', d[o + 64:o + 80])
        ents.append([name, ext, zlib.decompress(d[off:off + cs])])
    return d[:12], ents


def write_arc(path, hdr, ents):
    table, blobs, off = bytearray(), [], 0x8000
    for name, ext, dec in ents:
        comp = zlib.compress(dec, 6)
        table += name.encode().ljust(64, b'\0') + struct.pack('<IIII', ext, len(comp), 0x40000000 | len(dec), off)
        blobs.append(comp)
        off += len(comp)
    out = bytearray(hdr) + table
    out += bytes(0x8000 - len(out))
    for b in blobs:
        out += b
    with open(path, 'wb') as destination:
        destination.write(out)


def slot_of(name):
    return name.split('\\')[-1]


# ---------------------------------------------------------------- DSP-ADPCM
def coefs_of(dec):
    return list(struct.unpack('<16h', dec[0x18:0x38]))


def decode(dec):
    ns = struct.unpack('<I', dec[0x60:0x64])[0]
    c, data, h1, h2, out = coefs_of(dec), dec[0x78:], 0, 0, []
    for f in range((ns + 13) // 14):
        fr = data[f * 8:f * 8 + 8]
        pred, sc = fr[0] >> 4, 1 << (fr[0] & 15)
        c1, c2 = c[pred * 2], c[pred * 2 + 1]
        for i in range(14):
            b = fr[1 + i // 2]
            nib = (b >> 4) if i % 2 == 0 else (b & 15)
            if nib >= 8:
                nib -= 16
            s = max(-32768, min(32767, (nib * sc * 2048 + 1024 + c1 * h1 + c2 * h2) >> 11))
            out.append(s)
            h2, h1 = h1, s
    return np.array(out[:ns], dtype=np.int16)


def open_loop_cost(x, c):
    n = (len(x) + 13) // 14 * 14
    xp = np.zeros(n + 2)
    xp[2:len(x) + 2] = x
    h1, h2, cur = xp[1:-1], xp[:-2], xp[2:]
    best = None
    for p in range(8):
        res = cur - (c[2 * p] * h1 + c[2 * p + 1] * h2) / 2048.0
        e = (res.reshape(-1, 14) ** 2).sum(axis=1)
        best = e if best is None else np.minimum(best, e)
    return best.sum()


def encode_frame(smp, h1, h2, c):
    best = None
    for p in range(8):
        c1, c2 = c[2 * p], c[2 * p + 1]
        a, b, mx = h1, h2, 0
        for s in smp:
            mx = max(mx, abs(s - ((c1 * a + c2 * b) >> 11)))
            b, a = a, s
        k0 = 0
        while k0 < 15 and mx > (7 << k0) + (1 << k0) // 2:
            k0 += 1
        for k in range(k0, min(k0 + 3, 16)):
            sc = 1 << k
            a, b, err, nibs = h1, h2, 0, []
            for s in smp:
                pr = c1 * a + c2 * b
                q = max(-8, min(7, int(round((s * 2048 - pr) / (sc * 2048.0)))))
                y = max(-32768, min(32767, (q * sc * 2048 + 1024 + pr) >> 11))
                err += (s - y) ** 2
                nibs.append(q & 15)
                b, a = a, y
            if best is None or err < best[0]:
                best = (err, p, k, nibs, a, b)
    _, p, k, nibs, a, b = best
    fr = bytearray([(p << 4) | k])
    for i in range(0, 14, 2):
        fr.append((nibs[i] << 4) | nibs[i + 1])
    return bytes(fr), a, b


def encode(x, coef_sets):
    x = np.round(x).astype(np.int64)
    c = coef_sets[int(np.argmin([open_loop_cost(x.astype(float), cs) for cs in coef_sets]))]
    ns = len(x)
    pad = np.zeros((ns + 13) // 14 * 14, dtype=np.int64)
    pad[:ns] = x
    h1 = h2 = 0
    out = bytearray()
    for f in range(len(pad) // 14):
        fr, h1, h2 = encode_frame([int(v) for v in pad[f * 14:f * 14 + 14]], h1, h2, c)
        out += fr
    return c, bytes(out), ns


def build_entry(c, data, ns):
    hdr = bytearray(0x78)
    hdr[0:8] = bytes.fromhex('0200000001000001')
    struct.pack_into('<If', hdr, 8, math.ceil(ns * 8 / 14), ns / RATE)
    hdr[0x10:0x18] = bytes.fromhex('e10708020c042b00')
    struct.pack_into('<16h', hdr, 0x18, *c)
    struct.pack_into('<II', hdr, 0x60, ns, RATE)
    struct.pack_into('<I', hdr, 0x70, ns - 1)
    body = bytes(hdr) + data
    return body + bytes((-len(body) + 0x78) % 256)      # bagian audio dipadding ke kelipatan 256


# ---------------------------------------------------------------- audio input
def read_audio(path):
    """Baca WAV/MP3/dll jadi float mono 48 kHz (pakai ffmpeg kalau bukan WAV 16-bit)."""
    if not os.path.isfile(path):
        raise FileNotFoundError('File audio tidak ditemukan: ' + path)
    try:
        with wave.open(path, 'rb') as w:
            width = w.getsampwidth()
            if width not in (1, 2):
                raise ValueError
            sr, ch = w.getframerate(), w.getnchannels()
            raw = w.readframes(w.getnframes())
        if width == 1:
            x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128) * 256
        else:
            x = np.frombuffer(raw, dtype='<i2').astype(np.float64)
        if ch > 1:
            x = x.reshape(-1, ch).mean(axis=1)
        if sr != RATE:
            g = math.gcd(sr, RATE)
            x = resample_poly(x, RATE // g, sr // g)
        return x
    except (wave.Error, EOFError, ValueError):
        tmp = tempfile.NamedTemporaryFile(suffix='.wav', delete=False).name
        try:
            subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', path, '-ac', '1', '-ar', str(RATE),
                            '-c:a', 'pcm_s16le', tmp], check=True)
            with wave.open(tmp, 'rb') as w:
                return np.frombuffer(w.readframes(w.getnframes()), dtype='<i2').astype(np.float64)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


def loudness(x):
    x = x / max(np.sqrt((x ** 2).mean()), 1e-9) * TARGET_RMS
    return soft_limit(x)


def soft_limit(x):
    a = np.abs(x)
    over = a > KNEE
    x[over] = np.sign(x[over]) * (KNEE + (CEIL - KNEE) * np.tanh((a[over] - KNEE) / (CEIL - KNEE)))
    return x


def apply_gain(x, factor):
    if not math.isfinite(factor) or factor <= 0:
        raise ValueError('Faktor volume harus angka lebih besar dari 0')
    return soft_limit(x * factor)


def save_wav(path, pcm):
    w = wave.open(path, 'wb')
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
    w.writeframes(pcm.astype('<i2').tobytes())
    w.close()


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('arc_in')
    ap.add_argument('arc_out', nargs='?')
    ap.add_argument('slots', nargs='*', help='NOMOR=file, contoh 0=serang.wav; gunakan 5rev=file untuk slot _05rev')
    ap.add_argument('--info', action='store_true', help='tampilkan isi arc lalu selesai')
    ap.add_argument('--dump', metavar='FOLDER', help='simpan semua klip jadi WAV')
    ap.add_argument('--no-rev', action='store_true', help='jangan timpa slot _05rev saat slot 5 diganti')
    ap.add_argument('--no-normalize', action='store_true', help='jangan samakan volume')
    ap.add_argument('--replace-dir', metavar='FOLDER', help='ganti slot dari WAV yang nama filenya cocok dengan ARC')
    ap.add_argument('--gain-factor', type=float, help='pengali volume, misalnya 1.5 = 150%%; menonaktifkan normalisasi')
    a = ap.parse_args()

    hdr, ents = load_arc(a.arc_in)
    idx = {slot_of(e[0]): i for i, e in enumerate(ents)}
    clips = [e for e in ents if e[1] == WAV_EXT]

    if a.info or a.dump:
        if a.dump:
            os.makedirs(a.dump, exist_ok=True)
        for e in clips:
            pcm = decode(e[2])
            print('%-10s %.2f detik' % (slot_of(e[0]), len(pcm) / RATE))
            if a.dump:
                save_wav(os.path.join(a.dump, slot_of(e[0]) + '.wav'), pcm)
        return
    if not a.arc_out:
        ap.error('arc_out wajib diisi')
    if a.gain_factor is not None and (not math.isfinite(a.gain_factor) or a.gain_factor <= 0):
        ap.error('--gain-factor harus angka lebih besar dari 0')
    if a.replace_dir:
        if a.slots:
            ap.error('gunakan --replace-dir atau NOMOR=file, jangan keduanya')
        if not os.path.isdir(a.replace_dir):
            ap.error('folder WAV tidak ditemukan: ' + a.replace_dir)
        matched, ignored = [], []
        for filename in sorted(os.listdir(a.replace_dir)):
            path = os.path.join(a.replace_dir, filename)
            if not os.path.isfile(path) or not filename.lower().endswith('.wav'):
                continue
            target = os.path.splitext(filename)[0]
            if target in idx:
                matched.append('%s=%s' % (target, path))
            else:
                ignored.append(filename)
        if ignored:
            print('Lewati WAV yang tidak cocok dengan slot ARC: ' + ', '.join(ignored))
        a.slots = matched
    if not a.slots:
        ap.error('minimal satu NOMOR=file atau WAV cocok di --replace-dir')

    coef_sets = [coefs_of(e[2]) for e in clips if struct.unpack('<I', e[2][0x60:0x64])[0] > 1000]
    for item in a.slots:
        target, sep, path = item.partition('=')
        named_target = target in idx
        is_rev = target.endswith('rev')
        if named_target:
            slot_name = target.rsplit('_', 1)[-1]
            is_rev = slot_name.endswith('rev')
            num_text = slot_name[:-3] if is_rev else slot_name
            key = [target]
        else:
            num_text = target[:-3] if is_rev else target
            key = []
        if not sep or not path or not num_text.isdigit():
            ap.error('format slot harus NOMOR=file atau NOMORrev=file')
        num = int(num_text)
        if not named_target:
            suffix = '_%02drev' % num if is_rev else '_%02d' % num
            key = [k for k in idx if k.endswith(suffix)]
        if not key:
            sys.exit('Slot %s tidak ada di arc' % target)
        x = read_audio(path)
        if a.gain_factor is not None:
            x = apply_gain(x, a.gain_factor)
        elif not a.no_normalize:
            x = loudness(x)
        c, data, ns = encode(x, coef_sets)
        ent = build_entry(c, data, ns)
        ents[idx[key[0]]][2] = ent
        rev_key = key[0] + 'rev'
        if num == 5 and not is_rev and not named_target and not a.no_rev and rev_key in idx:
            ents[idx[rev_key]][2] = ent
        if ns / RATE > 0.8:
            print('Peringatan: %s panjangnya %.2f detik (asli < 0.5 detik), bisa terpotong di game.' % (path, ns / RATE))
        print('slot %s <- %s (%.2f detik)' % (target, path, ns / RATE))
    write_arc(a.arc_out, hdr, ents)
    print('Selesai:', a.arc_out)


if __name__ == '__main__':
    main()
