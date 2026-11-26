import os

os.environ.setdefault('DATABASE_URL', 'sqlite://')
os.environ.setdefault('REDIS_URL', 'redis://localhost:6379/15')
os.environ.setdefault('JWT_SECRET', 'test-secret')
os.environ.setdefault('SEED_DEMO', 'true')

import fakeredis
import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

import core.db as db
import core.queueing as queueing

engine = create_engine(
    'sqlite://',
    connect_args={'check_same_thread': False},
    poolclass=StaticPool,
)
db.engine = engine


@pytest.fixture(autouse=True)
def isolated_db():
    db.metadata.drop_all(engine)
    db.metadata.create_all(engine)
    yield
    db.metadata.drop_all(engine)


@pytest.fixture(autouse=True)
def fake_broker(monkeypatch):
    server = fakeredis.FakeRedis(decode_responses=True)
    import core.worker as worker
    monkeypatch.setattr(queueing, 'broker', server)
    monkeypatch.setattr(worker, 'broker', server)
    yield server
    server.flushall()


@pytest.fixture
def seeded():
    from scripts.seed_demo import seed
    return seed()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from core.app import app
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def auth(client):
    def login(role):
        response = client.post('/auth/login', json={
            'email': f'{role}@demo.test', 'password': 'DemoC0de!2026'})
        assert response.status_code == 200, response.text
        token = response.json()['token']
        client.headers.update({'Authorization': f'Bearer {token}'})
        return token
    return login
