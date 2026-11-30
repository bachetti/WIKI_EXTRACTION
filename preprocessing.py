import html
import re
from pathlib import Path
from wiki_jsonl import in_wiki, load_records, save_records

_FENCE = re.compile(r"^\s*(```|~~~)")
_SEPARATOR_CELL = re.compile(r"^:?-{1,}:?$")    # Riga separatrice di una tabella markdown: | --- | :---: | ---: |
_UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")      # "|" non preceduto da "\". Quello preceduto è un carattere letterale nella cella.
_TEXTILE_HEADER = re.compile(r"^_\.")           # Prefissi Textile usati in alcune celle DevOps: "_.intestazione" e "=.valore".
_TEXTILE_VALUE = re.compile(r"^=(?:\{[^}]*\})?\.")
_LINK_LABEL = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_TABLE_BOLD = re.compile(r"\*\*([^*]+)\*\*")    # Grassetto dentro una cella. È diverso da _BOLD, che vale per il resto della pagina.

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)            # Commento HTML, anche su più righe.
_FENCE_OPEN = re.compile(r"^[ \t]*(```|~~~)")                   # Apertura di un blocco di codice. Il gruppo 1 è ``` oppure ~~~.
_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)                   # <br> è un a capo scritto come HTML.
_HTML_IMAGE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_BLOCK_END = re.compile(r"</(?:p|div|li|tr|td|th|h[1-6]|blockquote)\s*>", re.IGNORECASE)   # La chiusura di questi tag separa un pezzo di testo dal successivo.
# Solo tag di formattazione. <TEMPLATE>, <ETYP> e simili restano nel testo.
_FORMAT_TAG = re.compile(
    r"</?(?:span|div|p|font|strong|em|b|i|u|s|sub|sup|center|mark|small|"
    r"big|pre|code|blockquote|ul|ol|li|hr|table|thead|tbody|tfoot|tr|td|th|"
    r"a|h[1-6])\b[^>]*>",
    re.IGNORECASE)
_AUTOLINK = re.compile(r"<(https?://[^>\s]+)>")
_TOC = re.compile(r"\[\[\s*_(?:TOC|TOSP)_\s*\]\]", re.IGNORECASE)
# Macro rimaste perché la pagina inclusa non c'era. Il testo non è arrivato.
_MACRO = re.compile(r"\{\{\s*(?:child_pages|include)\b[^}]*\}\}", re.IGNORECASE)
# Menzione Azure DevOps @<guid>. "@<DateTime>" non c'entra e resta.
_MENTION = re.compile(r"@<[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}>")
_BOLD = re.compile(r"\*\*([^*\n]{1,500})\*\*|__([^_\n]{1,500})__")                  # Il limite di lunghezza evita il backtracking su una riga piena di * o _.
_STRIKE = re.compile(r"~~([^~\n]{1,500})~~")
_ITALIC_STAR = re.compile(r"(?<!\*)\*(?!\s)([^*\n]{1,500})(?<!\s)\*(?!\*)")         # Il * di un elenco è seguito da spazio, quindi non entra qui.
_ITALIC_UNDER = re.compile(r"(?<![\w])_(?!\s)([^_\n]{1,500})(?<!\s)_(?![\w])")      # Non tocca gli underscore dentro un nome, come EzBackup_short_guide.
_INLINE_CODE = re.compile(r"`([^`]*)`")
# Riga prodotta da [[_TOSP_]]: "- Titolo (/path)". Il path è già nel record.
_BULLET_PATH = re.compile(r"(?m)^- (.+?) \(/[^)\n]*\)[ \t]*$")
_ATX = re.compile(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+")                   # "## Titolo", non "#22970": dopo i cancelletti serve uno spazio.
_QUOTE = re.compile(r"(?m)^[ \t]*>[ \t]?")
_RULE = re.compile(r"(?m)^[ \t]*([-=*_])\1{2,}[ \t]*$")             # Sottolineatura dei titoli setext e righe orizzontali --- / === / ***.
_CHECKBOX = re.compile(r"(?m)^[ \t]*[-*][ \t]+\[[ xX]\][ \t]*")
_BLANK_LINES = re.compile(r"\n{3,}")


def _split_table_row(line: str) -> list[str] | None:
    """Celle di una riga che inizia con "|". None se non è una riga di tabella.
    Servono almeno due celle. La "|" finale, se c'è, non diventa una cella vuota.
    """
    text = line.strip()
    if not text.startswith("|"):
        return None
    cells = _UNESCAPED_PIPE.split(text)
    if text.endswith("|") and not text.endswith("\\|"):
        cells = cells[1:-1]
    else:
        cells = cells[1:]
    if len(cells) < 2:
        return None
    return [cell.strip() for cell in cells]


def _is_separator_row(cells: list[str]) -> bool:  # identifico i separatori delle colonne
    useful = [cell for cell in cells if cell]
    return bool(useful) and all(_SEPARATOR_CELL.fullmatch(cell) for cell in useful)     # True se ogni cella non vuota è solo trattini


def _clean_table_cell(value: str) -> str:
    """Riduce una cella a testo piano: niente Textile, link, codice o grassetto."""
    value = value.strip().replace("\\|", "|")
    value = _TEXTILE_HEADER.sub("", value)
    value = _TEXTILE_VALUE.sub("", value)
    value = _LINK_LABEL.sub(r"\1", value)
    value = _INLINE_CODE.sub(r"\1", value)
    value = _TABLE_BOLD.sub(r"\1", value)
    return " ".join(value.split())


def _row_has_named_header(cells: list[str]) -> bool:
    return any(cell.strip().startswith(("_.", "=.")) for cell in cells)            # True se una cella usa il prefisso Textile di intestazione o di valore.


def _row_sentence(headers: list[str] | None, cells: list[str]) -> str:      # Trasforma una riga in una frase: "Colonna: valore. Altra: valore
    parts = []
    width = len(cells) if headers is None else max(len(headers), len(cells))
    for index in range(width):
        header = _clean_table_cell(headers[index]) if headers and index < len(headers) else ""
        value = _clean_table_cell(cells[index]) if index < len(cells) else ""
        if not value or value == "-" or _SEPARATOR_CELL.fullmatch(value):       # salto le celle vuote
            continue
        parts.append(f"{header}: {value}" if header else value)
    if not parts:
        return ""
    return ". ".join(parts) + "."


def linearize_tables(content: str) -> str:
    """Sostituisce le tabelle con una frase per riga. Il resto del testo resta.
    Le tabelle dentro un blocco ``` o ~~~ non si toccano.
    Tre modi di riconoscere l'intestazione:
    - riga di celle seguita da | --- |  -> la prima riga è l'intestazione
    - prima cella in stile Textile (_. o =.) -> la prima riga è l'intestazione
    - due righe di celle senza nessuno dei due casi -> righe dati, senza nomi colonna
    """
    lines = content.splitlines()
    rewritten: list[str] = []
    in_fence = False
    index = 0
    while index < len(lines):
        if _FENCE.match(lines[index]):
            in_fence = not in_fence
            rewritten.append(lines[index])
            index += 1
            continue
        header = None if in_fence else _split_table_row(lines[index])
        following = _split_table_row(lines[index + 1]) if header is not None and index + 1 < len(lines) else None
        if header is None or following is None:
            rewritten.append(lines[index])
            index += 1
            continue
        start = index
        if _is_separator_row(following):
            headers: list[str] | None = header
            index += 2
        elif _row_has_named_header(header):
            headers = header
            index += 1
        else:
            headers = None
        sentences: list[str] = []
        while index < len(lines) and not _FENCE.match(lines[index]):
            row = _split_table_row(lines[index])
            if row is None or _is_separator_row(row):
                break
            sentence = _row_sentence(headers, row)
            if sentence:
                sentences.append(sentence)
            index += 1
        # Una riga "|" che non è una tabella non deve far rileggere la stessa riga.
        if index == start:
            rewritten.append(lines[index])
            index += 1
            continue
        rewritten.extend(sentences)
    ending = "\n" if content.endswith("\n") else ""
    return "\n".join(rewritten) + ending


def _extract_fences(text: str) -> tuple[str, list[str]]:
    """Toglie i blocchi di codice e li sostituisce con un segnaposto.
    Il codice non deve passare dalla pulizia del markdown: un "|" o un "*" dentro un esempio verrebbero letti come tabella o come corsivo.
    """
    lines = text.split("\n")
    kept: list[str] = []
    blocks: list[str] = []
    index = 0
    while index < len(lines):
        opened = _FENCE_OPEN.match(lines[index])
        if not opened:
            kept.append(lines[index])
            index += 1
            continue
        marker = opened.group(1)
        index += 1
        body: list[str] = []
        while index < len(lines) and not lines[index].strip().startswith(marker):
            body.append(lines[index])
            index += 1
        if index < len(lines):
            index += 1
        blocks.append("\n".join(body).strip("\n"))
        kept.append(f"\u0000CODE{len(blocks) - 1}\u0000")
    return "\n".join(kept), blocks


def _restore_fences(text: str, blocks: list[str]) -> str:
    """Rimette il codice al posto dei segnaposto. Un blocco vuoto sparisce."""
    for index, body in enumerate(blocks):
        text = text.replace(f"\u0000CODE{index}\u0000", body)
    return text


def _drop_mermaid(text: str) -> str:
    """Toglie i blocchi ::: mermaid. Il sorgente del diagramma non si embedda."""
    lines = text.split("\n")
    kept: list[str] = []
    index = 0
    while index < len(lines):
        if lines[index].strip().lower().startswith("::: mermaid"):
            index += 1
            while index < len(lines) and lines[index].strip() != ":::":
                index += 1
            index += 1
            continue
        kept.append(lines[index])
        index += 1
    return "\n".join(kept)


def _strip_links(text: str) -> str:
    """[etichetta](destinazione) diventa l'etichetta. Un'immagine sparisce.
    Le parentesi si contano, così un path con "(S)" resta intero e una riga lunga non manda in ciclo l'espressione regolare.
    """
    pieces: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        start = text.find("[", index)
        if start < 0:
            pieces.append(text[index:])
            break
        if start > 0 and text[start - 1] == "\\":
            pieces.append(text[index:start + 1])
            index = start + 1
            continue
        label_end = text.find("]", start + 1)
        if label_end < 0 or "\n" in text[start + 1:label_end] or label_end + 1 >= length or text[label_end + 1] != "(":
            pieces.append(text[index:start + 1])
            index = start + 1
            continue
        depth = 1
        cursor = label_end + 2
        while cursor < length and text[cursor] != "\n":
            if text[cursor] == "(":
                depth += 1
            elif text[cursor] == ")":
                depth -= 1
                if depth == 0:
                    break
            cursor += 1
        if cursor >= length or text[cursor] != ")":
            pieces.append(text[index:start + 1])
            index = start + 1
            continue
        label = text[start + 1:label_end]
        image = start > 0 and text[start - 1] == "!"
        pieces.append(text[index:start - 1 if image else start])
        if not image:
            pieces.append(label)
        elif label.strip():
            pieces.append(label.strip())
        index = cursor + 1
    return "".join(pieces)


def _emphasis(match: re.Match) -> str:
    """Testo interno di **grassetto** oppure __grassetto__."""
    return match.group(1) or match.group(2) or ""


def _normalize_newlines(content: str) -> str:
    """Uniforma gli a capo a \\n, così le regole successive non dipendono da Windows o Mac."""
    return content.replace("\r\n", "\n").replace("\r", "\n")


def _remove_html(text: str) -> str:
    """Toglie immagini e tag di formattazione. Il testo dentro i tag resta.
    <br> diventa uno spazio: un a capo dentro una cella spezzerebbe la riga della tabella.
    <TEMPLATE> e gli altri tag di esempio non sono in _FORMAT_TAG, quindi restano.
    """
    text = _BR.sub(" ", text)
    text = _HTML_IMAGE.sub("", text)
    text = _BLOCK_END.sub("\n", text)
    text = _FORMAT_TAG.sub("", text)
    text = _AUTOLINK.sub(r"\1", text)
    text = html.unescape(text).replace("\xa0", " ")
    return text.replace("\\#", "#").replace("\\|", "|")


def _remove_markdown_marks(text: str) -> str:
    """Toglie la formattazione markdown e lascia il testo utile per l'embedding."""
    text = linearize_tables(text)
    text = _strip_links(text)
    text = _TOC.sub("", text)
    text = _MACRO.sub("", text)
    text = _MENTION.sub("", text)
    text = _BOLD.sub(_emphasis, text)
    text = _STRIKE.sub(r"\1", text)
    text = _ITALIC_STAR.sub(r"\1", text)
    text = _ITALIC_UNDER.sub(r"\1", text)
    text = _INLINE_CODE.sub(r"\1", text)
    text = _BULLET_PATH.sub(r"- \1", text)
    text = _ATX.sub("", text)
    text = _QUOTE.sub("", text)
    text = _RULE.sub("", text)
    text = _CHECKBOX.sub("- ", text)
    return text


def _collapse_blank_space(text: str) -> str:
    """Ogni riga perde gli spazi doppi. Più a capo vuoti di fila diventano un solo a capo vuoto."""
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def clean_for_embedding(content: str) -> str:
    """Riduce il markdown di una pagina a testo piano, adatto all'embedding.

    L'ordine è obbligato:
    1. i blocchi di codice si mettono da parte, altrimenti un | o un * dentro un esempio verrebbero puliti
    2. l'HTML si toglie prima delle tabelle
    3. si pulisce il markdown, tabelle comprese
    4. il codice si rimette al suo posto
    """
    text = _normalize_newlines(content)
    text = _HTML_COMMENT.sub("", text)
    text = _drop_mermaid(text)
    text, fences = _extract_fences(text)
    text = _remove_html(text)
    text = _remove_markdown_marks(text)
    text = _collapse_blank_space(text)
    text = _restore_fences(text, fences)
    return _BLANK_LINES.sub("\n\n", text).strip()


def clean_file(output: Path, wiki_name: str | None) -> int:
    """Scrive embed_content per ogni pagina e ritorna quante sono cambiate.
    content non si modifica. Con --wiki si pulisce solo quella wiki.
    """
    if not output.is_file():
        raise FileNotFoundError(output)

    records = load_records(output)
    updated = 0
    for record in records:
        if not in_wiki(record, wiki_name):
            continue
        cleaned = clean_for_embedding(record.get("content") or "")
        if record.get("embed_content") == cleaned:
            continue
        record["embed_content"] = cleaned
        updated += 1

    save_records(output, records)
    return updated


def main() -> None:
    """Pulisce il JSONL già scaricato. content resta, embed_content viene scritto."""
    import argparse

    parser = argparse.ArgumentParser(description="Pulisce il testo delle wiki per l'embedding.")
    parser.add_argument("--output", default="output/wiki_pages.jsonl", help="JSONL prodotto da extract_wiki.py.")
    parser.add_argument("--wiki", default=None, help="Nome di una sola wiki. Se manca, pulisce tutte.")
    args = parser.parse_args()
    updated = clean_file(Path(args.output), args.wiki)
    print(f"Pagine pronte per l'embedding: {updated} -> {args.output}")


if __name__ == "__main__":
    main()