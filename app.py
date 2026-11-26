from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

ODATA_URL = os.getenv(
    "ODATA_URL",
    "http://192.168.56.101/laba/odata/standard.odata",
).rstrip("/")
ODATA_USERNAME = os.getenv("ODATA_USERNAME", "")
ODATA_PASSWORD = os.getenv("ODATA_PASSWORD", "")
CATALOG = "Catalog_стд_Номенклатура"
MAX_NAME_LENGTH = 100

app = FastAPI(title="Лабораторная №6  CRUD номенклатуры через OData")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "templates")


@dataclass
class ODataError(Exception):
    message: str
    status_code: int = 502


def get_auth() -> httpx.BasicAuth | None:
    if not ODATA_USERNAME:
        return None
    return httpx.BasicAuth(ODATA_USERNAME, ODATA_PASSWORD)


def item_resource(item_id: UUID) -> str:
    return f"{CATALOG}(guid'{item_id}')"


def validate_name(name: str) -> str:
    value = name.strip()
    if not value:
        raise ValueError("Наименование товара обязательно для заполнения.")
    if len(value) > MAX_NAME_LENGTH:
        raise ValueError(
            f"Наименование не должно превышать {MAX_NAME_LENGTH} символов."
        )
    return value


def parse_odata_json(response: httpx.Response) -> dict[str, Any] | list[Any]:
    if response.status_code == 204 or not response.content:
        return {}
    try:
        result = response.json()
    except ValueError as exc:
        raise ODataError("1С вернула ответ, который не является JSON.") from exc
    if not isinstance(result, (dict, list)):
        raise ODataError("Неожиданный формат JSON-ответа 1С.")
    return result


def unwrap_item(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ODataError("1С вернула некорректные данные элемента.")
    if isinstance(value.get("d"), dict):
        value = value["d"]
    return value


async def odata_request(
    method: str,
    resource: str,
    *,
    body: dict[str, Any] | None = None,
    query: dict[str, str] | None = None,
) -> dict[str, Any] | list[Any]:
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    params = {"$format": "json"}
    if query:
        params.update(query)

    try:
        async with httpx.AsyncClient(
            auth=get_auth(), timeout=15.0, trust_env=False
        ) as client:
            response = await client.request(
                method,
                f"{ODATA_URL}/{resource}",
                params=params,
                json=body,
                headers=headers,
            )
    except (httpx.TimeoutException, httpx.NetworkError) as exc:
        raise ODataError(
            "Не удалось подключиться к 1С."
        ) from exc
    except httpx.HTTPError as exc:
        raise ODataError("Ошибка HTTP-соединения с 1С.") from exc

    if response.is_error:
        messages = {
            400: "1С отклонила запрос: некорректные данные или формат.",
            401: "1С требует авторизацию. Укажи учётные данные в файле .env.",
            403: "Недостаточно прав пользователя 1С для операции.",
            404: "Элемент не найден в справочнике 1С.",
            409: "Конфликт при изменении данных в 1С.",
            412: "Товар уже изменён другим сеансом. Открой его повторно.",
        }
        message = messages.get(
            response.status_code,
            f"1С вернула ошибку HTTP {response.status_code}.",
        )
        raise ODataError(message, response.status_code)
    return parse_odata_json(response)


async def read_items() -> list[dict[str, Any]]:
    result = await odata_request("GET", CATALOG)
    if isinstance(result, list):
        rows = result
    elif isinstance(result, dict):
        if isinstance(result.get("value"), list):
            rows = result["value"]
        elif isinstance(result.get("d"), dict):
            rows = result["d"].get("results", [])
        else:
            raise ODataError("Ответ 1С не содержит список value.")
    else:
        raise ODataError("Некорректный ответ 1С.")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ODataError("Некорректный список товаров от 1С.")
    return rows


async def read_item(item_id: UUID) -> dict[str, Any]:
    result = await odata_request("GET", item_resource(item_id))
    return unwrap_item(result)


def form_response(
    request: Request,
    *,
    title: str,
    action: str,
    button: str,
    name: str = "",
    error: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="form.html",
        context={
            "title": title,
            "action": action,
            "button": button,
            "name": name,
            "error": error,
            "max_name_length": MAX_NAME_LENGTH,
        },
        status_code=status_code,
    )


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, result: str = "") -> HTMLResponse:
    error = ""
    items: list[dict[str, Any]] = []
    try:
        items = await read_items()
    except ODataError as exc:
        error = exc.message

    messages = {
        "created": "Товар создан в 1С.",
        "updated": "Изменения сохранены в 1С.",
        "deleted": "Товар удалён из 1С.",
    }
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "items": items,
            "error": error,
            "message": messages.get(result, ""),
            "odata_url": ODATA_URL,
        },
    )


@app.get("/items/new", response_class=HTMLResponse)
async def new_item(request: Request) -> HTMLResponse:
    return form_response(
        request, title="Создать товар", action="/items", button="Создать"
    )


@app.post("/items", response_class=HTMLResponse)
async def create_item(request: Request, name: str = Form("")):
    try:
        cleaned_name = validate_name(name)
    except ValueError as exc:
        return form_response(
            request,
            title="Создать товар",
            action="/items",
            button="Создать",
            name=name,
            error=str(exc),
            status_code=422,
        )
    try:
        await odata_request("POST", CATALOG, body={"Description": cleaned_name})
    except ODataError as exc:
        return form_response(
            request,
            title="Создать товар",
            action="/items",
            button="Создать",
            name=cleaned_name,
            error=exc.message,
            status_code=502,
        )
    return RedirectResponse(url="/?result=created", status_code=303)


@app.get("/items/{item_id}/edit", response_class=HTMLResponse)
async def edit_item(request: Request, item_id: UUID) -> HTMLResponse:
    try:
        item = await read_item(item_id)
    except ODataError as exc:
        return form_response(
            request,
            title="Изменить товар",
            action=f"/items/{item_id}/edit",
            button="Сохранить",
            error=exc.message,
            status_code=502,
        )
    return templates.TemplateResponse(
        request=request,
        name="form.html",
        context={
            "title": "Изменить товар",
            "action": f"/items/{item_id}/edit",
            "button": "Сохранить",
            "name": item.get("Description", ""),
            "version": item.get("DataVersion", ""),
            "error": "",
            "max_name_length": MAX_NAME_LENGTH,
        },
    )


@app.post("/items/{item_id}/edit", response_class=HTMLResponse)
async def update_item(
    request: Request,
    item_id: UUID,
    name: str = Form(""),
    version: str = Form(""),
):
    action = f"/items/{item_id}/edit"
    try:
        cleaned_name = validate_name(name)
    except ValueError as exc:
        return templates.TemplateResponse(
            request=request,
            name="form.html",
            context={
                "title": "Изменить товар", "action": action,
                "button": "Сохранить", "name": name,
                "version": version, "error": str(exc),
                "max_name_length": MAX_NAME_LENGTH,
            },
            status_code=422,
        )

    try:
        await odata_request(
            "PATCH",
            item_resource(item_id),
            body={"Description": cleaned_name},
            version=version,
        )
    except ODataError as exc:
        return templates.TemplateResponse(
            request=request,
            name="form.html",
            context={
                "title": "Изменить товар", "action": action,
                "button": "Сохранить", "name": cleaned_name,
                "version": version, "error": exc.message,
                "max_name_length": MAX_NAME_LENGTH,
            },
            status_code=502,
        )
    return RedirectResponse(url="/?result=updated", status_code=303)


@app.post("/items/{item_id}/delete")
async def delete_item(request: Request, item_id: UUID, version: str = Form("")):
    try:
        await odata_request("DELETE", item_resource(item_id), version=version)
    except ODataError as exc:
        items: list[dict[str, Any]] = []
        try:
            items = await read_items()
        except ODataError:
            pass
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={"items": items, "error": exc.message, "message": "", "odata_url": ODATA_URL},
            status_code=502,
        )
    return RedirectResponse(url="/?result=deleted", status_code=303)
