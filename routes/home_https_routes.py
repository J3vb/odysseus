"""The https address of Odysseus for other computers at home, and its certificate."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from core.middleware import require_admin
from routes.odysseus_update_routes import require_person
from src.home_https import HomeHttps


def setup_home_https_routes(home: HomeHttps) -> APIRouter:
    router = APIRouter(prefix="/api/home-https", tags=["home-https"],
                       dependencies=[Depends(require_admin), Depends(require_person)])

    @router.post("")
    async def address(request: Request) -> dict:
        try:
            return {"url": await home.address_for(request.url.hostname)}
        except (RuntimeError, ValueError, OSError) as error:
            raise HTTPException(409, str(error)) from error

    @router.get("/certificate")
    def certificate() -> Response:
        if not home.running:
            raise HTTPException(404, "Odysseus has no safe address here")
        return Response(home.certificate.file.read_bytes(), media_type="application/x-x509-ca-cert",
                        headers={"Content-Disposition": 'attachment; filename="odysseus.crt"', "Cache-Control": "no-store"})

    return router
