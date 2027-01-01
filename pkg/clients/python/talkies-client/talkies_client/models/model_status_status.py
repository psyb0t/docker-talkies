from enum import Enum


class ModelStatusStatus(str, Enum):
    IDLE = "idle"
    LOADING = "loading"
    RESERVED = "reserved"
    RUNNING = "running"

    def __str__(self) -> str:
        return str(self.value)
