#!/usr/bin/env python3
"""Read video frames into a large in-memory dict (memory hotspot validation)."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger("video_frames_memory")

DEFAULT_VIDEO = "/Users/harshit/Scratch/trackerEvaluation/testvideos/test1.mp4"

# Retained at module scope so post-run scanners can still observe peak data.
FRAMES_DICT: dict | None = None


def load_frames(video_path: str, max_frames: int) -> dict[int, np.ndarray]:
    """Decode frames and retain full copies in a dict (intentional memory growth)."""
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video: {video_path}")

    frames_dict: dict[int, np.ndarray] = {}
    idx = 0
    print(f"[video] reading up to {max_frames} frames from {video_path}")
    while idx < max_frames:
        ok, frame = cap.read()
        if not ok:
            break
        # Copy so OpenCV buffer reuse does not collapse memory footprint
        frames_dict[idx] = frame.copy()
        if (idx + 1) % 25 == 0:
            print(f"[video] stored {idx + 1} frames...")
            log.info("stored %d frames", idx + 1)
        idx += 1

    cap.release()
    return frames_dict


def summarize(frames_dict: dict[int, np.ndarray]) -> None:
    n = len(frames_dict)
    if n == 0:
        print("[video] no frames loaded")
        return
    sample = next(iter(frames_dict.values()))
    bytes_est = sum(arr.nbytes for arr in frames_dict.values())
    print(f"[video] frames_dict size: {n} frames")
    print(f"[video] frame shape: {sample.shape} dtype={sample.dtype}")
    print(f"[video] retained pixel bytes: {bytes_est / (1024 * 1024):.1f} MiB")
    # Touch data so it is not optimized away
    checksum = int(frames_dict[0].sum()) ^ int(frames_dict[n - 1].sum())
    print(f"[video] checksum={checksum}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Load video frames into a large dict")
    parser.add_argument(
        "--video",
        default=DEFAULT_VIDEO,
        help="Path to input video (default: local test1.mp4)",
    )
    parser.add_argument(
        "--max-frames",
        type=int,
        default=100,
        help="Max frames to retain (controls memory; ~2.7MiB/frame at 1280x720 BGR)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    path = Path(args.video)
    if not path.is_file():
        print(f"error: video not found: {path}", file=sys.stderr)
        raise SystemExit(2)

    global FRAMES_DICT
    frames_dict = load_frames(str(path), args.max_frames)
    FRAMES_DICT = frames_dict
    summarize(frames_dict)
    print("[video] done (frames_dict still alive until process exit)")


if __name__ == "__main__":
    main()
