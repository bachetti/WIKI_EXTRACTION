"""Albero delle pagine wiki: path pubblici, nodi e indice [[_TOSP_]].
Una pagina il cui nome inizia con "(s)" è riservata e blocca anche i discendenti. 
"""
import re

TOSP_TAG = re.compile(r"\[\[\s*_TOSP_\s*\]\]", re.IGNORECASE)   # [[_TOSP_]] è il tag Azure DevOps "table of subpages": in wiki diventa l'elenco delle pagine figlie. 

def is_private(path: str) -> bool:                              # True se la pagina, o una cartella del suo path, è marcata "(s)" (non possiamo scaricarle)
    name = path.rstrip("/").split("/")[-1]
    return name.lower().startswith("(s)") or "/(s)" in path.lower()


def iter_public_paths(node: dict):
    path = node.get("path") or ""               # Recupera il path della pagina corrente.
    if path and is_private(path):               # Se la pagina è privata, esclude anche tutte le sue pagine figlie.
        return
    if path:
        yield path
    for child in node.get("subPages") or []:    # Scorre le pagine figlie e restituisce ricorsivamente i loro path pubblici.
        yield from iter_public_paths(child)

def _without_extra_spaces(path: str) -> str:            # ricostrusco il path togliendo gli spazi vuoti
    parts = [part.strip() for part in path.split("/") if part.strip()]
    cleaned = "/".join(parts)
    if path.startswith("/"):
        return "/" + cleaned
    return cleaned

def index_nodes(node: dict, found: dict[str, dict]) -> None:
    path = node.get("path") or ""                               # Recupera il path del nodo corrente.
    if path and is_private(path):                               # Se la pagina è privata, ignora sia la pagina sia tutto il suo ramo.
        return
    if path:                                                    # Indicizza il nodo usando il suo path originale.
        found[path] = node
        found.setdefault(_without_extra_spaces(path), node)
    for child in node.get("subPages") or []:                    # Visita ricorsivamente tutte le pagine figlie.
        index_nodes(child, found)

def page_title(path: str) -> str:                               # restituisce il titolo della pagina.
    return path.rstrip("/").split("/")[-1].strip()      

def tosp_list(node: dict | None) -> str:
    """Elenco markdown dei figli diretti, privati esclusi."""
    if not node:
        return ""
    children = []
    for child in node.get("subPages") or []:        # Scorre solo le pagine figlie dirette.
        path = child.get("path") or ""
        if not path or is_private(path):            # Ignora le pagine senza path o private.
            continue
        children.append((child.get("order") or 0, page_title(path), path,)) # Salva ordine, titolo e path della pagina.

    children.sort(key=lambda item: (item[0], item[1].lower()))                  # Ordina prima per "order" e, a parità di ordine, per titolo.
    return "\n".join(f"- {title} ({path})" for _, title, path in children)      # Crea l'elenco Markdown nel formato "- Titolo (path)".

def expand_tosp(content: str, node: dict | None) -> str:   # Sostituisce ogni [[_TOSP_]] con l'elenco dei figli di node
    if not TOSP_TAG.search(content):
        return content
    return TOSP_TAG.sub(tosp_list(node), content)
