#!/usr/bin/env python3
"""
test0 — simplest TraceLens demo (stdlib only, no third-party packages).

Two functions:
  1) make_big_data  — builds a large list (easy to spot in Memory hotspots)
  2) burn_time      — pure CPU work so Total runtime is ~5 seconds

Run:
  ./build/tracelens run --mode detailed --output reports/test0_detailed.json -- \\
    python3 test_scripts/test0_simple.py
"""


def make_big_data():
    """Create one large object: a list of many medium bytearrays (~32 MiB)."""
    # 128 chunks * 256 KiB = 32 MiB of retained buffers
    chunks = 128
    chunk_bytes = 256 * 1024
    big_list = []
    i = 0
    while i < chunks:
        block = bytearray(chunk_bytes)
        block[0] = i % 256
        block[-1] = (i * 3) % 256
        big_list.append(block)
        i += 1
    return big_list


def burn_time():
    """
    Busy CPU loop lasting about 5 seconds on a typical laptop.
    No imports — work volume is fixed so the dashboard Total runtime is easy to read.
    """
    # Tuned for ~5s wall clock on Apple Silicon / modern x86; adjust STEPS if needed.
    STEPS = 62_000_000
    acc = 0
    i = 0
    while i < STEPS:
        # cheap arithmetic the interpreter cannot skip entirely
        acc = (acc + (i * 1664525 + 1013904223)) & 0xFFFFFFFF
        i += 1
    return acc


def main():
    print("[test0] building large object...")
    big_list = make_big_data()
    print("[test0] big_list length:", len(big_list), "chunk_bytes:", len(big_list[0]))
    print("[test0] burning ~5 seconds of CPU...")
    checksum = burn_time()
    # Keep big_list alive until the end so memory profilers can see it
    print("[test0] done. checksum=", checksum, "retained_chunks=", len(big_list))


if __name__ == "__main__":
    main()
