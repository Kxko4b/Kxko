"""Resource-aware limits; avoid both idle underuse and unsafe saturation."""
from __future__ import annotations
from dataclasses import dataclass
import os
import sys


@dataclass(frozen=True)
class ResourceSnapshot:
    cpu_percent: float = 0.0
    memory_percent: float = 0.0
    available_memory_mb: int = 0
    gpu_available: bool = False
    loaded_model_count: int = 0

    @classmethod
    def capture(cls) -> "ResourceSnapshot":
        try:
            import psutil  # optional dependency
            vm = psutil.virtual_memory()
            cpu = float(psutil.cpu_percent(interval=0.0))
            memory = float(vm.percent)
            available = int(vm.available / (1024 * 1024))
            return cls(cpu, memory, available, False, 0)
        except Exception:
            # Do not silently interpret a missing psutil install as zero
            # memory pressure. Use OS-native memory data as a reliable
            # fallback; CPU telemetry can remain unknown rather than block.
            if sys.platform == "win32":
                try:
                    import ctypes

                    class MEMORYSTATUSEX(ctypes.Structure):
                        _fields_ = [
                            ("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                        ]

                    status = MEMORYSTATUSEX()
                    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
                    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                        return cls(
                            0.0,
                            float(status.dwMemoryLoad),
                            int(status.ullAvailPhys / (1024 * 1024)),
                            False,
                            0,
                        )
                except Exception:
                    pass

            try:
                values = {}
                with open("/proc/meminfo", "r", encoding="ascii") as stream:
                    for line in stream:
                        key, separator, raw = line.partition(":")
                        if separator:
                            fields = raw.strip().split()
                            if fields:
                                values[key] = int(fields[0])
                total_kb = values.get("MemTotal", 0)
                available_kb = values.get("MemAvailable", values.get("MemFree", 0))
                if total_kb > 0:
                    memory = max(0.0, min(100.0, 100.0 * (total_kb - available_kb) / total_kb))
                    return cls(0.0, memory, int(available_kb / 1024), False, 0)
            except Exception:
                pass

            # Unknown is not the same as a healthy machine. Return zero
            # telemetry, while the caller can log that the probe is unavailable.
            return cls(0.0, 0.0, 0, False, 0)


@dataclass(frozen=True)
class ResourcePlan:
    max_parallel_tasks: int
    allow_large_local_model: bool
    reason: str


class ResourcePolicy:
    """Choose safe concurrency from live pressure, never chase 100% utilisation."""

    def __init__(self, *, max_parallel_tasks: int = 3, memory_reserve_mb: int = 1800):
        self.max_parallel_tasks = max(1, int(max_parallel_tasks))
        self.memory_reserve_mb = max(512, int(memory_reserve_mb))

    def plan(self, snapshot: ResourceSnapshot) -> ResourcePlan:
        if snapshot.memory_percent <= 0 and snapshot.available_memory_mb <= 0:
            return ResourcePlan(1, False, "memory telemetry unavailable: serialise work and avoid large local models")
        if snapshot.memory_percent >= 92 or (
            snapshot.available_memory_mb and snapshot.available_memory_mb < self.memory_reserve_mb
        ):
            return ResourcePlan(1, False, "critical memory pressure: serialise work and avoid large models")
        if snapshot.memory_percent >= 82:
            return ResourcePlan(1, False, "high memory pressure: serialise work")
        if snapshot.cpu_percent >= 90:
            return ResourcePlan(1, True, "high CPU pressure: avoid parallel inference")
        if snapshot.memory_percent >= 68:
            return ResourcePlan(min(2, self.max_parallel_tasks), True, "moderate memory pressure")
        return ResourcePlan(self.max_parallel_tasks, True, "resources available; allow bounded parallel work")


class ResourceRecoveryGuard:
    """Keep resource recovery state across persistent-runtime dispatches.

    A task may be paused several times while Windows memory is under pressure.
    This guard deliberately survives those dispatches so recovery requires two
    healthy samples instead of resetting its sample counter on every retry.
    """

    def __init__(
        self,
        *,
        critical_memory_percent: float = 98.0,
        minimum_available_memory_mb: int = 500,
        healthy_samples_required: int = 2,
    ) -> None:
        self.critical_memory_percent = float(critical_memory_percent)
        self.minimum_available_memory_mb = max(1, int(minimum_available_memory_mb))
        self.healthy_samples_required = max(1, int(healthy_samples_required))
        self.waiting = False
        self.healthy_samples = 0

    def check(self, snapshot: ResourceSnapshot) -> dict[str, object]:
        """Return whether work may proceed and retain recovery state between calls."""
        critically_low = snapshot.memory_percent >= self.critical_memory_percent or (
            snapshot.available_memory_mb > 0
            and snapshot.available_memory_mb < self.minimum_available_memory_mb
        )
        if critically_low:
            was_waiting = self.waiting
            self.waiting = True
            self.healthy_samples = 0
            return {
                "allow_work": False,
                "reason": "critical_windows_memory_pressure",
                "waiting": True,
                "was_waiting": was_waiting,
                "healthy_samples": 0,
            }

        if self.waiting:
            self.healthy_samples += 1
            if self.healthy_samples < self.healthy_samples_required:
                return {
                    "allow_work": False,
                    "reason": "confirming_windows_memory_recovery",
                    "waiting": True,
                    "was_waiting": True,
                    "healthy_samples": self.healthy_samples,
                }
            self.waiting = False
            self.healthy_samples = 0
            return {
                "allow_work": True,
                "recovered": True,
                "healthy_samples": self.healthy_samples_required,
            }

        return {"allow_work": True, "recovered": False, "healthy_samples": 0}
