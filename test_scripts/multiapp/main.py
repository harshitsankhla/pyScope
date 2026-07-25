#!/usr/bin/env python3
"""Entry point for multi-module sample app (local package-style modules)."""

# Local application modules (same folder) — not third-party libraries.
from data_mod import build_big_table
from worker import heavy


def main() -> None:
    print("[multiapp] building table...")
    table = build_big_table(48)
    print("[multiapp] table chunks:", len(table))
    print("[multiapp] running worker.heavy...")
    checksum = heavy()
    print("[multiapp] done checksum=", checksum, "chunks=", len(table))


if __name__ == "__main__":
    main()
