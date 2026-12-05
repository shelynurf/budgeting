"""027: optional period names shown instead of dates."""
import pytest

from budgeting import db
from budgeting.app import create_app


@pytest.fixture
def ctx(tmp_path):
    path = str(tmp_path / "b.db")
    app = create_app(path)
    app.config["TESTING"] = True
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "t"
    c.post("/periods", data={"start_date": "2026-10-26", "end_date": "2026-11-25", "csrf_token": "t"})
    c.post("/periods", data={"start_date": "2026-11-26", "name": "  December   salary ", "csrf_token": "t"})
    with db.connect(path) as conn:
        pids = [r[0] for r in conn.execute("SELECT id FROM periods ORDER BY start_date")]
        names = [r[0] for r in conn.execute("SELECT name FROM periods ORDER BY start_date")]
    return c, path, pids, names


def test_name_set_on_create_and_shown(ctx):
    c, path, pids, names = ctx
    assert names == ["", "December salary"]
    html = c.get(f"/?period={pids[1]}").get_data(as_text=True)
    assert "December salary · 26 Nov – now" in html  # picker
    assert "December salary · 26 Nov 2026 – now" in html  # dashboard sub line
    assert "26 Oct 2026 – 25 Nov 2026" in html  # unnamed period keeps its dates


def test_rename_and_clear(ctx):
    c, path, pids, names = ctx
    c.post(f"/periods/{pids[0]}/edit", data={"start_date": "2026-10-26", "end_date": "2026-11-25",
                                             "name": "Nov 2026", "csrf_token": "t"})
    assert "Nov 2026 · 26 Oct – 25 Nov 2026" in c.get("/periods").get_data(as_text=True)
    c.post(f"/periods/{pids[0]}/edit", data={"start_date": "2026-10-26", "end_date": "2026-11-25",
                                             "name": "", "csrf_token": "t"})
    with db.connect(path) as conn:
        assert conn.execute("SELECT name, start_date FROM periods WHERE id = ?", (pids[0],)).fetchone()[0] == ""


def test_name_is_capped(ctx):
    c, path, pids, names = ctx
    c.post(f"/periods/{pids[0]}/edit", data={"start_date": "2026-10-26", "end_date": "2026-11-25",
                                             "name": "x" * 60, "csrf_token": "t"})
    with db.connect(path) as conn:
        assert len(conn.execute("SELECT name FROM periods WHERE id = ?", (pids[0],)).fetchone()[0]) == 40
