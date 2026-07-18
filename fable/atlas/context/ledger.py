"""Session ledger (plan §5): the durable record every model call is rendered from.

There is no append-only transcript. Tool calls, results, findings, and model
output land here; the packer assembles each call's window fresh from this table.
Ledger + scratch render is complete session state - the resume token is just
the query_id.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from atlas.index.store import Store


class SessionLedger:
    def __init__(self, store: Store, query_id: str):
        self._db = store.global_db
        self.query_id = query_id
        row = self._db.execute(
            "SELECT MAX(seq) AS m FROM session_ledger WHERE query_id=?", (query_id,)
        ).fetchone()
        self._seq = (row["m"] or 0)

    def record(self, kind: str, body: Dict[str, Any]) -> int:
        self._seq += 1
        self._db.execute(
            "INSERT INTO session_ledger(query_id, seq, kind, body) VALUES (?,?,?,?)",
            (self.query_id, self._seq, kind, json.dumps(body)),
        )
        self._db.commit()
        return self._seq

    def events(self, kinds: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        rows = self._db.execute(
            "SELECT seq, kind, body FROM session_ledger WHERE query_id=? ORDER BY seq",
            (self.query_id,),
        ).fetchall()
        out = []
        for r in rows:
            if kinds is None or r["kind"] in kinds:
                body = json.loads(r["body"])
                body["_seq"] = r["seq"]
                body["_kind"] = r["kind"]
                out.append(body)
        return out

    def findings(self) -> List[Dict[str, Any]]:
        return self.events(kinds=["finding"])

    def tool_results(self) -> List[Dict[str, Any]]:
        return self.events(kinds=["tool_result"])

    def is_resumed(self) -> bool:
        return self._seq > 0
