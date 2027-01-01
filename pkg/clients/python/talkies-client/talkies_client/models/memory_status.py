from collections.abc import Mapping
from typing import Any, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="MemoryStatus")


@_attrs_define
class MemoryStatus:
    """
    Attributes:
        budget_mib (Union[None, Unset, int]):
        headroom_mib (Union[Unset, int]):  Default: 0.
        committed_mib (Union[None, Unset, int]):
        available_mib (Union[None, Unset, int]):
    """

    budget_mib: Union[None, Unset, int] = UNSET
    headroom_mib: Union[Unset, int] = 0
    committed_mib: Union[None, Unset, int] = UNSET
    available_mib: Union[None, Unset, int] = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        budget_mib: Union[None, Unset, int]
        if isinstance(self.budget_mib, Unset):
            budget_mib = UNSET
        else:
            budget_mib = self.budget_mib

        headroom_mib = self.headroom_mib

        committed_mib: Union[None, Unset, int]
        if isinstance(self.committed_mib, Unset):
            committed_mib = UNSET
        else:
            committed_mib = self.committed_mib

        available_mib: Union[None, Unset, int]
        if isinstance(self.available_mib, Unset):
            available_mib = UNSET
        else:
            available_mib = self.available_mib

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({})
        if budget_mib is not UNSET:
            field_dict["budget_mib"] = budget_mib
        if headroom_mib is not UNSET:
            field_dict["headroom_mib"] = headroom_mib
        if committed_mib is not UNSET:
            field_dict["committed_mib"] = committed_mib
        if available_mib is not UNSET:
            field_dict["available_mib"] = available_mib

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)

        def _parse_budget_mib(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        budget_mib = _parse_budget_mib(d.pop("budget_mib", UNSET))

        headroom_mib = d.pop("headroom_mib", UNSET)

        def _parse_committed_mib(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        committed_mib = _parse_committed_mib(d.pop("committed_mib", UNSET))

        def _parse_available_mib(data: object) -> Union[None, Unset, int]:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(Union[None, Unset, int], data)

        available_mib = _parse_available_mib(d.pop("available_mib", UNSET))

        memory_status = cls(
            budget_mib=budget_mib,
            headroom_mib=headroom_mib,
            committed_mib=committed_mib,
            available_mib=available_mib,
        )

        memory_status.additional_properties = d
        return memory_status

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
