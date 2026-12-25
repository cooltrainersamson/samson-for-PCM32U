"""The two J1850 messages that put data into the ECU: Mode 34 (request download) and Mode 36 (transfer data).

    34:  6C 10 F0 34 <00> <size, 2> <address, 3>                               answer 74
    36:  6D 10 F0 36 <type> <size, 2> <address, 3> <data> <checksum, 2>        answer 76

The checksum is the sum of everything from the type to the end of the data. Type 00 stores the data, type 80
starts the code at the address.

Unless safe=False is given, only RAM can be written and nothing can be started. A wrong checksum is no danger:
the ECU refuses the block.
"""

RAM_LO, RAM_HI = 0xFF8000, 0xFFBFFF
# tech2_process.Tech2 sets these to 6C 10 F0 and 6D 10 F0. The flash program takes nothing else.
HDR_34 = bytes([0x6C, 0x10, 0xF1])
HDR_36 = bytes([0x6C, 0x10, 0xF1])


def _addr24(a):
    return [(a >> 16) & 0xFF, (a >> 8) & 0xFF, a & 0xFF]


def mode36_checksum(tt, length, addr_bytes, data):
    return (tt + ((length >> 8) & 0xFF) + (length & 0xFF) + sum(addr_bytes) + sum(data)) & 0xFFFF


def _assert_ram(addr, nbytes):
    if not (RAM_LO <= addr and addr + nbytes - 1 <= RAM_HI):
        raise ValueError(
            f"BRICK-SAFETY: 0x{addr:06X}+{nbytes} outside writable SRAM "
            f"0x{RAM_LO:06X}-0x{RAM_HI:06X}. Refusing (would risk flash).")


def build_request_download(addr: int, size: int, fmt: int = 0x00, safe: bool = True) -> bytes:
    if safe:
        _assert_ram(addr, size)
    return HDR_34 + bytes([0x34, fmt, (size >> 8) & 0xFF, size & 0xFF, *_addr24(addr)])


def build_transfer_data(addr: int, data: bytes, tt: int = 0x00, safe: bool = True) -> bytes:
    if safe:
        if tt != 0x00:
            raise ValueError(f"BRICK-SAFETY: safe mode allows only TT=0x00 (download); "
                             f"got 0x{tt:02X}. 0x80/0x83 = EXECUTE — refused.")
        _assert_ram(addr, len(data))
    ab = _addr24(addr)
    ck = mode36_checksum(tt, len(data), ab, data)
    return HDR_36 + bytes([0x36, tt, (len(data) >> 8) & 0xFF, len(data) & 0xFF,
                           *ab, *data, (ck >> 8) & 0xFF, ck & 0xFF])
