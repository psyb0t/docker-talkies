from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.model_status_status import ModelStatusStatus

T = TypeVar("T", bound="ModelStatus")


@_attrs_define
class ModelStatus:
    """
    Attributes:
        id (str):
        repo (str):
        replica_id (str):
        device (str):
        status (ModelStatusStatus):
        loaded (bool):
        idle_seconds (Union[None, float]):
        active_requests (int):
        active_streams (int):
        pending_reservations (int):
        max_concurrency (int):
    """

    id: str
    repo: str
    replica_id: str
    device: str
    status: ModelStatusStatus
    loaded: bool
    idle_seconds: Union[None, float]
    active_requests: int
    active_streams: int
    pending_reservations: int
    max_concurrency: int
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        id = self.id

        repo = self.repo

        replica_id = self.replica_id

        device = self.device

        status = self.status.value

        loaded = self.loaded

        idle_seconds: Union[None, float]
        idle_seconds = self.idle_seconds

        active_requests = self.active_requests

        active_streams = self.active_streams

        pending_reservations = self.pending_reservations

        max_concurrency = self.max_concurrency

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "id": id,
                "repo": repo,
                "replica_id": replica_id,
                "device": device,
                "status": status,
                "loaded": loaded,
                "idle_seconds": idle_seconds,
                "active_requests": active_requests,
                "active_streams": active_streams,
                "pending_reservations": pending_reservations,
                "max_concurrency": max_concurrency,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        id = d.pop("id")

        repo = d.pop("repo")

        replica_id = d.pop("replica_id")

        device = d.pop("device")

        status = ModelStatusStatus(d.pop("status"))

        loaded = d.pop("loaded")

        def _parse_idle_seconds(data: object) -> Union[None, float]:
            if data is None:
                return data
            return cast(Union[None, float], data)

        idle_seconds = _parse_idle_seconds(d.pop("idle_seconds"))

        active_requests = d.pop("active_requests")

        active_streams = d.pop("active_streams")

        pending_reservations = d.pop("pending_reservations")

        max_concurrency = d.pop("max_concurrency")

        model_status = cls(
            id=id,
            repo=repo,
            replica_id=replica_id,
            device=device,
            status=status,
            loaded=loaded,
            idle_seconds=idle_seconds,
            active_requests=active_requests,
            active_streams=active_streams,
            pending_reservations=pending_reservations,
            max_concurrency=max_concurrency,
        )

        model_status.additional_properties = d
        return model_status

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
