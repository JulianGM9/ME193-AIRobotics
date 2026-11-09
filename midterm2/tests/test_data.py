from handlock import data


def test_sessions_and_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "SESSIONS_CSV", tmp_path / "sessions.csv")
    monkeypatch.setattr(data, "RAW", tmp_path / "raw")
    assert data.next_session_id() == "S01"
    data.add_session("S01", "julian", "right", "room", "")
    data.add_session("S02", "julian", "left", "room", "")
    assert data.next_session_id() == "S03"
    assert [r["hand"] for r in data.read_sessions()] == ["right", "left"]

    (tmp_path / "raw" / "S01" / "3").mkdir(parents=True)
    for i in range(4):
        (tmp_path / "raw" / "S01" / "3" / f"S01_3_{i:04d}.png").touch()
    assert data.counts(["S01"])["3"] == 4
    assert data.counts()["none"] == 0
