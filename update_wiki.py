import sys
from pathlib import Path
import tiktoken
from elasticsearch.helpers import bulk

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from embed_wiki import (_chunks, _chunk_key, _client, _elasticsearch, _openai_key, _other_config, _source,)
from extract_wiki import extract
from preprocessing import clean_file
from wiki_client import WikiClient
from wiki_inline import inline_saved_file
from wiki_jsonl import load_records
from wiki_macros import expand_child_pages_file, expand_includes_file

INDEX_NAME = "rag_how_to_do_technician_db_wiki"
OUTPUT = _HERE / "output" / "wiki_recent.jsonl"

def embed_updated(es, source: Path, index_name: str) -> int:
    print("Collegamento a OpenAI e preparazione dei chunk.", flush=True)
    config = _other_config()
    client = _client(_openai_key(config["database"]))
    encoding = tiktoken.get_encoding("cl100k_base")
    pending_text: list[str] = []
    pending_meta: list[tuple[str, str, str, int]] = []
    written = 0

    def flush() -> None:
        nonlocal written
        if not pending_text:
            return
        print(f"Invio di {len(pending_text)} chunk a OpenAI.", flush=True)
        response = client.embeddings.create(model="text-embedding-3-small", input=pending_text)
        ordered = sorted(response.data, key=lambda item: item.index)
        actions = []
        for (wiki, path, modified_at, chunk_id), text, item in zip(pending_meta, pending_text, ordered):
            actions.append({
                "_op_type": "index",
                "_index": index_name,
                "_id": _chunk_key(wiki, path, chunk_id),
                "_source": _source(path, chunk_id, text, item.embedding, modified_at)})
        bulk(es, actions)
        written += len(actions)
        print(f"Chunk scritti su Elastic: {written}", flush=True)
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
            if len(pending_text) >= 50:
                flush()
    flush()
    print("Refresh dell'indice.", flush=True)
    es.indices.refresh(index=index_name)
    return written


def main() -> None:
    print("Controllo le date. Si scarica solo una pagina il cui commit è successivo all'ultimo embedding.", flush=True)
    config = _other_config()
    es = _elasticsearch(config["elasticsearch"])
    client = WikiClient.from_settings()
    saved, skipped = extract(client, OUTPUT, None, es=es, index_name=INDEX_NAME)
    print(f"Pagine scaricate: {saved}", flush=True)
    if skipped:
        print(f"Pagine saltate perché non trovate: {skipped}", flush=True)
    if saved == 0:
        print("Nessuna pagina ha un commit successivo all'ultimo embedding. Elastic non è stato toccato.", flush=True)
        return

    print("Espansione di {{child_pages}}.", flush=True)
    expand_child_pages_file(OUTPUT, None)
    print("Espansione di {{include}}.", flush=True)
    _updated, remaining = expand_includes_file(OUTPUT, None)
    if remaining:
        print(f"Include rimasti senza pagina nel file: {remaining}", flush=True)
    print("Sostituzione dei link locali.", flush=True)
    inline_saved_file(OUTPUT, None)
    print("Pulizia del testo per l'embedding.", flush=True)
    clean_file(OUTPUT, None)

    print(f"Scrittura su {INDEX_NAME}.", flush=True)
    config = _other_config()
    es = _elasticsearch(config["elasticsearch"])
    written = embed_updated(es, OUTPUT, INDEX_NAME)
    print(f"Chunk indicizzati: {written} -> {INDEX_NAME}", flush=True)
if __name__ == "__main__":
    main()
