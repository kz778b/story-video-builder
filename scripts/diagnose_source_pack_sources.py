"""Diagnose each open source for a source-pack query set.
Usage: python scripts/diagnose_source_pack_sources.py "query one" "query two" ...
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.idea_engine.source_pack import OpenSourceFetcher, SourcePackStore


def main() -> int:
    queries = sys.argv[1:] or [
        "gossip social bonding psychology",
        "gossip stress reduction research",
        "gossip evolution human behavior statistics",
    ]
    with tempfile.TemporaryDirectory(prefix="source-pack-diagnostic-") as folder:
        fetcher = OpenSourceFetcher(SourcePackStore(Path(folder)))
        for query in queries:
            print(f"QUERY: {query}")
            for name, key, method in (("Semantic Scholar", "semantic_scholar", fetcher.semantic_scholar), ("PubMed", "pubmed", fetcher.pubmed), ("arXiv", "arxiv", fetcher.arxiv), ("Wikipedia", "wikipedia", fetcher.wikipedia)):
                try:
                    rows = method(query)
                    status = fetcher.status.get(key, {})
                    error = fetcher.errors.get(key)
                    detail = f"error={error}" if error else f"status={status.get('status', 'ok')}"
                    print(f"  {name}: rows={len(rows)} {detail}")
                except Exception as exc:
                    print(f"  {name}: rows=0 error={type(exc).__name__}: {str(exc)[:240]}")
        print(f"CONTRIBUTED: {sorted(fetcher.contributed)}")
        print(f"ERRORS: {fetcher.errors}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
