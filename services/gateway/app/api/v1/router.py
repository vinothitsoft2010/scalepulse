from fastapi import APIRouter, Depends, Request

from app.api.v1.rate_limit import enforce_rate_limit

router = APIRouter(tags=["v1"])


@router.get("/resource", dependencies=[Depends(enforce_rate_limit)])
async def get_resource(request: Request) -> dict[str, str]:
    request.state.route_template = "/api/v1/resource"
    return {"message": "ScalePulse payload", "status": "success"}
