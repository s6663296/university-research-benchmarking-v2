def test_nav_has_manual_after_settings(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.text.index('href="/settings"') < r.text.index('href="/manual"')


def test_manual_page_embeds_pdf(client):
    r = client.get("/manual")
    assert r.status_code == 200
    assert "/static/manual.pdf" in r.text


def test_manual_pdf_is_served(client):
    r = client.get("/static/manual.pdf")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF")
