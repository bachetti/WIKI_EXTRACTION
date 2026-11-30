import json
from pathlib import Path

def in_wiki(record: dict, wiki_name: str | None) -> bool:                               # True se il record appartiene alla wiki chiesta. Senza nome, tutte
    return not wiki_name or (record.get("wiki") or "").lower() == wiki_name.lower()

def load_records(path: Path) -> list[dict]:                                             # Legge il JSONL
    return [json.loads(line) 
            for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]  # Le righe vuote si saltano.

def save_records(path: Path, records: list[dict]) -> None:                              # Riscrive il JSONL. Le accentate restano leggibili."""
    temporary = path.with_suffix(".jsonl.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    temporary.replace(path)
