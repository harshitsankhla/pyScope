#!/usr/bin/env python3
"""Small PyTorch MNIST training loop; uses MPS on Apple Silicon when available."""

from __future__ import annotations

import argparse
import logging
import time

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.data import DataLoader
from torchvision import datasets, transforms

log = logging.getLogger("torch_mnist")


class SmallCNN(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.conv1 = nn.Conv2d(1, 16, 3, 1)
        self.conv2 = nn.Conv2d(16, 32, 3, 1)
        self.fc1 = nn.Linear(5 * 5 * 32, 64)
        self.fc2 = nn.Linear(64, 10)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = F.relu(self.conv1(x))
        x = F.max_pool2d(x, 2)
        x = F.relu(self.conv2(x))
        x = F.max_pool2d(x, 2)
        x = torch.flatten(x, 1)
        x = F.relu(self.fc1(x))
        x = self.fc2(x)
        return x


def pick_device(prefer: str) -> torch.device:
    prefer = prefer.lower()
    if prefer == "mps":
        if torch.backends.mps.is_available():
            return torch.device("mps")
        print("[mnist] MPS requested but not available; falling back")
    if prefer == "cuda":
        if torch.cuda.is_available():
            return torch.device("cuda")
        print("[mnist] CUDA requested but not available; falling back")
    if prefer == "auto":
        if torch.backends.mps.is_available():
            return torch.device("mps")
        if torch.cuda.is_available():
            return torch.device("cuda")
    return torch.device("cpu")


def train_one_epoch(model, loader, optimizer, device, max_batches: int) -> float:
    model.train()
    total_loss = 0.0
    n = 0
    for batch_idx, (data, target) in enumerate(loader):
        if batch_idx >= max_batches:
            break
        data, target = data.to(device), target.to(device)
        optimizer.zero_grad(set_to_none=True)
        output = model(data)
        loss = F.cross_entropy(output, target)
        loss.backward()
        optimizer.step()
        total_loss += float(loss.item())
        n += 1
        if (batch_idx + 1) % 20 == 0:
            print(f"[mnist] batch {batch_idx + 1}/{max_batches} loss={loss.item():.4f}")
            log.info("batch %d loss=%.4f", batch_idx + 1, loss.item())
    return total_loss / max(n, 1)


def main() -> None:
    parser = argparse.ArgumentParser(description="Tiny MNIST training for TraceLens")
    parser.add_argument("--epochs", type=int, default=1)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--max-batches", type=int, default=40, help="Batches per epoch (keeps runtime bounded)")
    parser.add_argument("--data-dir", default="/tmp/tracelens_mnist", help="MNIST download/cache dir")
    parser.add_argument(
        "--device",
        default="auto",
        choices=["auto", "cpu", "mps", "cuda"],
        help="Device selection (auto prefers MPS then CUDA then CPU)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    device = pick_device(args.device)
    print(f"[mnist] using device: {device}")

    transform = transforms.Compose(
        [transforms.ToTensor(), transforms.Normalize((0.1307,), (0.3081,))]
    )
    print(f"[mnist] loading dataset into {args.data_dir} ...")
    dataset = datasets.MNIST(args.data_dir, train=True, download=True, transform=transform)
    loader = DataLoader(dataset, batch_size=args.batch_size, shuffle=True, num_workers=0)

    model = SmallCNN().to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=1e-3)

    t0 = time.perf_counter()
    for epoch in range(args.epochs):
        print(f"[mnist] === epoch {epoch + 1}/{args.epochs} ===")
        avg_loss = train_one_epoch(model, loader, optimizer, device, args.max_batches)
        print(f"[mnist] epoch {epoch + 1} avg_loss={avg_loss:.4f}")
    # Sync accelerator before timing end
    if device.type == "mps":
        torch.mps.synchronize()
    elif device.type == "cuda":
        torch.cuda.synchronize()
    elapsed = time.perf_counter() - t0
    print(f"[mnist] training done in {elapsed:.2f}s on {device}")


if __name__ == "__main__":
    main()
