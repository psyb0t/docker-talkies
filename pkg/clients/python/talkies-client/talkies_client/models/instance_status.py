from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.gpu_status import GPUStatus
    from ..models.memory_status import MemoryStatus
    from ..models.model_status import ModelStatus


T = TypeVar("T", bound="InstanceStatus")


@_attrs_define
class InstanceStatus:
    """
    Attributes:
        replica_id (str):
        reachable (bool):
        device (Union[None, Unset, str]):
        models (Union[Unset, list['ModelStatus']]):
        gpus (Union[Unset, list['GPUStatus']]):
        scheduler_gpu_uuid (Union[None, Unset, str]):
        ram (Union[Unset, MemoryStatus]):
        vram (Union[Unset, MemoryStatus]):
    """

    replica_id: str
    reachable: bool
    device: Union[None, Unset, str] = UNSET
    models: Union[Unset, list["ModelStatus"]] = UNSET
    gpus: Union[Unset, list["GPUStatus"]] = UNSET
    scheduler_gpu_uuid: Union[None, Unset, str] = UNSET
    ram: Union[Unset, "MemoryStatus"] = UNSET
    vram: Union[Unset, "MemoryStatus"] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        replica_id = self.replica_id

        reachable = self.reachable

        device: Union[None, Unset, str]
        if isinstance(self.device, Unset):
            device = UNSET
        else:
            device = self.device

        models: Union[Unset, list[dict[str, Any]]] = UNSET
        if not isinstance(self.models, Unset):
            models = []
            for models_item_data in self.models:
                models_item = models_item_data.to_dict()
                models.append(models_item)

        gpus: Union[Unset, list[dict[str, Any]]] = UNSET
        if not isinstance(self.gpus, Unset):
            gpus = []
            for gpus_item_data in self.gpus:
                gpus_item = gpus_item_data.to_dict()
                gpus.append(gpus_item)

        scheduler_gpu_uuid: Union[None, Unset, str]
        if isinstance(self.scheduler_gpu_uuid, Unset):
            scheduler_gpu_uuid = UNSET
        else:
            scheduler_gpu_uuid = self.scheduler_gpu_uuid

        ram: Union[Unset, dict[str, Any]] = UNSET
        if not isinstance(self.ram, Unset):
            ram = self.ram.to_dict()

        vram: Union[Unset, dict[str, Any]] = UNSET
        if not isinstance(self.vram, Unset):
            vram = self.vram.to_dict()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "replica_id": replica_id,
                "reachable": reachable,
            }
        )
        if device is not UNSET:
            field_dict["device"] = device
        if models is not UNSET:
            field_dict["models"] = models
        if gpus is not UNSET:
            field_dict["gpus"] = gpus
        if scheduler_gpu_uuid is not UNSET:
            field_dict["scheduler_gpu_uuid"] = scheduler_gpu_uuid
        if ram is not UNSET:
            field_dict["ram"] = ram
        if vram is not UNSET:
            field_dict["vram"] = vram

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.gpu_status import GPUStatus
        from ..models.memory_status import MemoryStatus
        from ..models.model_status import ModelStatus

        d = dict(src_dict)
        replica_id = d.pop("replica_id")

        reachable = d.pop("reachable")

        def _parse_device(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        device = _parse_device(d.pop("device", UNSET))

        models = []
        _models = d.pop("models", UNSET)
        for models_item_data in _models or []:
            models_item = ModelStatus.from_dict(models_item_data)

            models.append(models_item)

        gpus = []
        _gpus = d.pop("gpus", UNSET)
        for gpus_item_data in _gpus or []:
            gpus_item = GPUStatus.from_dict(gpus_item_data)

            gpus.append(gpus_item)

        def _parse_scheduler_gpu_uuid(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        scheduler_gpu_uuid = _parse_scheduler_gpu_uuid(d.pop("scheduler_gpu_uuid", UNSET))

        _ram = d.pop("ram", UNSET)
        ram: Union[Unset, MemoryStatus]
        if isinstance(_ram, Unset):
            ram = UNSET
        else:
            ram = MemoryStatus.from_dict(_ram)

        _vram = d.pop("vram", UNSET)
        vram: Union[Unset, MemoryStatus]
        if isinstance(_vram, Unset):
            vram = UNSET
        else:
            vram = MemoryStatus.from_dict(_vram)

        instance_status = cls(
            replica_id=replica_id,
            reachable=reachable,
            device=device,
            models=models,
            gpus=gpus,
            scheduler_gpu_uuid=scheduler_gpu_uuid,
            ram=ram,
            vram=vram,
        )

        instance_status.additional_properties = d
        return instance_status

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
