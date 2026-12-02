import http.client
import json
import threading
from pathlib import Path

import pytest

from synps import entries, view


def write(root: Path, folder: str, id_: str, type_: str, title: str, body: str = "", **meta) -> Path:
    path = root / "knowledge" / folder / f"{id_}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(entries.render(type_, id_, title, body, **meta), encoding="utf-8")
    return path


def by_id(payload: dict) -> dict:
    return {e["id"]: e for e in payload["entries"]}


def test_payload_describes_each_entry_and_replacement(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("", encoding="utf-8")
    write(tmp_path, "decisions", "2026-11-01-old-way", "decision", "Old way", "Old body.", tags=["x"], evidence=["src/a.py"],
          aliases=["legacy path"])
    write(tmp_path, "decisions", "2026-11-02-new-way", "decision", "New way", "New body.", evidence=["src/a.py"], replaces="2026-11-01-old-way")

    kb = by_id(view.payload(tmp_path))

    assert kb["2026-11-01-old-way"] == {
        "id": "2026-11-01-old-way", "type": "decision", "title": "Old way", "body": "Old body.",
        "tags": ["x"], "aliases": ["legacy path"], "evidence": ["src/a.py"], "replaces": None, "replaced_by": "2026-11-02-new-way",
        "date": "2026-11-01", "links": ["2026-11-02-new-way"], "problems": [],
    }
    assert kb["2026-11-02-new-way"]["replaces"] == "2026-11-01-old-way"
    assert kb["2026-11-02-new-way"]["replaced_by"] is None


def test_links_follow_mentioned_entry_ids_and_glossary_term_titles_in_both_directions(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("", encoding="utf-8")
    write(tmp_path, "glossary", "brief", "term", "Brief", "A size-capped selection.")
    write(tmp_path, "decisions", "2026-11-01-first", "decision", "First", "Plain.", evidence=["src/a.py"])
    write(tmp_path, "decisions", "2026-11-02-second", "decision", "Second",
          "Builds on 2026-11-01-first and hands a brief to sub-agents; a briefcase is unrelated.", evidence=["src/a.py"])

    kb = by_id(view.payload(tmp_path))

    assert kb["2026-11-02-second"]["links"] == ["2026-11-01-first", "brief"]
    assert kb["2026-11-01-first"]["links"] == ["2026-11-02-second"]
    assert kb["brief"]["links"] == ["2026-11-02-second"]


def test_a_term_title_inside_a_longer_word_does_not_link(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("", encoding="utf-8")
    write(tmp_path, "glossary", "brief", "term", "Brief")
    write(tmp_path, "decisions", "2026-11-01-first", "decision", "First", "A briefcase and debriefing.", evidence=["src/a.py"])

    assert by_id(view.payload(tmp_path))["brief"]["links"] == []


def test_missing_evidence_is_a_warning_and_the_entry_stays_valid(tmp_path: Path):
    write(tmp_path, "decisions", "2026-11-01-first", "decision", "First", evidence=["src/gone.py"])

    entry = by_id(view.payload(tmp_path))["2026-11-01-first"]

    assert entry["problems"] == [{"level": "warning", "text": "Evidence not found: src/gone.py. Validity is unchanged."}]


def test_a_mentioned_entry_id_that_does_not_exist_is_an_error(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("", encoding="utf-8")
    write(tmp_path, "decisions", "2026-11-01-first", "decision", "First", "Builds on 2026-10-01-never-recorded.", evidence=["src/a.py"])

    entry = by_id(view.payload(tmp_path))["2026-11-01-first"]

    assert entry["problems"] == [{"level": "error", "text": "Mentions 2026-10-01-never-recorded, which does not exist."}]


def test_a_file_that_fails_validation_appears_as_an_invalid_entry_with_its_reasons(tmp_path: Path):
    broken = tmp_path / "knowledge" / "glossary" / "x.md"
    broken.parent.mkdir(parents=True)
    broken.write_text("no front matter\n", encoding="utf-8")

    entry = by_id(view.payload(tmp_path))["knowledge/glossary/x.md"]

    assert entry["type"] == "invalid"
    assert entry["title"] == "knowledge/glossary/x.md"
    assert entry["problems"] == [{"level": "error", "text": "missing front matter"}]
    assert entry["links"] == []


def test_version_changes_only_when_an_entry_file_changes(tmp_path: Path):
    path = write(tmp_path, "glossary", "brief", "term", "Brief", "One.")
    before = view.version(tmp_path)

    assert view.version(tmp_path) == before

    path.write_text(entries.render("term", "brief", "Brief", "Two."), encoding="utf-8")
    assert view.version(tmp_path) != before

    after = view.version(tmp_path)
    (tmp_path / "knowledge" / ".misses.log").write_text("noise", encoding="utf-8")
    assert view.version(tmp_path) == after


@pytest.fixture
def server(tmp_path: Path):
    """Run the Viewer on an OS-chosen port over a one-Entry Knowledge Base and a stub page."""
    write(tmp_path, "glossary", "brief", "term", "Brief", "One.")
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<title>SYNPS</title>", encoding="utf-8")
    (static / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    httpd = view.make_server(tmp_path, static=static)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_address[1], tmp_path
    httpd.shutdown()
    httpd.server_close()


def get(port: int, path: str, host: str | None = None) -> tuple[int, dict, bytes]:
    con = http.client.HTTPConnection("127.0.0.1", port)
    con.putrequest("GET", path, skip_host=host is not None)
    if host is not None:
        con.putheader("Host", host)
    con.endheaders()
    response = con.getresponse()
    return response.status, dict(response.getheaders()), response.read()


def test_api_version_returns_the_fingerprint(server):
    port, root = server

    status, headers, body = get(port, "/api/version")

    assert status == 200
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body) == {"version": view.version(root)}


def test_api_kb_returns_the_payload_and_its_version(server):
    port, root = server

    status, _, body = get(port, "/api/kb")

    assert status == 200
    assert json.loads(body) == view.payload(root)
    assert json.loads(body)["version"] == view.version(root)



def test_api_search_ranks_like_synps_search(server):
    port, root = server
    write(root, "decisions", "2026-11-05-viewer-polls", "decision", "Viewer polls for changes",
          "The page polls a fingerprint.", evidence=["static/index.html"])

    status, _, body = get(port, "/api/search?q=polling%20viewer")

    assert status == 200
    assert json.loads(body)["ids"][0] == "2026-11-05-viewer-polls"


def test_api_search_falls_back_to_the_closest_word(server):
    port, root = server
    write(root, "decisions", "2026-11-05-mit-license", "decision", "License SYNPS under MIT",
          "The public release ships the MIT license.", evidence=["static/index.html"])

    _, _, body = get(port, "/api/search?q=licence")

    assert json.loads(body)["ids"] == ["2026-11-05-mit-license"]

def test_root_serves_the_page_and_assets_get_their_content_type(server):
    port, _ = server

    status, headers, body = get(port, "/")
    assert (status, headers["Content-Type"], body) == (200, "text/html; charset=utf-8", b"<title>SYNPS</title>")

    status, headers, body = get(port, "/assets/app.js")
    assert (status, headers["Content-Type"], body) == (200, "text/javascript", b"console.log(1)")


def test_unknown_paths_and_paths_outside_the_static_folder_are_404(server):
    port, _ = server

    assert get(port, "/nope")[0] == 404
    assert get(port, "/../secret.txt")[0] == 404
    assert get(port, "/assets/../../secret.txt")[0] == 404
    assert get(port, "/%2e%2e/secret.txt")[0] == 404


def test_requests_with_a_foreign_host_header_are_refused(server):
    port, _ = server

    assert get(port, "/api/kb", host="evil.example")[0] == 403
    assert get(port, "/api/kb", host=f"evil.example:{port}")[0] == 403
    assert get(port, "/api/kb", host=f"localhost:{port}")[0] == 200
    assert get(port, "/api/kb", host=f"127.0.0.1:{port}")[0] == 200


def test_payload_carries_the_installed_synps_version(tmp_path: Path):
    from importlib import metadata

    (tmp_path / "knowledge").mkdir()
    assert view.payload(tmp_path)["synps"] == metadata.version("synps")


def test_plural_term_mentions_link_like_the_brief(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("", encoding="utf-8")
    write(tmp_path, "glossary", "brief", "term", "Brief")
    write(tmp_path, "decisions", "2026-11-01-first", "decision", "First", "Two Briefs.", evidence=["src/a.py"])

    assert by_id(view.payload(tmp_path))["brief"]["links"] == ["2026-11-01-first"]


def test_a_replaced_entry_reports_no_problems_because_its_replacement_is_the_fix(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("", encoding="utf-8")
    write(tmp_path, "decisions", "2026-11-01-old-way", "decision", "Old way", "Builds on 2026-10-01-never-recorded.", evidence=["src/gone.py"])
    write(tmp_path, "decisions", "2026-11-02-new-way", "decision", "New way", "New body.", evidence=["src/a.py"], replaces="2026-11-01-old-way")

    assert by_id(view.payload(tmp_path))["2026-11-01-old-way"]["problems"] == []
