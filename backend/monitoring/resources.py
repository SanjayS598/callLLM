from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import psutil

from backend.security.process import run_command


def shortage(data_dir: Path, min_ram_mb: int, min_disk_mb: int) -> str | None:
    """Say why a new agent should wait, or None when there is room for one."""
    ram = psutil.virtual_memory().available // 2**20
    disk = shutil.disk_usage(data_dir).free // 2**20
    if ram < min_ram_mb:
        return f"Waiting for memory: {ram} MB free, {min_ram_mb} MB needed."
    if disk < min_disk_mb:
        return f"Waiting for disk space: {disk} MB free, {min_disk_mb} MB needed."
    return None


async def snapshot(data_dir: Path) -> dict:
    mem, disk = psutil.virtual_memory(), shutil.disk_usage(data_dir)
    cpu = await asyncio.to_thread(psutil.cpu_percent, 0.2)
    gpu = None
    if shutil.which("nvidia-smi"):
        query = [
            "nvidia-smi",
            "--query-gpu=utilization.gpu,memory.used,memory.total",
            "--format=csv,noheader,nounits",
        ]
        result = await run_command(query, "/", 5)
        try:
            used = [int(v) for v in result.output.strip().splitlines()[0].split(",")]
            gpu = {"percent": used[0], "memory_used_mb": used[1], "memory_total_mb": used[2]}
        except (ValueError, IndexError):
            gpu = None
    return {
        "cpu_percent": cpu,
        "load": list(psutil.getloadavg()),
        "ram_used_mb": (mem.total - mem.available) // 2**20,
        "ram_total_mb": mem.total // 2**20,
        "disk_free_mb": disk.free // 2**20,
        "disk_total_mb": disk.total // 2**20,
        "gpu": gpu,
    }
