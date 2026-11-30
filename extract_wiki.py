"""Scarica le wiki Azure DevOps e prepara il testo per l'uso a valle.
Il risultato è un JSONL (un oggetto JSON per riga) con wiki, path e content.
I flag della CLI non si combinano: main() ne esegue uno solo e poi esce.
Senza flag parte il download.
Ordine tipico, ognuno rilancia lo script sul file già scritto:
1. download (nessun flag) — pagine pubbliche, con [[_TOSP_]] già espanso
2. --expand-child-pages — {{child_pages}} diventa il testo delle figlie
3. --expand-includes — {{include(Nome)}} diventa il testo di quella pagina
4. --inline-local — link e sezioni sostituite dal testo delle pagine figlie
6. --clean — riscrive embed_content con il testo pulito per l'embedding
   (include la linearizzazione delle tabelle; il passo 5 non serve prima)
--list stampa solo i nomi. --expand-tosp riesegue il passo 1 sul file già scaricato, rileggendo l'albero dalla API. Le pagine il cui nome inizia con "(s)" sono trattate come riservate e non entrano nel file.
Il download sta in questo file. Il resto è diviso per passaggio: wiki_tree, wiki_macros, wiki_inline, wiki_tables, clean_wiki.
"""
import json
from pathlib import Path
from wiki_client import WikiClient
from datetime import datetime
from wiki_tree import _without_extra_spaces, expand_tosp, index_nodes, is_private, iter_public_paths
from elasticsearch import NotFoundError
from embed_wiki import _chunk_key

def print_wiki_list(client: WikiClient) -> None:
    """Stampa "nome (progetto)" per ogni wiki del progetto DevOps."""
    for wiki in client.get_wiki_list():
        name = wiki.get("name") or ""
        project = ((wiki.get("repository") or {}).get("project") or {}).get("name") or ""
        if not name:
            continue
        print(f"{name}    ({project})" if project else name)
        

def _stored_embedding_at(es, index_name: str, wiki: str, path: str) -> str | None:
    try:
        # Recupera il primo chunk della pagina e legge solo la data di creazione dell'embedding.
        document = es.get(index=index_name, id=_chunk_key(wiki, path, 0), source_includes=["created_at"])
    except NotFoundError:
        return None                                                 # Se la pagina non è presente nell'indice, non esiste ancora un embedding salvato.
    return (document.get("_source") or {}).get("created_at")        # Restituisce la data dell'embedding salvato.


def _commit_is_newer(modified_at: str | None, embedded_at: str | None) -> bool:
    if not modified_at:                 # Senza la data del commit non è possibile stabilire che la pagina sia stata modificata.
        return False

    if not embedded_at:                 # Se non esiste ancora un embedding, la pagina deve essere scritta.
        return True

    changed = datetime.fromisoformat(modified_at.replace("Z", "+00:00"))    # Converte la data del commit in datetime, gestendo la "Z" come fuso orario UTC.
    embedded = datetime.fromisoformat(embedded_at)                          # Converte la data di creazione dell'embedding in datetime.

    if embedded.tzinfo is None:
        embedded = embedded.astimezone()        # Se l'embedding non contiene il fuso orario, usa quello locale.

    return changed > embedded                   # True solo se il commit è più recente dell'embedding salvato.

def extract(client: WikiClient, output: Path, wiki_name: str | None, wiki_limit: int | None = None, branch_limit: int | None = None, es=None, index_name: str | None = None) -> tuple[int, int]:
    output.parent.mkdir(parents=True, exist_ok=True)        # Crea la cartella del file, per esempio output/. parents crea anche i livelli
    saved = 0
    skipped = 0
    wikis_done = 0                                          # Wiki già scaricate. wiki_limit None significa: non fermarti.

    with output.open("w", encoding="utf-8") as handle:      # Una voce per ogni wiki del progetto, per esempio RnD.wiki.
        for wiki in client.get_wiki_list():
            identifier = wiki.get("name") or ""             # Nome usato negli URL. Senza nome questa voce non si può scaricare.
            if not identifier:
                continue

            if wiki_name and identifier.lower() != wiki_name.lower():
                continue
            if wiki_limit is not None and wikis_done >= wiki_limit:                                          # La prova passa 5: alla sesta wiki si esce prima di scaricare l'albero.
                break
            repository_id = wiki.get("repositoryId") or (wiki.get("repository") or {}).get("id") or ""       # repositoryId è il repository Git della wiki. repository.id è il ripiego se l'API risponde con la forma vecchia.
            tree = client.get_wiki_page_tree(identifier)        # Albero intero di questa wiki: path, order e subPages. Ancora senza markdown.
            nodes = {}                                          # path -> nodo. Serve dopo, per sapere i figli quando si espande [[_TOSP_]].
            index_nodes(tree, nodes)

            branches = []                                       # Cartelle di primo livello. Sono i rami dentro RnD.wiki.
            for child in tree.get("subPages") or []:
                child_path = child.get("path") or ""
                if child_path and is_private(child_path):       # Una cartella "(s)" non entra nella prova, e nemmeno le pagine sotto.
                    continue
                branches.append(child)
            if branch_limit is not None:                       # La prova tiene solo le prime 5 cartelle pubbliche.
                branches = branches[:branch_limit]
            if not branches:                                    # Wiki senza figli: si scarica il nodo radice, come prima.
                branches = [tree]

            for branch in branches:
                for path in iter_public_paths(branch):          # Pagine pubbliche di questa cartella, figli compresi.
                    node = nodes.get(path) or {}
                    git_item_path = node.get("gitItemPath") or ""
                    modified_at = None
                    if repository_id and git_item_path:
                        modified_at = client.get_page_modified_at(repository_id, git_item_path)
                    if es is not None and index_name:
                        embedded_at = _stored_embedding_at(es, index_name, identifier, path)
                        if not _commit_is_newer(modified_at, embedded_at):
                            continue
                    page = client.get_wiki_page(identifier, path)           # Una GET per pagina. Il markdown arriva nel campo "content".
                    if page is None:                                        # None significa 404: con questo path la pagina non esiste.
                        cleaned = _without_extra_spaces(path)               # pulisco il path
                        if cleaned != path:
                            page = client.get_wiki_page(identifier, cleaned)
                    if page is None:                                        # Ancora None: non entra nel file. Si conta e si passa al path successivo.
                        skipped += 1
                        print(f"saltata, pagina non trovata: {path}")
                        continue

                    page_path = page.get("path") or path                # Path ufficiale restituito dalla API. Se manca, resta quello dell'albero.
                    content = expand_tosp(page.get("content") or "", nodes.get(page_path) or nodes.get(path)).strip()

                    if not content:                                     # Testo vuoto: non è un 404, quindi non incrementa skipped né saved.
                        continue

                    record = {"wiki": identifier, "path": page_path, "modified_at": modified_at, "content": content}
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")      # ensure_ascii=False lascia le accentate leggibili. "\n" separa i record.
                    saved += 1
                    print(f"{identifier}  {record['path']}")
            wikis_done += 1                                         # Una wiki completata. Sta fuori dal ciclo delle pagine, altrimenti si fermerebbe alla quinta pagina.
    return saved, skipped