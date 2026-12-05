def test_ui_index_served_at_app(client):
    r = client.get("/app/")
    assert r.status_code == 200, r.text[:300]
    assert "Pipeline" in r.text
    assert "/app/app.js" in r.text
    assert "/app/styles.css" in r.text


def test_ui_assets_served(client):
    css = client.get("/app/styles.css")
    assert css.status_code == 200
    assert ".aurora" in css.text

    js = client.get("/app/app.js")
    assert js.status_code == 200
    assert "lead-scores" in js.text
    assert "bookings/availability" in js.text
