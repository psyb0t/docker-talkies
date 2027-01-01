from http import HTTPStatus
from typing import Any, Optional, Union

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.http_validation_error import HTTPValidationError
from ...types import UNSET, Response, Unset


def _get_kwargs(
    model_id: str,
    *,
    replica_id: Union[None, Unset, str] = UNSET,
    idle_token: Union[None, Unset, str] = UNSET,
) -> dict[str, Any]:
    params: dict[str, Any] = {}

    json_replica_id: Union[None, Unset, str]
    if isinstance(replica_id, Unset):
        json_replica_id = UNSET
    else:
        json_replica_id = replica_id
    params["replica_id"] = json_replica_id

    json_idle_token: Union[None, Unset, str]
    if isinstance(idle_token, Unset):
        json_idle_token = UNSET
    else:
        json_idle_token = idle_token
    params["idle_token"] = json_idle_token

    params = {k: v for k, v in params.items() if v is not UNSET and v is not None}

    _kwargs: dict[str, Any] = {
        "method": "delete",
        "url": f"/api/ps/{model_id}",
        "params": params,
    }

    return _kwargs


def _parse_response(
    *, client: Union[AuthenticatedClient, Client], response: httpx.Response
) -> Optional[Union[Any, HTTPValidationError]]:
    if response.status_code == 200:
        response_200 = response.json()
        return response_200
    if response.status_code == 422:
        response_422 = HTTPValidationError.from_dict(response.json())

        return response_422
    if client.raise_on_unexpected_status:
        raise errors.UnexpectedStatus(response.status_code, response.content)
    else:
        return None


def _build_response(
    *, client: Union[AuthenticatedClient, Client], response: httpx.Response
) -> Response[Union[Any, HTTPValidationError]]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    model_id: str,
    *,
    client: Union[AuthenticatedClient, Client],
    replica_id: Union[None, Unset, str] = UNSET,
    idle_token: Union[None, Unset, str] = UNSET,
) -> Response[Union[Any, HTTPValidationError]]:
    """Unload a model

     Release the loaded model with the given ID. A model with active inference requests cannot be
    unloaded. Pass the idle_token from GET /api/ps to reject a stale eviction decision.

    Args:
        model_id (str):
        replica_id (Union[None, Unset, str]):
        idle_token (Union[None, Unset, str]):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Union[Any, HTTPValidationError]]
    """

    kwargs = _get_kwargs(
        model_id=model_id,
        replica_id=replica_id,
        idle_token=idle_token,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    model_id: str,
    *,
    client: Union[AuthenticatedClient, Client],
    replica_id: Union[None, Unset, str] = UNSET,
    idle_token: Union[None, Unset, str] = UNSET,
) -> Optional[Union[Any, HTTPValidationError]]:
    """Unload a model

     Release the loaded model with the given ID. A model with active inference requests cannot be
    unloaded. Pass the idle_token from GET /api/ps to reject a stale eviction decision.

    Args:
        model_id (str):
        replica_id (Union[None, Unset, str]):
        idle_token (Union[None, Unset, str]):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Union[Any, HTTPValidationError]
    """

    return sync_detailed(
        model_id=model_id,
        client=client,
        replica_id=replica_id,
        idle_token=idle_token,
    ).parsed


async def asyncio_detailed(
    model_id: str,
    *,
    client: Union[AuthenticatedClient, Client],
    replica_id: Union[None, Unset, str] = UNSET,
    idle_token: Union[None, Unset, str] = UNSET,
) -> Response[Union[Any, HTTPValidationError]]:
    """Unload a model

     Release the loaded model with the given ID. A model with active inference requests cannot be
    unloaded. Pass the idle_token from GET /api/ps to reject a stale eviction decision.

    Args:
        model_id (str):
        replica_id (Union[None, Unset, str]):
        idle_token (Union[None, Unset, str]):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Union[Any, HTTPValidationError]]
    """

    kwargs = _get_kwargs(
        model_id=model_id,
        replica_id=replica_id,
        idle_token=idle_token,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    model_id: str,
    *,
    client: Union[AuthenticatedClient, Client],
    replica_id: Union[None, Unset, str] = UNSET,
    idle_token: Union[None, Unset, str] = UNSET,
) -> Optional[Union[Any, HTTPValidationError]]:
    """Unload a model

     Release the loaded model with the given ID. A model with active inference requests cannot be
    unloaded. Pass the idle_token from GET /api/ps to reject a stale eviction decision.

    Args:
        model_id (str):
        replica_id (Union[None, Unset, str]):
        idle_token (Union[None, Unset, str]):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Union[Any, HTTPValidationError]
    """

    return (
        await asyncio_detailed(
            model_id=model_id,
            client=client,
            replica_id=replica_id,
            idle_token=idle_token,
        )
    ).parsed
