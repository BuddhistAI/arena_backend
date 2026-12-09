"""The backend's old documentation page is gone: the Docs page in the web app replaces it."""


def test_old_documentation_page_is_gone(client):
    assert client.get("/documentation").status_code == 404


def test_old_documentation_samples_are_gone(client):
    assert client.get("/documentation/samples/ocr challenge.json").status_code == 404
