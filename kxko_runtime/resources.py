"""Resource-aware limits; avoid both idle underuse and unsafe saturation."""
from __future__ import annotations
from dataclasses import dataclass
import os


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
        except Exception:
            cpu, memory, available = 0.0, 0.0, 0
        return cls(cpu, memory, available, False, 0)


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
