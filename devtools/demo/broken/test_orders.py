def test_create(client, payload):
    assert client.post("/orders/", payload, format="json").status_code == 201
