from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.model_status_status import ModelStatusStatus
from ..types import UNSET, Unset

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
        model_slug (Union[None, Unset, str]):
        gpu_uuid (Union[None, Unset, str]):
        worker_rss_mib (Union[None, Unset, int]):
        ram_resident_estimate_mib (Union[None, Unset, int]):
        vram_resident_estimate_mib (Union[None, Unset, int]):
        ram_committed_mib (Union[None, Unset, int]):
        vram_committed_mib (Union[None, Unset, int]):
        auto_vram (Union[Unset, bool]):  Default: False.
        evictable (Union[Unset, bool]):  Default: False.
        idle_token (Union[None, Unset, str]):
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
    model_slug: Union[None, Unset, str] = UNSET
    gpu_uuid: Union[None, Unset, str] = UNSET
    worker_rss_mib: Union[None, Unset, int] = UNSET
    ram_resident_estimate_mib: Union[None, Unset, int] = UNSET
    vram_resident_estimate_mib: Union[None, Unset, int] = UNSET
    ram_committed_mib: Union[None, Unset, int] = UNSET
    vram_committed_mib: Union[None, Unset, int] = UNSET
    auto_vram: Union[Unset, bool] = False
    evictable: Union[Unset, bool] = False
    idle_token: Union[None, Unset, str] = UNSET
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

        model_slug: Union[None, Unset, str]
        if isinstance(self.model_slug, Unset):
            model_slug = UNSET
        else:
            model_slug = self.model_slug

        gpu_uuid: Union[None, Unset, str]
        if isinstance(self.gpu_uuid, Unset):
            gpu_uuid = UNSET
        else:
            gpu_uuid = self.gpu_uuid

        worker_rss_mib: Union[None, Unset, int]
        if isinstance(self.worker_rss_mib, Unset):
            worker_rss_mib = UNSET
        else:
            worker_rss_mib = self.worker_rss_mib

        ram_resident_estimate_mib: Union[None, Unset, int]
        if isinstance(self.ram_resident_estimate_mib, Unset):
            ram_resident_estimate_mib = UNSET
        else:
            ram_resident_estimate_mib = self.ram_resident_estimate_mib

        vram_resident_estimate_mib: Union[None, Unset, int]
        if isinstance(self.vram_resident_estimate_mib, Unset):
            vram_resident_estimate_mib = UNSET
        else:
            vram_resident_estimate_mib = self.vram_resident_estimate_mib

        ram_committed_mib: Union[None, Unset, int]
        if isinstance(self.ram_committed_mib, Unset):
            ram_committed_mib = UNSET
        else:
            ram_committed_mib = self.ram_committed_mib

        vram_committed_mib: Union[None, Unset, int]
        if isinstance(self.vram_committed_mib, Unset):
            vram_committed_mib = UNSET
        else:
            vram_committed_mib = self.vram_committed_mib

        auto_vram = self.auto_vram

        evictable = self.evictable

        idle_token: Union[None, Unset, str]
        if isinstance(self.idle_token, Unset):
            idle_token = UNSET
        else:
            idle_token = self.idle_token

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
        if model_slug is not UNSET:
            field_dict["model_slug"] = model_slug
        if gpu_uuid is not UNSET:
            field_dict["gpu_uuid"] = gpu_uuid
        if worker_rss_mib is not UNSET:
            field_dict["worker_rss_mib"] = worker_rss_mib
        if ram_resident_estimate_mib is not UNSET:
            field_dict["ram_resident_estimate_mib"] = ram_resident_estimate_mib
        if vram_resident_estimate_mib is not UNSET:
            field_dict["vram_resident_estimate_mib"] = vram_resident_estimate_mib
        if ram_committed_mib is not UNSET:
            field_dict["ram_committed_mib"] = ram_committed_mib
        if vram_committed_mib is not UNSET:
            field_dict["vram_committed_mib"] = vram_committed_mib
        if auto_vram is not UNSET:
            field_dict["auto_vram"] = auto_vram
        if evictable is not UNSET:
            field_dict["evictable"] = evictable
        if idle_token is not UNSET:
            field_dict["idle_token"] = idle_token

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

        def _parse_model_slug(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        model_slug = _parse_model_slug(d.pop("model_slug", UNSET))

        def _parse_gpu_uuid(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        gpu_uuid = _parse_gpu_uuid(d.pop("gpu_uuid", UNSET))

        def _parse_worker_rss_mib(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        worker_rss_mib = _parse_worker_rss_mib(d.pop("worker_rss_mib", UNSET))

        def _parse_ram_resident_estimate_mib(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        ram_resident_estimate_mib = _parse_ram_resident_estimate_mib(d.pop("ram_resident_estimate_mib", UNSET))

        def _parse_vram_resident_estimate_mib(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        vram_resident_estimate_mib = _parse_vram_resident_estimate_mib(d.pop("vram_resident_estimate_mib", UNSET))

        def _parse_ram_committed_mib(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        ram_committed_mib = _parse_ram_committed_mib(d.pop("ram_committed_mib", UNSET))

        def _parse_vram_committed_mib(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        vram_committed_mib = _parse_vram_committed_mib(d.pop("vram_committed_mib", UNSET))

        auto_vram = d.pop("auto_vram", UNSET)

        evictable = d.pop("evictable", UNSET)

        def _parse_idle_token(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        idle_token = _parse_idle_token(d.pop("idle_token", UNSET))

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
            model_slug=model_slug,
            gpu_uuid=gpu_uuid,
            worker_rss_mib=worker_rss_mib,
            ram_resident_estimate_mib=ram_resident_estimate_mib,
            vram_resident_estimate_mib=vram_resident_estimate_mib,
            ram_committed_mib=ram_committed_mib,
            vram_committed_mib=vram_committed_mib,
            auto_vram=auto_vram,
            evictable=evictable,
            idle_token=idle_token,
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
