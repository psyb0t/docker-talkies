from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="GPUStatus")


@_attrs_define
class GPUStatus:
    """
    Attributes:
        index (int):
        name (str):
        memory_used_mib (Union[None, int]):
        memory_free_mib (Union[None, int]):
        memory_total_mib (Union[None, int]):
        utilization_percent (Union[None, int]):
        uuid (Union[None, Unset, str]):
    """

    index: int
    name: str
    memory_used_mib: Union[None, int]
    memory_free_mib: Union[None, int]
    memory_total_mib: Union[None, int]
    utilization_percent: Union[None, int]
    uuid: Union[None, Unset, str] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        index = self.index

        name = self.name

        memory_used_mib: Union[None, int]
        memory_used_mib = self.memory_used_mib

        memory_free_mib: Union[None, int]
        memory_free_mib = self.memory_free_mib

        memory_total_mib: Union[None, int]
        memory_total_mib = self.memory_total_mib

        utilization_percent: Union[None, int]
        utilization_percent = self.utilization_percent

        uuid: Union[None, Unset, str]
        if isinstance(self.uuid, Unset):
            uuid = UNSET
        else:
            uuid = self.uuid

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "index": index,
                "name": name,
                "memory_used_mib": memory_used_mib,
                "memory_free_mib": memory_free_mib,
                "memory_total_mib": memory_total_mib,
                "utilization_percent": utilization_percent,
            }
        )
        if uuid is not UNSET:
            field_dict["uuid"] = uuid

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        index = d.pop("index")

        name = d.pop("name")

        def _parse_memory_used_mib(data: object) -> Union[None, int]:
            if data is None:
                return data
            return cast(Union[None, int], data)

        memory_used_mib = _parse_memory_used_mib(d.pop("memory_used_mib"))

        def _parse_memory_free_mib(data: object) -> Union[None, int]:
            if data is None:
                return data
            return cast(Union[None, int], data)

        memory_free_mib = _parse_memory_free_mib(d.pop("memory_free_mib"))

        def _parse_memory_total_mib(data: object) -> Union[None, int]:
            if data is None:
                return data
            return cast(Union[None, int], data)

        memory_total_mib = _parse_memory_total_mib(d.pop("memory_total_mib"))

        def _parse_utilization_percent(data: object) -> Union[None, int]:
            if data is None:
                return data
            return cast(Union[None, int], data)

        utilization_percent = _parse_utilization_percent(d.pop("utilization_percent"))

        def _parse_uuid(data: object) -> Union[None, Unset, str]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, str], data)

        uuid = _parse_uuid(d.pop("uuid", UNSET))

        gpu_status = cls(
            index=index,
            name=name,
            memory_used_mib=memory_used_mib,
            memory_free_mib=memory_free_mib,
            memory_total_mib=memory_total_mib,
            utilization_percent=utilization_percent,
            uuid=uuid,
        )

        gpu_status.additional_properties = d
        return gpu_status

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
