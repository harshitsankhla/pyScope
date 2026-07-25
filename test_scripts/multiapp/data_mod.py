"""Data helpers — imported application module (not an external library)."""


def build_big_table(n: int = 40):
    """Build a large retained structure (~n * 256 KiB)."""
    table = []
    i = 0
    while i < n:
        block = bytearray(256 * 1024)
        block[0] = i % 256
        table.append(block)
        i += 1
    return table
