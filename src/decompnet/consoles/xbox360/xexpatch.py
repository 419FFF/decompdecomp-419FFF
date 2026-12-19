"""Apply an Xbox 360 title update (default.xexp) to a retail default.xex, writing an unencrypted, uncompressed XEX.
Follows XenonRecomp's XenonUtils/xex_patcher.cpp; the LZX decoder follows libmspack's lzxd.
usage: xexpatch.py BASE_XEX PATCH_XEXP OUTPUT_XEX    (the import calls apply(); Windows only: its AES)
Every page of the result is checked against the SHA-1 chain in its own header."""
import ctypes
import hashlib
import struct
import sys

RETAIL_KEY = bytes.fromhex("20B185A59D28FDC340583FBB0896BF91")


def aes_cbc_decrypt(key, data):
    """Windows' own AES (bcrypt.dll), zero IV."""
    bc = ctypes.WinDLL("bcrypt")
    alg, handle = ctypes.c_void_p(), ctypes.c_void_p()
    mode = ctypes.create_unicode_buffer("ChainingModeCBC")
    assert bc.BCryptOpenAlgorithmProvider(ctypes.byref(alg), "AES", None, 0) == 0
    assert bc.BCryptSetProperty(alg, "ChainingMode", mode, ctypes.sizeof(mode), 0) == 0
    assert bc.BCryptGenerateSymmetricKey(alg, ctypes.byref(handle), None, 0, key, len(key), 0) == 0
    whole = len(data) & ~15
    out, done, iv = ctypes.create_string_buffer(whole), ctypes.c_ulong(), ctypes.create_string_buffer(16)
    assert bc.BCryptDecrypt(handle, bytes(data[:whole]), whole, None, iv, 16, out, whole, ctypes.byref(done), 0) == 0
    bc.BCryptDestroyKey(handle)
    bc.BCryptCloseAlgorithmProvider(alg, 0)
    return out.raw + bytes(data[whole:])


EXTRA = [0, 0, 0, 0] + [min(17, n // 2 - 1) for n in range(4, 290)]
BASE = [0]
for bits in EXTRA[:-1]:
    BASE.append(BASE[-1] + (1 << bits))
SLOTS = {15: 30, 16: 32, 17: 34, 18: 36, 19: 38, 20: 42, 21: 50}


def table(lengths):
    """Canonical Huffman code as a lookup table: peek `width` bits -> (symbol, its length)."""
    width = max(lengths)
    if not width:
        return 0, []
    out, code = [None] * (1 << width), 0
    for length in range(1, width + 1):
        for symbol, n in enumerate(lengths):
            if n == length:
                start = code << (width - length)
                out[start:start + (1 << (width - length))] = [(symbol, length)] * (1 << (width - length))
                code += 1
        code <<= 1
    return width, out


def lzx(data, size, window_size, reference=b""):
    """`size` bytes from an LZX stream; `reference` is what matches may reach back into before the first byte."""
    words = data + bytes(8)
    pos, buf, left = 0, 0, 0

    def peek(n):
        nonlocal pos, buf, left
        while left < n:
            buf = ((buf & ((1 << left) - 1)) << 16) | words[pos] | (words[pos + 1] << 8)
            pos += 2
            left += 16
        return (buf >> (left - n)) & ((1 << n) - 1)

    def read(n):
        nonlocal left
        value = peek(n)
        left -= n
        return value

    def symbol(t):
        nonlocal left
        s, n = t[1][peek(t[0])]
        left -= n
        return s

    def lengths(into, first, last):
        pre = table([read(4) for _ in range(20)])
        i = first
        while i < last:
            z = symbol(pre)
            if z == 17 or z == 18:
                run = read(4) + 4 if z == 17 else read(5) + 20
                into[i:i + run] = [0] * run
            elif z == 19:
                run = read(1) + 4
                into[i:i + run] = [(into[i] - symbol(pre)) % 17] * run
            else:
                run = 1
                into[i] = (into[i] - z) % 17
            i += run

    window_bits = window_size.bit_length() - 1
    main_size = 256 + SLOTS[window_bits] * 8
    main_lengths, length_lengths = [0] * (main_size + 64), [0] * (249 + 64)
    out = bytearray(window_size - len(reference)) + bytearray(reference)
    start = len(out)
    end = start + size
    r0 = r1 = r2 = 1
    assert read(1) == 0, "stream uses Intel E8 translation: not handled"
    remaining, kind, block_length, frame_end = 0, 0, 0, start + 32768
    while len(out) < end:
        if len(out) >= frame_end:  # every 32 KiB of output, the input starts again on a 16-bit word
            left -= left % 16
            frame_end += 32768
        if not remaining:
            if kind == 3 and block_length & 1:
                pos += 1
            kind = read(3)
            remaining = block_length = (read(16) << 8) | read(8)
            if kind == 3:
                if not left:
                    peek(16)
                left = buf = 0
                r0, r1, r2 = struct.unpack_from("<III", words, pos)
                pos += 12
            else:
                assert kind in (1, 2), f"bad block type {kind}"
                if kind == 2:
                    aligned = table([read(3) for _ in range(8)])
                lengths(main_lengths, 0, 256)
                lengths(main_lengths, 256, main_size)
                main = table(main_lengths[:main_size])
                lengths(length_lengths, 0, 249)
                length_tree = table(length_lengths[:249])
        here = len(out)
        stop = min(here + remaining, frame_end, end)
        if kind == 3:
            out += words[pos:pos + stop - here]
            pos += stop - here
        else:
            width, lookup = main
            while len(out) < stop:
                while left < width:
                    buf = ((buf & ((1 << left) - 1)) << 16) | words[pos] | (words[pos + 1] << 8)
                    pos += 2
                    left += 16
                s, n = lookup[(buf >> (left - width)) & ((1 << width) - 1)]
                left -= n
                if s < 256:
                    out.append(s)
                    continue
                s -= 256
                match, slot = s & 7, s >> 3
                if match == 7:
                    match += symbol(length_tree)
                match += 2
                if slot == 0:
                    offset = r0
                elif slot == 1:
                    offset, r1, r0 = r1, r0, r1
                elif slot == 2:
                    offset, r2, r0 = r2, r0, r2
                else:
                    extra = EXTRA[slot]
                    offset = BASE[slot] - 2
                    if kind == 2 and extra >= 3:
                        if extra > 3:
                            offset += read(extra - 3) << 3
                        offset += symbol(aligned)
                    elif extra:
                        offset += read(extra)
                    r2, r1, r0 = r1, r0, offset
                source = len(out) - offset
                assert source >= 0, "match before the start of the window"
                if offset >= match:
                    out += out[source:source + match]
                else:
                    out += (bytes(out[source:]) * (match // offset + 1))[:match]
        remaining -= len(out) - here
        assert remaining >= 0, "block overran"
    return bytes(out[start:end])


class Xex:
    def __init__(self, data):
        self.data = data
        assert data[:4] == b"XEX2"
        self.header_size, = struct.unpack_from(">I", data, 8)
        self.security, count = struct.unpack_from(">II", data, 16)
        self.options = dict(struct.unpack_from(">II", data, 24 + 8 * i) for i in range(count))

    def key(self, under):
        return aes_cbc_decrypt(under, self.data[self.security + 336:self.security + 352])


def delta(patches, window_size, image):
    """XenonRecomp's lzxDeltaApplyPatch: zero, copy or decompress runs of `image` in place."""
    at = 0
    while at + 12 <= len(patches):
        old, new, size, packed = struct.unpack_from(">IIHH", patches, at)
        if not (old or new or size or packed):
            break
        at += 12
        if packed == 0:
            image[new:new + size] = bytes(size)
        elif packed == 1:
            image[new:new + size] = image[old:old + size]
        else:
            image[new:new + size] = lzx(bytes(patches[at:at + packed]), size, window_size, bytes(image[old:old + size]))
            at += packed


def apply(base_bytes, patch_bytes):
    base, patch = Xex(base_bytes), Xex(patch_bytes)
    d = patch.options[0x5FF]
    (_size, target_version, source_version) = struct.unpack_from(">3I", patch_bytes, d)
    digest, key_source = patch_bytes[d + 12:d + 32], patch_bytes[d + 32:d + 48]
    (target_headers, hdr_from, hdr_size, hdr_to, img_from, img_size, img_to) = struct.unpack_from(">7I", patch_bytes, d + 48)
    assert hashlib.sha1(base_bytes[base.security + 8:base.security + 264]).digest() == digest, "patch is for another base"
    fmt = patch.options[0x3FF]
    encrypted, compression, window_size, block_size = struct.unpack_from(">HHII", patch_bytes, fmt + 4)
    block_hash = patch_bytes[fmt + 16:fmt + 36]
    assert compression == 3, "not a delta patch"

    header = bytearray(max(target_headers, base.header_size))
    header[:target_headers] = base_bytes[:target_headers]
    if hdr_from:
        header[hdr_to:hdr_to + hdr_size] = header[hdr_from:hdr_from + hdr_size]
    delta(patch_bytes[d + 76:d + _size], window_size, header)
    header = header[:target_headers]
    new = Xex(bytes(header))

    base_key = base.key(RETAIL_KEY)
    new_key = new.key(RETAIL_KEY)
    patch_key = patch.key(new_key)
    assert aes_cbc_decrypt(new_key, key_source) == base_key, "patch key does not match the base"

    # the base program as it sits in memory
    f = base.options[0x3FF]
    info_size, base_encrypted, base_compression = struct.unpack_from(">IHH", base_bytes, f)
    body = base_bytes[base.header_size:]
    if base_encrypted:
        body = aes_cbc_decrypt(base_key, body)
    old_size, = struct.unpack_from(">I", base_bytes, base.security + 4)
    if base_compression == 2:
        window, size = struct.unpack_from(">II", base_bytes, f + 8)
        check = base_bytes[f + 16:f + 36]
        stream, at = bytearray(), 0
        while size:
            block = body[at:at + size]
            assert hashlib.sha1(block).digest() == check, "base block hash differs"
            at += size
            size, check = struct.unpack_from(">I", block)[0], block[4:24]
            p = 24
            while True:
                n = (block[p] << 8) | block[p + 1]
                p += 2
                if not n:
                    break
                stream += block[p:p + n]
                p += n
        print("decompressing the base program...", flush=True)
        image = bytearray(lzx(bytes(stream), old_size, window))
    else:
        assert base_compression == 1, "unhandled base compression"
        image, at = bytearray(), 0
        for i in range((info_size - 8) // 8):
            n, zeros = struct.unpack_from(">II", base_bytes, f + 8 + 8 * i)
            image += body[at:at + n] + bytes(zeros)
            at += n

    new_size, = struct.unpack_from(">I", header, new.security + 4)
    image += bytes(max(0, new_size - len(image)))
    if img_from:
        image[img_to:img_to + img_size] = image[img_from:img_from + img_size]
    data = patch_bytes[patch.header_size:]
    if encrypted:
        data = aes_cbc_decrypt(patch_key, data)
    print("applying the patch...", flush=True)
    at, blocks = 0, 0
    while block_size:
        block = data[at:at + block_size]
        assert hashlib.sha1(block).digest() == block_hash, "patch block hash differs"
        at += block_size
        delta(block[24:], window_size, image)
        block_size, block_hash = struct.unpack_from(">I", block)[0], block[4:24]
        blocks += 1
    del image[new_size:]

    # prove it: each run of pages is hashed with the next descriptor, starting from the header's own digest
    security = new.security
    page = 0x10000 if struct.unpack_from(">I", header, security + 272)[0] < 0x90000000 else 0x1000
    expected = bytes(header[security + 276:security + 296])
    count, = struct.unpack_from(">I", header, security + 384)
    at, good = 0, 0
    for i in range(count):
        entry = bytes(header[security + 388 + 24 * i:security + 412 + 24 * i])
        length = (struct.unpack_from(">I", entry)[0] >> 4) * page
        good += hashlib.sha1(bytes(image[at:at + length]) + entry).digest() == expected
        expected, at = entry[4:], at + length
    print(f"version {source_version:#x} -> {target_version:#x}, {blocks} patch blocks, image {new_size} bytes")
    print(f"page hashes matching: {good} of {count}; pages cover {at} of {new_size} bytes")
    assert good == count and at == new_size, "the patched image does not match its header"

    struct.pack_into(">HH", header, new.options[0x3FF] + 4, 0, 0)
    return bytes(header) + bytes(image)


if __name__ == "__main__":
    result = apply(open(sys.argv[1], "rb").read(), open(sys.argv[2], "rb").read())
    open(sys.argv[3], "xb").write(result)
    print("wrote", len(result), "bytes")
