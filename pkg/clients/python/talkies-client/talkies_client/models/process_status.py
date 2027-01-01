from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal, TypeVar, Union, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.instance_status import InstanceStatus
    from ..models.model_status import ModelStatus


T = TypeVar("T", bound="ProcessStatus")


@_attrs_define
class ProcessStatus:
    """
    Attributes:
        models (list['ModelStatus']):
        instances (list['InstanceStatus']):
        resource_contract_version (Union[Literal[1], Unset]):  Default: 1.
    """

    models: list["ModelStatus"]
    instances: list["InstanceStatus"]
    resource_contract_version: Union[Literal[1], Unset] = 1
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        models = []
        for models_item_data in self.models:
            models_item = models_item_data.to_dict()
            models.append(models_item)

        instances = []
        for instances_item_data in self.instances:
            instances_item = instances_item_data.to_dict()
            instances.append(instances_item)

        resource_contract_version = self.resource_contract_version

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "models": models,
                "instances": instances,
            }
        )
        if resource_contract_version is not UNSET:
            field_dict["resource_contract_version"] = resource_contract_version

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.instance_status import InstanceStatus
        from ..models.model_status import ModelStatus

        d = dict(src_dict)
        models = []
        _models = d.pop("models")
        for models_item_data in _models:
            models_item = ModelStatus.from_dict(models_item_data)

            models.append(models_item)

        instances = []
        _instances = d.pop("instances")
        for instances_item_data in _instances:
            instances_item = InstanceStatus.from_dict(instances_item_data)

            instances.append(instances_item)

        resource_contract_version = cast(Union[Literal[1], Unset], d.pop("resource_contract_version", UNSET))
        if resource_contract_version != 1 and not isinstance(resource_contract_version, Unset):
            raise ValueError(f"resource_contract_version must match const 1, got '{resource_contract_version}'")

        process_status = cls(
            models=models,
            instances=instances,
            resource_contract_version=resource_contract_version,
        )

        process_status.additional_properties = d
        return process_status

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
