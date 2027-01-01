from __future__ import annotations

from talkies.scheduler import Allocation, Memory, Placement, eviction_plan


def allocation(name, *, device="cuda", loaded=False, slots=0, idle=None):
    memory = {"resident_mib": 100, "peak_mib": 150}
    return Allocation(
        name,
        Placement(
            model=name,
            device=device,
            ram=memory,
            vram=memory if device == "cuda" else None,
        ),
        loaded,
        slots,
        idle,
    )


def test_starts_mixed_work_without_eviction():
    target = allocation("new")
    active = allocation("active", loaded=True, slots=1)
    assert (
        eviction_plan(
            target,
            [active, target],
            Memory(300, 300),
            Memory(200, 200),
        )
        == []
    )


def test_evicts_oldest_gpu_worker_when_vram_is_tight():
    target = allocation("new")
    older_cpu = allocation("cpu-old", device="cpu", loaded=True, idle=99)
    older_gpu = allocation("gpu-old", loaded=True, idle=20)
    newer_gpu = allocation("gpu-new", loaded=True, idle=5)
    assert eviction_plan(
        target,
        [older_cpu, newer_gpu, target, older_gpu],
        Memory(600, 300),
        Memory(600, 55),
    ) == ["gpu-old"]


def test_pending_work_is_never_an_eviction_candidate():
    target = allocation("new")
    pending = allocation("active", loaded=True, slots=1, idle=99)
    assert (
        eviction_plan(
            target,
            [pending, target],
            Memory(200, 200),
            Memory(200, 200),
        )
        is None
    )


def test_cpu_request_can_start_without_gpu_telemetry():
    cpu = allocation("cpu", device="cpu")
    gpu = allocation("gpu", loaded=True, slots=1)
    assert eviction_plan(cpu, [gpu, cpu], Memory(500, 300), Memory(500, 0)) == []
