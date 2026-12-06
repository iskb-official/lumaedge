"""macOS system and process telemetry (GPU, Memory, CPU) without elevated privileges."""

from __future__ import annotations

import os
import plistlib
import re
import resource
import subprocess
import sys
import time
from typing import Any

_LAST_CPU_SAMPLE: tuple[float, float] | None = None


def _run_cmd(cmd: list[str], timeout: float = 1.2) -> bytes | None:
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        return res.stdout if res.returncode == 0 else None
    except Exception:
        return None


def read_process_stats(pid: int | None = None) -> dict[str, Any]:
    """Read current process RSS memory (MB) and CPU percentage via ps or resource fallback."""
    global _LAST_CPU_SAMPLE
    target_pid = pid or os.getpid()
    raw = _run_cmd(["ps", "-o", "rss=,%cpu=", "-p", str(target_pid)])
    if raw:
        parts = raw.decode("utf-8", errors="ignore").strip().split()
        if len(parts) >= 2:
            try:
                rss_kb = int(parts[0])
                cpu_pct = float(parts[1])
                return {
                    "app_memory_mb": round(rss_kb / 1024.0, 1),
                    "app_cpu_pct": round(cpu_pct, 1),
                }
            except ValueError:
                pass

    # Fallback using stdlib resource + process_time
    maxrss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_mb = maxrss / (1024.0**2) if sys.platform == "darwin" else maxrss / 1024.0
    now_wall = time.monotonic()
    now_cpu = time.process_time()
    cpu_pct = 0.0
    if _LAST_CPU_SAMPLE is not None:
        prev_wall, prev_cpu = _LAST_CPU_SAMPLE
        dt = now_wall - prev_wall
        if dt > 0.05:
            cpu_pct = max(0.0, ((now_cpu - prev_cpu) / dt) * 100.0)
    _LAST_CPU_SAMPLE = (now_wall, now_cpu)
    return {
        "app_memory_mb": round(rss_mb, 1),
        "app_cpu_pct": round(cpu_pct, 1),
    }


def read_system_memory() -> dict[str, Any]:
    """Read macOS physical memory usage from sysctl and vm_stat."""
    total_raw = _run_cmd(["sysctl", "-n", "hw.memsize"])
    vm_raw = _run_cmd(["vm_stat"])
    if not total_raw or not vm_raw:
        return {"mem_total_gb": None, "mem_used_gb": None, "mem_used_pct": None}

    try:
        total_bytes = int(total_raw.decode("utf-8").strip())
    except ValueError:
        return {"mem_total_gb": None, "mem_used_gb": None, "mem_used_pct": None}

    text = vm_raw.decode("utf-8", errors="ignore")
    page_match = re.search(r"page size of (\d+) bytes", text)
    page_size = int(page_match.group(1)) if page_match else 16384

    def _pages(label: str) -> int:
        m = re.search(rf"^{re.escape(label)}:\s+(\d+)\.", text, flags=re.MULTILINE)
        return int(m.group(1)) if m else 0

    active = _pages("Pages active")
    wired = _pages("Pages wired down")
    compressed = _pages("Pages occupied by compressor")
    used_bytes = (active + wired + compressed) * page_size

    total_gb = total_bytes / (1024**3)
    used_gb = used_bytes / (1024**3)
    used_pct = (used_bytes / total_bytes) * 100.0 if total_bytes > 0 else 0.0
    return {
        "mem_total_gb": round(total_gb, 1),
        "mem_used_gb": round(used_gb, 1),
        "mem_used_pct": round(min(100.0, max(0.0, used_pct)), 1),
    }


def _find_accelerator_dict(obj: Any) -> dict[str, Any] | None:
    if isinstance(obj, dict):
        if "PerformanceStatistics" in obj:
            return obj
        for val in obj.values():
            found = _find_accelerator_dict(val)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_accelerator_dict(item)
            if found is not None:
                return found
    return None


def read_gpu_stats() -> dict[str, Any]:
    """Read macOS GPU utilization and memory via IOAccelerator XML plist."""
    raw = _run_cmd(["ioreg", "-a", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"], timeout=1.5)
    if not raw:
        return {
            "gpu_model": None,
            "gpu_util_pct": None,
            "gpu_renderer_pct": None,
            "gpu_tiler_pct": None,
            "gpu_mem_mb": None,
            "gpu_alloc_mb": None,
        }

    try:
        plist = plistlib.loads(raw)
    except Exception:
        return {
            "gpu_model": None,
            "gpu_util_pct": None,
            "gpu_renderer_pct": None,
            "gpu_tiler_pct": None,
            "gpu_mem_mb": None,
            "gpu_alloc_mb": None,
        }

    node = _find_accelerator_dict(plist)
    if not node:
        return {
            "gpu_model": None,
            "gpu_util_pct": None,
            "gpu_renderer_pct": None,
            "gpu_tiler_pct": None,
            "gpu_mem_mb": None,
            "gpu_alloc_mb": None,
        }

    perf = node.get("PerformanceStatistics", {})
    if not isinstance(perf, dict):
        perf = {}

    device_pct = perf.get("Device Utilization %")
    renderer_pct = perf.get("Renderer Utilization %")
    tiler_pct = perf.get("Tiler Utilization %")
    util = device_pct if device_pct is not None else renderer_pct
    in_use = perf.get("In use system memory")
    alloc = perf.get("Alloc system memory")

    return {
        "gpu_model": node.get("model"),
        "gpu_util_pct": int(util) if util is not None else None,
        "gpu_renderer_pct": int(renderer_pct) if renderer_pct is not None else None,
        "gpu_tiler_pct": int(tiler_pct) if tiler_pct is not None else None,
        "gpu_mem_mb": round(int(in_use) / (1024**2), 1) if in_use is not None else None,
        "gpu_alloc_mb": round(int(alloc) / (1024**2), 1) if alloc is not None else None,
    }


def collect_telemetry(pid: int | None = None) -> dict[str, Any]:
    """Collect combined process, memory, and GPU telemetry."""
    cpu_raw = _run_cmd(["sysctl", "-n", "machdep.cpu.brand_string"])
    cpu_brand = cpu_raw.decode("utf-8", errors="ignore").strip() if cpu_raw else None

    out: dict[str, Any] = {"cpu_brand": cpu_brand}
    out.update(read_process_stats(pid))
    out.update(read_system_memory())
    out.update(read_gpu_stats())
    return out
