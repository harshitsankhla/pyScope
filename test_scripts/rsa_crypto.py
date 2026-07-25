#!/usr/bin/env python3
"""CPU-heavy RSA encrypt/decrypt workload for TraceLens timing validation."""

from __future__ import annotations

import argparse
import logging
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa


log = logging.getLogger("rsa_crypto")


def generate_keys(key_size: int):
    print(f"[rsa_crypto] generating RSA key pair ({key_size} bits)...")
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=key_size)
    public_key = private_key.public_key()
    return private_key, public_key


def encrypt_messages(public_key, messages: list[bytes]) -> list[bytes]:
    ciphertexts = []
    for msg in messages:
        ct = public_key.encrypt(
            msg,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        ciphertexts.append(ct)
    return ciphertexts


def decrypt_messages(private_key, ciphertexts: list[bytes]) -> list[bytes]:
    plains = []
    for ct in ciphertexts:
        pt = private_key.decrypt(
            ct,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        plains.append(pt)
    return plains


def run_round(key_size: int, message_count: int, payload_size: int) -> None:
    private_key, public_key = generate_keys(key_size)
    messages = [bytes([(i + j) % 256 for j in range(payload_size)]) for i in range(message_count)]
    log.info("encrypting %d messages", message_count)
    print(f"[rsa_crypto] encrypting {message_count} messages...")
    ciphertexts = encrypt_messages(public_key, messages)
    print(f"[rsa_crypto] decrypting {message_count} messages...")
    plains = decrypt_messages(private_key, ciphertexts)
    assert plains == messages
    log.info("round complete, verified %d messages", message_count)


def main() -> None:
    parser = argparse.ArgumentParser(description="RSA encrypt/decrypt stress test")
    parser.add_argument("--key-size", type=int, default=2048, help="RSA key size in bits")
    parser.add_argument("--messages", type=int, default=80, help="Messages per round")
    parser.add_argument("--payload-size", type=int, default=32, help="Plaintext bytes (OAEP limit applies)")
    parser.add_argument("--rounds", type=int, default=2, help="Full keygen+encrypt+decrypt rounds")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # OAEP SHA-256 with 2048-bit key supports small payloads only
    max_payload = args.key_size // 8 - 2 * 32 - 2
    if args.payload_size > max_payload:
        raise SystemExit(f"payload-size {args.payload_size} too large for key (max {max_payload})")

    t0 = time.perf_counter()
    for r in range(args.rounds):
        print(f"[rsa_crypto] === round {r + 1}/{args.rounds} ===")
        run_round(args.key_size, args.messages, args.payload_size)
    elapsed = time.perf_counter() - t0
    print(f"[rsa_crypto] done in {elapsed:.2f}s")


if __name__ == "__main__":
    main()
