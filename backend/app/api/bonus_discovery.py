"""Authenticated, read-only discovery through MCP."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.agent.errors import McpAuthError, McpClientError
from app.agent.mcp_client import McpToolClient
from app.core.auth import extract_bearer_token
from app.core.exceptions import AppError
from app.schemas.search import SearchInput, SearchResult
from app.services.bonus_language import discovery_query
from app.services.meal_period import meal_period

router = APIRouter(tags=["bonus discovery"])


class DiscoveryResponse(BaseModel):
    period: str | None
    search: SearchResult


class DiscoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    craving: str | None = Field(default=None, min_length=1, max_length=200)


@router.post("/api/discovery")
async def discover(
    request: Request,
    response: Response,
    body: DiscoveryRequest,
    authorization: Annotated[str | None, Header()] = None,
) -> DiscoveryResponse:
    token = extract_bearer_token(authorization)
    response.headers["Cache-Control"] = "no-store"
    period = None
    if body.craving is None:
        period, terms = meal_period(datetime.now(UTC))
        searches = [SearchInput(query=term, open_only=True, limit=4) for term in terms]
    else:
        search = discovery_query(body.craving)
        if search is None:
            raise AppError(
                status_code=422,
                code="DISCOVERY_PHRASE_UNSUPPORTED",
                message="Try an example search or use chat for other requests.",
            )
        searches = [search]
    try:
        async with McpToolClient(bearer_token=token, asgi_app=request.app) as client:
            for filters in searches:
                result = await client.call_tool(
                    "search_restaurants", filters.model_dump(mode="json", exclude_none=True)
                )
                if not result.ok:
                    raise AppError(
                        status_code=503,
                        code="DISCOVERY_UNAVAILABLE",
                        message="Discovery is temporarily unavailable.",
                    )
                matches = SearchResult.model_validate(result.server_data or result.data)
                if matches.restaurants:
                    break
    except McpAuthError:
        raise AppError(
            status_code=401,
            code="UNAUTHENTICATED",
            message="Please sign in again.",
        ) from None
    except McpClientError:
        raise AppError(
            status_code=503,
            code="DISCOVERY_UNAVAILABLE",
            message="Discovery is temporarily unavailable.",
        ) from None
    return DiscoveryResponse(period=period, search=matches)
