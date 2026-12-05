"""022: rules can be reordered by dragging; the saved order is the form order."""
import json

from werkzeug.datastructures import MultiDict

import pytest

from budgeting import db
from budgeting.app import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "b.db"))
    app.config["TESTING"] = True
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "t"
    c.post("/periods", data={"start_date": "2026-11-26", "csrf_token": "t"})
    c.rules_file = db.rules_path(str(tmp_path / "b.db"))
    return c


def test_rules_have_drag_handles(client):
    html = client.get("/rules").get_data(as_text=True)
    assert html.count("data-drag-rule") >= 4  # three default rules plus the new-row template
    assert "first match wins" in html


def test_saved_order_follows_form_order(client):
    data = [("csrf_token", "t")]
    for kw, action, cat in (("TARIKAN ATM", "ignore", ""), ("spbu", "category", "Transport"), ("kantin", "category", "Food > Eating Out")):
        data += [("group", ""), ("keyword", kw), ("action", action), ("category", cat), ("type", "any")]
    r = client.post("/rules", data=MultiDict(data))
    assert r.status_code == 302
    saved = json.load(open(client.rules_file, encoding="utf-8"))
    rules = saved["groups"][0]["rules"] if isinstance(saved, dict) else saved
    assert [x["keyword"] for x in rules] == ["TARIKAN ATM", "spbu", "kantin"]
