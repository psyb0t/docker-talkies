"""Model placement and conservative memory admission."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

log = logging.getLogger("talkies.scheduler")

_MAX_INSTANCES = 256
_KIB_PER_MIB = 1024
_BYTES_PER_MIB = 1024 * 1024
_CGROUP_MEMORY = Path("/sys/fs/cgroup")
_HOST_MEMORY = Path("/proc/meminfo")
_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
_GPU_UUID_PATTERN = r"^GPU-[a-fA-F0-9-]+$"

CPU = "cpu"
CUDA = "cuda"
Device = Literal["cpu", "cuda"]
MiB = Annotated[int, Field(strict=True, ge=0)]
PositiveMiB = Annotated[int, Field(strict=True, gt=0)]
ModelID = Annotated[str, Field(pattern=_ID_PATTERN)]
GPUUUID = Annotated[str, Field(pattern=_GPU_UUID_PATTERN)]
SERIAL_EXECUTORS = frozenset({"chatterbox", "qwen3_tts"})
_CPU_ONLY = frozenset({"vosk", "tinyasr", "piper", "leokani", "sanotts", "outetts"})
_CUDA_ONLY = SERIAL_EXECUTORS | {
    "dia",
    "index_tts",
    "omnivoice",
    "vibevoice",
    "zonos3",
}


class MemoryProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resident_mib: MiB
    peak_mib: PositiveMiB

    @model_validator(mode="after")
    def validate_peak(self) -> MemoryProfile:
        if self.peak_mib < self.resident_mib:
            raise ValueError("peak_mib must be at least resident_mib")
        return self

    def committed(self, loaded: bool, slots: int) -> int:
        if not loaded and not slots:
            return 0
        return self.resident_mib + self.workspace(slots)

    def workspace(self, slots: int) -> int:
        return (self.peak_mib - self.resident_mib) * slots


class Placement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    device: Device
    concurrency: Annotated[int, Field(strict=True, ge=1, le=1024)] = 1
    ram: MemoryProfile
    vram: MemoryProfile | None = None
    auto_vram: Annotated[bool, Field(strict=True)] = False

    @model_validator(mode="after")
    def validate_vram(self) -> Placement:
        if self.device == CPU and (self.vram is not None or self.auto_vram):
            raise ValueError("CPU instances omit vram and auto_vram")
        if self.device == CUDA and (self.vram is None) != self.auto_vram:
            raise ValueError("CUDA instances require exactly one of vram or auto_vram")
        if self.auto_vram and self.concurrency != 1:
            raise ValueError("auto_vram requires concurrency 1")
        return self


class SchedulerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ram_budget_mib: PositiveMiB
    vram_budget_mib: PositiveMiB | None = None
    ram_headroom_mib: MiB = 0
    vram_headroom_mib: MiB = 0
    gpu_uuid: GPUUUID | None = None
    instances: dict[ModelID, Placement] = Field(min_length=1, max_length=_MAX_INSTANCES)

    @model_validator(mode="after")
    def validate_budgets(self) -> SchedulerConfig:
        if any(instance.auto_vram for instance in self.instances.values()):
            if not self.ram_headroom_mib:
                raise ValueError("auto_vram requires positive ram_headroom_mib")
        for name, instance in self.instances.items():
            if instance.ram.peak_mib > self.ram_budget_mib:
                raise ValueError(f"{name}: RAM peak exceeds the scheduler budget")
            if instance.device == CUDA and self.vram_budget_mib is None:
                raise ValueError(f"{name}: CUDA instances require vram_budget_mib")
            if instance.vram and (
                self.vram_budget_mib is None
                or instance.vram.peak_mib > self.vram_budget_mib
            ):
                raise ValueError(
                    f"{name}: VRAM peak exceeds or lacks a scheduler budget"
                )
        return self


def validate_placement(name: str, placement: Placement, executor: str) -> None:
    if executor in _CPU_ONLY and placement.device != CPU:
        raise ValueError(f"{name}: executor {executor!r} requires CPU")
    if executor in _CUDA_ONLY and placement.device != CUDA:
        raise ValueError(f"{name}: executor {executor!r} requires CUDA")
    if placement.auto_vram and executor in {"index_tts", "zonos3", "parakeet_cpp"}:
        raise ValueError(
            f"{name}: executor {executor!r} requires a measured VRAM profile"
        )
    if executor in SERIAL_EXECUTORS and placement.concurrency != 1:
        raise ValueError(f"{name}: executor {executor!r} requires concurrency 1")


@dataclass(frozen=True)
class Allocation:
    name: str
    placement: Placement
    loaded: bool
    slots: int
    idle_seconds: float | None

    @property
    def evictable(self) -> bool:
        return self.loaded and not self.slots and self.idle_seconds is not None


@dataclass(frozen=True)
class Memory:
    ram: int
    vram: int

    def __add__(self, other: Memory) -> Memory:
        return Memory(self.ram + other.ram, self.vram + other.vram)


def committed(allocation: Allocation, additional: int = 0) -> Memory:
    placement = allocation.placement
    slots = allocation.slots + additional
    return Memory(
        placement.ram.committed(allocation.loaded, slots),
        placement.vram.committed(allocation.loaded, slots) if placement.vram else 0,
    )


def observed_reservation(allocation: Allocation, additional: int = 0) -> Memory:
    # Live free memory already reflects idle resident workers. Outstanding
    # workspace may allocate after the sample, so keep its full reservation.
    total = committed(allocation, additional)
    if not allocation.loaded:
        return total
    placement = allocation.placement
    return Memory(
        total.ram - placement.ram.resident_mib,
        total.vram - (placement.vram.resident_mib if placement.vram else 0),
    )


def shortage(
    target: Allocation,
    allocations: list[Allocation],
    limits: Memory,
    available: Memory,
) -> Memory:
    required = Memory(0, 0)
    pending = Memory(0, 0)
    for allocation in allocations:
        additional = int(allocation.name == target.name)
        required += committed(allocation, additional)
        pending += observed_reservation(allocation, additional)
    ram = max(0, required.ram - limits.ram, pending.ram - available.ram)
    vram = max(0, required.vram - limits.vram, pending.vram - available.vram)
    return Memory(ram, vram if target.placement.device == CUDA else 0)


def eviction_plan(
    target: Allocation,
    allocations: list[Allocation],
    limits: Memory,
    available: Memory,
) -> list[str] | None:
    remaining = list(allocations)
    missing = shortage(target, remaining, limits, available)
    candidates = sorted(allocations, key=lambda item: -(item.idle_seconds or 0))
    plan: list[str] = []
    for item in candidates:
        if not (missing.ram or missing.vram):
            return plan
        if item.name == target.name or not item.evictable:
            continue
        if not missing.ram and not item.placement.vram:
            continue
        remaining.remove(item)
        available += committed(item)
        plan.append(item.name)
        missing = shortage(target, remaining, limits, available)
    return None if missing.ram or missing.vram else plan


def hard_ram_limit_mib() -> int | None:
    try:
        raw = (_CGROUP_MEMORY / "memory.max").read_text().strip()
        return None if raw == "max" else int(raw) // _BYTES_PER_MIB
    except (OSError, ValueError):
        log.debug("cgroup v2 hard RAM limit unavailable", exc_info=True)
        return None


def ram_available_mib() -> int | None:
    try:
        available = next(
            int(line.split()[1]) // _KIB_PER_MIB
            for line in _HOST_MEMORY.read_text().splitlines()
            if line.startswith("MemAvailable:")
        )
        limit = _CGROUP_MEMORY / "memory.max"
        if limit.exists() and (raw_limit := limit.read_text().strip()) != "max":
            used = int((_CGROUP_MEMORY / "memory.current").read_text())
            available = min(available, (int(raw_limit) - used) // _BYTES_PER_MIB)
        return max(0, available)
    except (OSError, StopIteration, ValueError, IndexError):
        log.warning("RAM telemetry unavailable", exc_info=True)
        return None


def worker_rss_mib(pid: int | None) -> int | None:
    if pid is None:
        return None
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) // _KIB_PER_MIB
    except (OSError, ValueError, IndexError):
        log.debug("worker RSS unavailable", extra={"pid": pid}, exc_info=True)
    return None
