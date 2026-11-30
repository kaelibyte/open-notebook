from fastapi.testclient import TestClient


def test_ontology_routes_and_openapi_are_absent_by_default():
    from api.main import app

    client = TestClient(app)

    assert client.get("/api/ontology/readiness").status_code == 404
    assert client.post("/api/ontology/imports").status_code == 404
    assert not any(
        path.startswith("/api/ontology")
        for path in client.get("/openapi.json").json()["paths"]
    )


def test_ordinary_health_route_is_unchanged():
    from api.main import app

    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}
