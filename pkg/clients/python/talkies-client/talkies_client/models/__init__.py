"""Contains all the data models used in inputs/outputs"""

from .body_transcribe_v1_audio_transcriptions_post import BodyTranscribeV1AudioTranscriptionsPost
from .files_list_v1_files_get_response_files_list_v1_files_get import FilesListV1FilesGetResponseFilesListV1FilesGet
from .files_put_v1_files_path_put_response_201 import FilesPutV1FilesPathPutResponse201
from .gpu_status import GPUStatus
from .healthz_healthz_get_response_healthz_healthz_get import HealthzHealthzGetResponseHealthzHealthzGet
from .http_validation_error import HTTPValidationError
from .instance_status import InstanceStatus
from .list_models_v1_models_get_response_list_models_v1_models_get import (
    ListModelsV1ModelsGetResponseListModelsV1ModelsGet,
)
from .list_voices_v1_audio_voices_get_response_list_voices_v1_audio_voices_get import (
    ListVoicesV1AudioVoicesGetResponseListVoicesV1AudioVoicesGet,
)
from .memory_status import MemoryStatus
from .model_status import ModelStatus
from .model_status_status import ModelStatusStatus
from .process_status import ProcessStatus
from .speech_config import SpeechConfig
from .speech_config_extra import SpeechConfigExtra
from .speech_config_v1_audio_speech_config_model_id_get_response_speech_config_v1_audio_speech_config_model_id_get import (
    SpeechConfigV1AudioSpeechConfigModelIdGetResponseSpeechConfigV1AudioSpeechConfigModelIdGet,
)
from .speech_request import SpeechRequest
from .speech_request_voice_controls_type_0 import SpeechRequestVoiceControlsType0
from .unload_all_unload_post_response_unload_all_unload_post import UnloadAllUnloadPostResponseUnloadAllUnloadPost
from .unload_result import UnloadResult
from .validation_error import ValidationError
from .validation_error_context import ValidationErrorContext

__all__ = (
    "BodyTranscribeV1AudioTranscriptionsPost",
    "FilesListV1FilesGetResponseFilesListV1FilesGet",
    "FilesPutV1FilesPathPutResponse201",
    "GPUStatus",
    "HealthzHealthzGetResponseHealthzHealthzGet",
    "HTTPValidationError",
    "InstanceStatus",
    "ListModelsV1ModelsGetResponseListModelsV1ModelsGet",
    "ListVoicesV1AudioVoicesGetResponseListVoicesV1AudioVoicesGet",
    "MemoryStatus",
    "ModelStatus",
    "ModelStatusStatus",
    "ProcessStatus",
    "SpeechConfig",
    "SpeechConfigExtra",
    "SpeechConfigV1AudioSpeechConfigModelIdGetResponseSpeechConfigV1AudioSpeechConfigModelIdGet",
    "SpeechRequest",
    "SpeechRequestVoiceControlsType0",
    "UnloadAllUnloadPostResponseUnloadAllUnloadPost",
    "UnloadResult",
    "ValidationError",
    "ValidationErrorContext",
)
