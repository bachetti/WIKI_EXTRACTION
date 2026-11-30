import re
from pathlib import Path
from wiki_jsonl import in_wiki, load_records, save_records


SECTION_HEADING = re.compile(r"(?m)^(?P<title>[^\n#][^\n]*)\n[-=]{3,}\s*$") # Riconosce un titolo setext: una riga di testo seguita da almeno tre "=" oppure "-". 
# Riconosce un path wiki che inizia con "/".
# Permette parentesi nel nome, per esempio "/Cartella/Pagina (bozza)".
WIKI_PATH = r"/[^)\n]*(?:\([^)\n]*\)[^)\n]*)*"
WIKI_LINK = re.compile(rf"\[[^\]]+\]\(({WIKI_PATH})\)")        # Riconosce un link markdown, per esempio "[Titolo](/Cartella/Pagina)".
BULLET_PATH = re.compile(rf"(?m)^- .+ \(({WIKI_PATH})\)\s*$")  # Riconosce una riga prodotta da [[_TOSP_]]:"- Titolo (/Cartella/Pagina)".

def _inline_under(page_path: str, content: str, pages: dict[str, str], seen: set[str],) -> str:
    prefix = page_path.rstrip("/") + "/"
    def replace(match: re.Match) -> str:
        target = match.group(1)
        if ( target in seen or target not in pages or not target.startswith(prefix)):
            return match.group(0)

        return _inline_under(page_path, pages[target].strip(), pages, seen | {target},)
    content = WIKI_LINK.sub(replace, content)
    return BULLET_PATH.sub(replace, content)

def inline_local_pages(page_path: str, content: str, pages: dict[str, str],) -> str:  # Espande le pagine figlie nel contenuto di una pagina.
    headings = list(SECTION_HEADING.finditer(content))  # Trova tutti i titoli presenti nel contenuto.
    if not headings:
        return _inline_under(page_path, content, pages, {page_path})
    pieces = []                                         # pieces raccoglie le parti del risultato; cursor indica da dove riprendere la lettura del contenuto originale.
    cursor = 0

    for index, heading in enumerate(headings):              
        pieces.append(content[cursor:heading.end()])    # Conserva il testo precedente alla sezione e il titolo stesso.
    
        section_end = (
            headings[index + 1].start()
            if index + 1 < len(headings)
            else len(content))                          # Il corpo termina all'inizio del titolo successivo oppure, per l'ultima sezione, alla fine del contenuto.

        # Costruisce il path della figlia usando il titolo della sezione Esempio: "/Guida" + "Installazione" -> "/Guida/Installazione".
        child = f"{page_path.rstrip('/')}/{heading.group('title').strip()}"
        if child in pages and child != page_path:
            body = _inline_under(page_path, pages[child].strip(), pages, {page_path, child})        # Se la figlia esiste, il suo testo sostituisce il corpo originale.
            pieces.append(f"\n\n{body}\n")
        else:
            # Senza una figlia corrispondente, conserva il corpo originale ed espande soltanto gli eventuali link al suo interno.
            body = content[heading.end():section_end]
            pieces.append(_inline_under(page_path, body, pages, {page_path}))
        cursor = section_end        # La prossima iterazione ripartirà dalla fine di questa sezione.
    return "".join(pieces)

def inline_saved_file(output: Path, wiki_name: str | None,) -> int:
    records = load_records(output)
    wiki_records = [
        record
        for record in records
        if in_wiki(record, wiki_name)]

    pages = {record["path"]: record.get("content") or ""
        for record in wiki_records
        if record.get("path")}
    updated = 0
    for record in wiki_records:
        path = record.get("path")
        if not path:
            continue
        original = record.get("content") or ""
        content = inline_local_pages(path, original, pages,)
        if content != original:
            record["content"] = content
            updated += 1
    save_records(output, records)
    return updated