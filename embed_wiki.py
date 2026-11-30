import hashlib
import json
from datetime import datetime
from pathlib import Path
import openai
import pyodbc
import tiktoken
from elasticsearch import Elasticsearch
from elasticsearch.helpers import bulk
from wiki_jsonl import load_records

_OTHER = Path(__file__).resolve().parents[2] / "RAG_EMBEDDINGS-1" / "default_conf.json"
_MODEL = "text-embedding-3-small"
_MAX_TOKENS = 3000
_OVERLAP = 250
_BULK = 50
_INDEX = "rag_how_to_do_customer_db_wiki"

def _other_config() -> dict:                                # Legge database ed Elasticsearch dal progetto di embedding già in uso.
    if not _OTHER.is_file():
        raise FileNotFoundError(_OTHER)
    return json.loads(_OTHER.read_text(encoding="utf-8"))

def _connection_string(database: dict) -> str:
    return (
        f"DRIVER={database['driver']};"
        f"SERVER={database['server']};"
        f"DATABASE={database['name']};"
        f"UID={database['username']};"
        f"PWD={database['password']};"
        "TrustServerCertificate=YES")

def _openai_key(database: dict) -> str:                     # Chiave del servizio openai in RAG.Keys, la stessa di Apikeys.openai()
    connection = pyodbc.connect(_connection_string(database))
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT service_name, [key] FROM RAG.Keys")
        for row in cursor.fetchall():
            if (row.service_name or "").strip().lower() == "openai":
                key = (row.key or "").strip()
                if key:
                    return key
    finally:
        connection.close()
    raise RuntimeError("Chiave OpenAI non trovata in RAG.Keys")

def _client(key: str) -> openai.OpenAI:
    return openai.OpenAI(api_key=key)

def _elasticsearch(elastic: dict) -> Elasticsearch:
    return Elasticsearch(
        hosts=[elastic["url"]],
        basic_auth=(elastic["username"], elastic["password"]),
        verify_certs=False,
        ssl_show_warn=False,
        request_timeout=60,)

def _chunks(path: str, modified_at: str, text: str, encoding) -> list[str]:
    body = text.strip()     # Prende text e rimuove spazi e \n all'inizio e alla fine.
    if not body:
        return []
    prefix = path.strip() + "\n" + "Ultima modifica: " + (modified_at or "sconosciuta") + "\n\n"         # La data entra nel testo embeddato, davanti al contenuto, in ogni chunk della stessa pagina.
    prefix_tokens = len(encoding.encode(prefix))            # converte il testo in token
    tokens = encoding.encode(body)
    budget = max(50, _MAX_TOKENS - prefix_tokens)       # calcolo tokensn disponibili
    if len(tokens) <= budget:                           # controlla se serve dividere in chunk
        return [prefix + body]
    overlap = min(_OVERLAP, budget // 3)                # stabilisce la sovrapposizione
    pieces = []
    start = 0

    while start < len(tokens):
        piece = encoding.decode(tokens[start:start + budget]).strip()       # Prende una fetta di token
        if piece:
            pieces.append(prefix + piece)                                   # Se il pezzo contiene qualcosa, lo salva
        if start + budget >= len(tokens):                                   # Controlla se è stato raggiunto l'ultimo chunk
            break
        start += budget - overlap                                           # Calcola da dove deve partire il prossimo chunk
    return pieces

def _page_name(path: str) -> str:
    return path.rstrip("/").split("/")[-1].strip() or path

def _chunk_key(wiki: str, path: str, chunk_id: int) -> str:
    digest = hashlib.sha256(f"{wiki}|{path}|{chunk_id}".encode("utf-8")).hexdigest()
    return f"wiki_{digest}"

def _source(path: str, chunk_id: int, text: str, embedding: list[float], modified_at: str) -> dict:
    name = _page_name(path)
    return {
        "name": name,
        "chunk_id": chunk_id,
        "page_number": None,
        "page_pdf": None,
        "page_title": path,
        "text": text,
        "search_text": f"Document: {name}\nPage: \nTitle: {path}\n{text}",
        "embedding": embedding,
        "created_at": datetime.now().isoformat(),
        "modified_at": modified_at or None,
        "embedding_model": _MODEL,
         "document_type": "wiki",}


def _action(wiki: str, path: str, modified_at: str, chunk_id: int, text: str, embedding: list[float]) -> dict:
    return {"_op_type": "index",
        "_index": _INDEX,
        "_id": _chunk_key(wiki, path, chunk_id),
        "_source": _source(path, chunk_id, text, embedding, modified_at)}


def _delete_wiki_chunks(es: Elasticsearch) -> None:
    """Toglie i chunk wiki. I manuali hanno idDocument e restano."""
    es.delete_by_query(
        index=_INDEX,
        query={
            "bool": {
                "must_not": [
                    {"exists": {"field": "idDocument"}}
                ]
            }
        },
        refresh=True,
        conflicts="proceed",)

def _require_index(es: Elasticsearch) -> None:
    if not es.indices.exists(index=_INDEX):
        raise RuntimeError(f"Indice assente: {_INDEX}")

def embed_file(source: Path) -> int:  # Legge embed_content, chiama OpenAI e scrive i chunk su Elastic
    config = _other_config()
    client = _client(_openai_key(config["database"]))
    es = _elasticsearch(config["elasticsearch"])
    _require_index(es)
    _delete_wiki_chunks(es)
    encoding = tiktoken.get_encoding("cl100k_base")
    pending_text: list[str] = []
    # wiki, path, modified_at, chunk_id: flush deve poter passare la data a _action.
    pending_meta: list[tuple[str, str, str, int]] = []
    written = 0

    def flush() -> None:
        nonlocal written
        if not pending_text:
            return
        response = client.embeddings.create(model=_MODEL, input=pending_text)
        ordered = sorted(response.data, key=lambda item: item.index)
        actions = [
            _action(wiki, path, modified_at, chunk_id, text, item.embedding)
            for (wiki, path, modified_at, chunk_id), text, item in zip(pending_meta, pending_text, ordered)]
        bulk(es, actions)
        written += len(actions)
        print(f"Chunk indicizzati: {written}")
        pending_text.clear()
        pending_meta.clear()

    for record in load_records(source):
        text = (record.get("embed_content") or "").strip()
        path = record.get("path") or ""
        wiki = record.get("wiki") or ""
        if not text or not path:
            continue
        modified_at = record.get("modified_at") or ""
        for chunk_id, piece in enumerate(_chunks(path, modified_at, text, encoding)):
            pending_text.append(piece)
            pending_meta.append((wiki, path, modified_at, chunk_id))
            if len(pending_text) >= _BULK:
                flush()
    flush()
    es.indices.refresh(index=_INDEX)
    return written

def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Embedda embed_content su Elasticsearch.")
    parser.add_argument("--input", default="output/wiki_pages.jsonl", help="JSONL prodotto da extract_wiki.py --clean.",)
    args = parser.parse_args()
    written = embed_file(Path(args.input))
    print(f"Chunk indicizzati: {written} -> {_INDEX}")
if __name__ == "__main__":
    main()
