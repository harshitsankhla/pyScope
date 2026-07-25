"""CPU work — imported application module."""


def heavy(steps: int = 8_000_000) -> int:
    """Busy work so this module shows up as a time hotspot."""
    acc = 0
    i = 0
    while i < steps:
        acc = (acc + (i * 1664525 + 1013904223)) & 0xFFFFFFFF
        i += 1
    return acc
