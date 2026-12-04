import httpx
import pytest
from fastapi import FastAPI

from app import db
from app.deps import current_user
from app.routers import auth
from app.security import verify_password


class FakePool:
    def __init__(self):
        self.inserted = None

    async def fetchrow(self, _query, email, password_hash, role):
        self.inserted = (email, password_hash, role)
        return {"id": "new-user-id", "email": email, "role": role}


@pytest.mark.asyncio
async def test_admin_can_create_second_admin_without_returning_password(monkeypatch):
    pool = FakePool()
    monkeypatch.setattr(db, "pool", lambda: pool)

    app = FastAPI()
    app.include_router(auth.router)
    app.dependency_overrides[current_user] = lambda: {"id": "existing-admin", "role": "admin"}

    password = "x" * 32
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/auth/users",
            json={"email": "tszornel@gmail.com", "password": password, "role": "admin"},
        )

    assert response.status_code == 201
    assert response.json() == {"id": "new-user-id", "email": "tszornel@gmail.com", "role": "admin"}
    assert pool.inserted is not None
    assert pool.inserted[0] == "tszornel@gmail.com"
    assert pool.inserted[1] != password
    assert verify_password(password, pool.inserted[1])
    assert pool.inserted[2] == "admin"
    assert password not in response.text


@pytest.mark.asyncio
async def test_non_admin_cannot_create_users(monkeypatch):
    pool = FakePool()
    monkeypatch.setattr(db, "pool", lambda: pool)

    app = FastAPI()
    app.include_router(auth.router)
    app.dependency_overrides[current_user] = lambda: {"id": "regular-user", "role": "user"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/auth/users",
            json={"email": "another@example.com", "password": "x" * 32, "role": "admin"},
        )

    assert response.status_code == 403
    assert pool.inserted is None
