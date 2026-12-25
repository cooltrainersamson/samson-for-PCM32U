"""The answer to the PCM-32U's security question (Mode 27): GM's algorithm 0x31, which every Isuzu PCM-32U uses."""


def key_for_seed_algo31(seed: int) -> int:
    s = seed & 0xFFFF
    s = ((s & 0xFF) << 8) | ((s >> 8) & 0xFF)
    s = (s + 0xFB95) & 0xFFFF
    s = ((s << 10) | (s >> 6)) & 0xFFFF
    s = (-s) & 0xFFFF
    s = (s - 0x641E) & 0xFFFF
    return s
