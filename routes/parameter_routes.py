"""The list of parameters in Settings, Integrations. See src/parameters.py."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from core.middleware import require_admin
from routes.odysseus_update_routes import require_person
from src import parameters


class Parameter(BaseModel):
    name: str
    value: str


def setup_parameter_routes() -> APIRouter:
    # Only a person: a model that could change an address could have a key sent to another server.
    router = APIRouter(prefix="/api/parameters", tags=["parameters"], dependencies=[Depends(require_admin), Depends(require_person)])

    @router.get("")
    def get_parameters() -> list[dict]:
        return parameters.list_parameters()

    @router.post("")
    def post_parameter(parameter: Parameter) -> list[dict]:
        try:
            parameters.save_parameter(parameter.name, parameter.value)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        return parameters.list_parameters()

    @router.delete("/{name}")
    def remove_parameter(name: str) -> list[dict]:
        parameters.delete_parameter(name)
        return parameters.list_parameters()

    return router
