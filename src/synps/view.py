"""The Viewer: a read-only local web page over the Knowledge Base."""

import json
import re
import webbrowser
from importlib import metadata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from synps import entries, index

ID_MENTION = re.compile(entries.DECISION_ID.pattern)


def payload(root: Path) -> dict:
    """Return every Entry with its Replacement, links and problems, and the version of exactly that read."""
    with index.session(root) as session:
        kb = session.snapshot()
    links = _links(kb.valid)
    ids = set(links)
    described = [_describe(e, kb, links[e.id], ids) for e in kb.valid]
    return {"entries": described + _invalid(root, kb.invalid), "synps": metadata.version("synps"), "version": kb.version}


def search(root: Path, query: str) -> list[str]:
    """Return the ids of Entries matching query as synps search finds them, best first, Replaced included."""
    with index.session(root) as kb:
        return [hit.id for hit in kb.search_or_closest(query, history=True, limit=SEARCH_LIMIT)[0]]


def version(root: Path) -> str:
    """Return a fingerprint of the Entry files, so the page can tell when to reload."""
    with index.session(root) as kb:
        return kb.fingerprint()


def _invalid(root: Path, invalid: dict[Path, list[str]]) -> list[dict]:
    """Return one pseudo-Entry per file that is not a valid Entry, so the Viewer can show why."""
    return [
        {"id": rel, "type": "invalid", "title": rel, "body": "", "tags": [], "aliases": [], "evidence": [], "replaces": None,
         "replaced_by": None, "date": None, "links": [], "problems": [{"level": "error", "text": r} for r in rs]}
        for rel, rs in ((p.relative_to(root).as_posix(), rs) for p, rs in invalid.items())
    ]


def _describe(entry: entries.Entry, kb: entries.Snapshot, links: set[str], ids: set[str]) -> dict:
    # Missing Evidence is a warning only: it never changes validity or Replacement.
    warnings = [{"level": "warning", "text": f"Evidence not found: {m}. Validity is unchanged."}
                for m in kb.missing_evidence.get(entry.id, ())]
    return {
        "id": entry.id,
        "type": entry.type,
        "title": entry.title,
        "body": entry.body,
        "tags": list(entry.tags),
        "aliases": list(entry.aliases),
        "evidence": list(entry.evidence),
        "replaces": entry.replaces,
        "replaced_by": kb.replaced_by.get(entry.id),
        "date": entries.date_of(entry),
        "links": sorted(links),
        # A replaced Entry is never edited, so its Replacement is the fix; reporting its problems would never clear.
        "problems": [] if entry.id in kb.replaced_by else _unresolved(entry, ids) + warnings,
    }


def _unresolved(entry: entries.Entry, ids: set[str]) -> list[dict]:
    mentioned = dict.fromkeys(m.group(0) for m in ID_MENTION.finditer(entry.body))
    return [{"level": "error", "text": f"Mentions {m}, which does not exist."} for m in mentioned if m not in ids and m != entry.id]


def _links(valid: list[entries.Entry]) -> dict[str, set[str]]:
    """Return {id: ids linked either way}: Replacement, Entry ids and Glossary Term titles mentioned in a body."""
    ids = {e.id for e in valid}
    terms = [t for t in valid if t.type == "term"]
    named = entries.mentioned_terms([t.title for t in terms], [e.body for e in valid])
    links: dict[str, set[str]] = {i: set() for i in ids}
    for entry, found in zip(valid, named):
        mentioned = {entry.replaces} if entry.replaces else set()
        mentioned |= {m.group(0) for m in ID_MENTION.finditer(entry.body)}
        mentioned |= {terms[t].id for t in found}
        for other in (mentioned & ids) - {entry.id}:
            links[entry.id].add(other)
            links[other].add(entry.id)
    return links


STATIC = Path(__file__).parent / "viewer_static"
# Enough hits to rank a long list; Entries that only contain the typed text follow them in the page.
SEARCH_LIMIT = 50
LOCAL = {"127.0.0.1", "localhost"}
TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".json": "application/json",
    ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".woff2": "font/woff2",
}


def make_server(root: Path, port: int = 0, static: Path = STATIC) -> ThreadingHTTPServer:
    """Return the Viewer's HTTP server bound to 127.0.0.1; port 0 lets the OS choose."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            # A web page on another origin must not read the Knowledge Base through DNS rebinding.
            if self.headers.get("Host", "").rsplit(":", 1)[0] not in LOCAL:
                self._send(403, b"forbidden", "text/plain")
            elif urlsplit(self.path).path == "/api/search":
                query = " ".join(parse_qs(urlsplit(self.path).query).get("q", []))
                self._json({"ids": search(root, query)})
            elif self.path == "/api/version":
                self._json({"version": version(root)})
            elif self.path == "/api/kb":
                self._json(payload(root))
            else:
                self._static()

        def _static(self) -> None:
            name = unquote(urlsplit(self.path).path).lstrip("/") or "index.html"
            file = (static / name).resolve()
            if not file.is_relative_to(static.resolve()) or not file.is_file():
                self._send(404, b"not found", "text/plain")
                return
            self._send(200, file.read_bytes(), TYPES.get(file.suffix, "application/octet-stream"))

        def _json(self, data: dict) -> None:
            self._send(200, json.dumps(data).encode(), "application/json")

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve(root: Path, port: int = 0, open_browser: bool = True) -> None:
    """Run the Viewer until Ctrl+C, opening the browser unless told not to."""
    httpd = make_server(root, port)
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    print(f"Viewer running at {url} (Ctrl+C to stop)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
