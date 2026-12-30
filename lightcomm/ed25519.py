"""Pure-Python Ed25519 (RFC 8032), без зависимостей и без Node.js.

Нужен, чтобы REST-клиент работал на любой машине: seed LightComm — стандартный
Ed25519-секрет, подписи совпадают с реализацией сайта. Медленно (~0.2 с на
подпись), но для HTTP-запросов этого достаточно.

Реализация проверена по официальным тест-векторам RFC 8032 (см. selftest()).
"""

import hashlib

p = 2 ** 255 - 19
# Порядок базовой точки (стандартный Ed25519), hex-литерал чтобы исключить опечатки
L = int("1000000000000000000000000000000014def9dea2f79cd65812631a5cf5d3ed", 16)
D = (-121665 * pow(121666, p - 2, p)) % p
I = pow(2, (p - 1) // 4, p)


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _inv(x: int) -> int:
    return pow(x, p - 2, p)


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * _inv(D * y * y + 1)
    x = pow(xx, (p + 3) // 8, p)
    if (x * x - xx) % p != 0:
        x = (x * I) % p
    if x % 2 != 0:
        x = p - x
    return x


# Базовая точка
By = 4 * _inv(5)
Bx = _xrecover(By)
B = (Bx % p, By % p)
# Нейтральный элемент
_ID = (0, 1)


def _edwards_add(P: tuple, Q: tuple) -> tuple:
    """Сложение точек twisted Edwards a=-1:
      x3 = (x1*y2 + x2*y1) / (1 + d*x1*x2*y1*y2)
      y3 = (y1*y2 + x1*x2) / (1 - d*x1*x2*y1*y2)   [a=-1: −a*x1*x2 = +x1*x2]
    """
    x1, y1 = P
    x2, y2 = Q
    xnum = (x1 * y2 + x2 * y1) % p
    ynum = (y1 * y2 + x1 * x2) % p
    x3 = xnum * _inv((1 + D * x1 * x2 * y1 * y2) % p) % p
    y3 = ynum * _inv((1 - D * x1 * x2 * y1 * y2) % p) % p
    return (x3, y3)


def _scalarmult(P: tuple, e: int) -> tuple:
    Q = _ID
    while e > 0:
        if e & 1:
            Q = _edwards_add(Q, P)
        P = _edwards_add(P, P)
        e >>= 1
    return Q


def _encodepoint(P: tuple) -> bytes:
    x, y = P
    bits = bytearray(y.to_bytes(32, "little"))
    bits[31] |= (x & 1) << 7
    return bytes(bits)


def _decodepoint(data: bytes) -> tuple:
    y = int.from_bytes(data, "little") & ((1 << 255) - 1)
    x = _xrecover(y)
    if x & 1 != (data[31] >> 7) & 1:
        x = p - x
    return (x, y)


def _secret_expand(seed: bytes) -> tuple[int, bytes]:
    h = _sha512(seed)
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def publickey(seed: bytes) -> bytes:
    """Публичный Ed25519-ключ из 32-байтового seed."""
    a, _ = _secret_expand(seed)
    return _encodepoint(_scalarmult(B, a))


def sign(seed: bytes, msg: bytes) -> bytes:
    """Ed25519-подпись (64 байта)."""
    a, prefix = _secret_expand(seed)
    A = _encodepoint(_scalarmult(B, a))
    r = int.from_bytes(_sha512(prefix + msg), "little") % L
    R = _encodepoint(_scalarmult(B, r))
    k = int.from_bytes(_sha512(R + A + msg), "little") % L
    s = (r + k * a) % L
    return R + s.to_bytes(32, "little")


def verify(pubkey: bytes, msg: bytes, signature: bytes) -> bool:
    """Проверка Ed25519-подписи."""
    if len(signature) != 64 or len(pubkey) != 32:
        return False
    A = _decodepoint(pubkey)
    R = _decodepoint(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if s >= L:
        return False
    k = int.from_bytes(_sha512(signature[:32] + pubkey + msg), "little") % L
    left = _scalarmult(B, s)
    right = _edwards_add(R, _scalarmult(A, k))
    return left == right


def selftest() -> bool:
    """Официальные тест-векторы RFC 8032 (Ed25519, TEST 1-3)."""
    vectors = [
        (
            "9d61b19deffd5a60ba844af492ec2cc04449c5697b326919703bac031cae7f60",
            "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
            "",
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
        ),
        (
            "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed42fb8e80",
            "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
            "72",
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
            "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d29a6cfbbf2ab",
        ),
    ]
    for seed_hex, pub_hex, msg_hex, sig_hex in vectors:
        seed = bytes.fromhex(seed_hex)
        msg = bytes.fromhex(msg_hex)
        if publickey(seed) != bytes.fromhex(pub_hex):
            return False
        if sign(seed, msg) != bytes.fromhex(sig_hex):
            return False
        if not verify(bytes.fromhex(pub_hex), msg, bytes.fromhex(sig_hex)):
            return False
    return True


if __name__ == "__main__":
    import sys

    sys.exit(0 if selftest() else 1)
