def test_create(client, payload):
    assert client.post("/orders/", payload, format="json").status_code == 201


def test_empty(client, payload):
    payload["items"] = []
    assert client.post("/orders/", payload, format="json").status_code == 400
