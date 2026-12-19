from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, Union

from attrs import define as _attrs_define

from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.speech_config_extra import SpeechConfigExtra


T = TypeVar("T", bound="SpeechConfig")


@_attrs_define
class SpeechConfig:
    """
    Attributes:
        extra (Union[Unset, SpeechConfigExtra]): Settings from this model's speech configuration schema.
    """

    extra: Union[Unset, "SpeechConfigExtra"] = UNSET

    def to_dict(self) -> dict[str, Any]:
        extra: Union[Unset, dict[str, Any]] = UNSET
        if not isinstance(self.extra, Unset):
            extra = self.extra.to_dict()

        field_dict: dict[str, Any] = {}

        field_dict.update({})
        if extra is not UNSET:
            field_dict["extra"] = extra

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.speech_config_extra import SpeechConfigExtra

        d = dict(src_dict)
        _extra = d.pop("extra", UNSET)
        extra: Union[Unset, SpeechConfigExtra]
        if isinstance(_extra, Unset):
            extra = UNSET
        else:
            extra = SpeechConfigExtra.from_dict(_extra)

        speech_config = cls(
            extra=extra,
        )

        return speech_config
