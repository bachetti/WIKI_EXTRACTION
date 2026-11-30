"""Espande {{child_pages}} e {{include}} nel testo già scaricato.
{{child_pages}} incolla le pagine sotto una radice. {{include(Nome)}} incolla una pagina sola, e espande anche le macro che trova lì.
"""
import re
from pathlib import Path
from wiki_jsonl import in_wiki, load_records, save_records
from wiki_tree import expand_tosp, index_nodes
CHILD_PAGES = re.compile(r"\{\{\s*child_pages(?:\(([^)]*)\))?\s*\}\}", re.IGNORECASE)
INCLUDE_PAGE = re.compile(r"\{\{\s*include\(([^)]*)\)\s*\}\}", re.IGNORECASE)

def _child_pages_args(raw: str | None) -> tuple[str | None, int | None]:
    """Legge gli argomenti di {{child_pages(...)}}.
    Un pezzo senza "=" è il nome della pagina radice. 
    "depth=N" è quanto scendere. 
    Gli altri "chiave=valore" e un depth non numerico si ignorano.
    Senza argomenti: nome None (si parte dalla pagina corrente) e depth None (si scende fino in fondo).
    """
    name = None
    depth = None
    
    if not raw:                         # raw è il testo dentro le parentesi: manca in {{child_pages}}
        return name, depth              # Senza argomenti non c'è niente da leggere
    
    for part in raw.split(","):         # ogni pezzo separato dalla virgola è un argomento.
        part = part.strip()
        if not part:                    # Una virgola doppia, come in "Backup,, depth=2", produce un pezzo vuoto e quel pezzo non significa nulla.
            continue
        if part.lower().startswith("depth="):  
            try:
                depth = int(part.split("=", 1)[1].strip())       # int("abc") fallisce: il try serve perché un depth scritto male non deve bloccare il resto della pagina.   
            except ValueError:
                continue
        # "Backup" non contiene "=" ed è il nome della radice; "ordine=3" contiene "=" ma non è depth, quindi si ignora.
        elif "=" not in part:
            # Se il tag ha due nomi, per esempio {{child_pages(Backup, Guide)}}, resta l'ultimo perché sovrascrive il precedente.
            name = part
    # "Backup, depth=2" esce come ("Backup", 2): i figli si prendono da Backup e ci si ferma al secondo livello.
    return name, depth


def _page_named(current: str, name: str, pages: dict[str, str]) -> str | None:
    """Trova il path della pagina chiamata name, partendo da current.
    Prima prova current/name. Poi una discendente con quel titolo, la meno profonda.
    """
    wanted = name.strip().lower()
    # Prima ipotesi: la pagina è la figlia diretta. "/Prodotti/Backup" più "Guida" diventa "/Prodotti/Backup/Guida".
    direct = current.rstrip("/") + "/" + name.strip()
    for path in pages:
        if path.lower() == direct.lower():          # Si scorrono i path già scaricati per vedere se quella figlia diretta esiste davvero.
            return path
    # Prefisso dei soli discendenti: "/Prodotti/Backup" diventa "/prodotti/backup/", così "/prodotti/backup-vecchio" resta fuori.
    prefix = current.rstrip("/").lower() + "/"

    # Seconda prova: pagine sotto current il cui ultimo pezzo è il nome cercato, per esempio "/Prodotti/Backup/Guida".
    under = [
        path for path in pages
        if path.lower().startswith(prefix) and path.rstrip("/").split("/")[-1].lower() == wanted
    ]
    # Una discendente basta: non si cerca lo stesso nome in altri rami della wiki.
    if under:
        # Meno barre vuol dire pagina meno profonda: tra "/Prodotti/Guida" e "/Prodotti/Backup/Guida" vince la prima.
        return sorted(under, key=lambda path: path.count("/"))[0]
    # Terza prova: lo stesso titolo in qualunque ramo, sempre guardando solo l'ultimo pezzo del path.
    candidates = [
        path for path in pages
        if path.rstrip("/").split("/")[-1].lower() == wanted
    ]
    
    if not candidates:              # Nessun path termina con quel nome: il chiamante lascerà il tag scritto com'è.
        return None

    def closeness(path: str) -> tuple[int, int]:        # Misura quanto un candidato è vicino a current confrontando i pezzi del path da sinistra verso destra.
        shared = 0                                      # Conta i pezzi iniziali uguali; cresce solo finché current e il candidato coincidono.
        for left, right in zip(current.lower().split("/"), path.lower().split("/")):    # zip accoppia i pezzi nella stessa posizione: "/Prodotti/Backup" con "/Prodotti/Mail" coincide solo su "Prodotti".
            if left != right:       # Al primo pezzo diverso ci si ferma, perché i pezzi più a destra non rendono le pagine più vicine.
                break
            shared += 1
        
        return (-shared, path.count("/"))           # Il meno davanti a shared fa vincere chi condivide più pezzi; a parità vince chi ha meno barre, cioè la pagina meno profonda.
    
    return sorted(candidates, key=closeness)[0]     # Mette il candidato più vicino in prima posizione e lo restituisce.


def _descendants(root: str, children: dict[str, list[str]], depth: int | None) -> list[str]:
    """Path sotto root, in ordine. depth=1 solo i figli, None tutto l'albero."""
    found: list[str] = []
    def walk(path: str, level: int) -> None:    # path è la pagina di cui si leggono i figli; level è la profondità di quei figli, e i figli diretti di root sono il livello 1.
        for child in children.get(path, []):    # Legge i figli diretti di path; se path non ha figli, la lista è vuota e il ciclo non gira.
            found.append(child)                 # Il figlio entra nell'elenco prima dei suoi nipoti, così nel testo resta il genitore e poi chi sta sotto.
            # depth vuoto scende sempre; depth=1 si ferma ai figli diretti perché 1 < 1 è falso; depth=2 arriva fino ai nipoti.
            if depth is None or level < depth:
                # I figli di questo figlio stanno un livello più sotto, quindi la visita riparte con level + 1.
                walk(child, level + 1)

    walk(root, 1)        # Parte dalla radice e considera i suoi figli come primo livello.
    return found         # Con depth=1 la lista contiene solo i figli diretti; con depth vuoto contiene ogni pagina sotto root.


def _without_child_pages(content: str) -> str:
    """Toglie i tag {{child_pages}} dal testo che sta per essere incollato.
    Ogni pagina espande il proprio tag quando tocca a lei. Lasciarlo nel testo incollato lo rigenererebbe anche dentro il genitore.
    """
    return CHILD_PAGES.sub("", content).strip() # Cancella {{child_pages}} dal testo del figlio: quel tag si espande sulla pagina del figlio, e nel padre i discendenti arrivano già come blocchi separati.

def expand_child_pages(page_path: str, content: str, pages: dict[str, str], children: dict[str, list[str]]) -> str:
    """Sostituisce {{child_pages}} con il testo delle pagine sotto la radice.
    Con un nome, la radice è la pagina trovata da _page_named; se non esiste il tag resta scritto. Senza nome, la radice è la pagina corrente.
    """
    def replace(match: re.Match) -> str:        # Viene chiamata una volta per ogni {{child_pages}}: match.group(0) è il tag intero, match.group(1) sono gli argomenti.
        # Da "Backup, depth=2" ricava il nome Backup e il limite 2; senza parentesi entrambi restano None.
        name, depth = _child_pages_args(match.group(1))      # Se il tag non nomina una pagina, i figli si prendono dalla pagina che contiene il tag.
    
        root = page_path
        # Il tag nomina una radice, per esempio {{child_pages(Backup)}}, quindi bisogna trovare il suo path.
        if name:
            # Cerca "Backup" partendo dalla pagina corrente, prima come figlia diretta e poi nel resto della wiki.
            found = _page_named(page_path, name, pages)
            # La pagina non è nel file scaricato: si rimette il tag originale, così si vede che non è stato espanso.
            if found is None:
                return match.group(0)
            # I discendenti si cercano sotto la pagina trovata, non sotto la pagina che conteneva il tag.
            root = found
        # Un pezzo di testo per ogni discendente, nello stesso ordine in cui _descendants li ha visitati.
        chunks = [
            _without_child_pages(pages.get(path, ""))                 # Prende il testo originale di quel path e gli toglie i {{child_pages}}, così non restano tag dentro il blocco incollato.
            for path in _descendants(root, children, depth)]
        return "\n\n".join(chunk for chunk in chunks if chunk)        # Le pagine vuote si saltano, altrimenti tra un blocco e l'altro resterebbero righe bianche in più; gli altri si uniscono con una riga bianca.
    # Sostituisce ogni tag con il testo restituito da replace e restituisce la pagina completa.
    return CHILD_PAGES.sub(replace, content)


def expand_child_pages_file(output: Path, wiki_name: str | None) -> int:
    """Applica expand_child_pages a ogni record del JSONL e riscrive il file.
    L'albero padre/figli si ricostruisce dai path. I fratelli restano nell'ordine in cui compaiono nel file, che è l'ordine del download.
    """
    records = load_records(output)                                                   # Carica tutte le pagine del JSONL; l'albero si ricostruisce da qui, senza richiamare la API.
    selected = [record for record in records if in_wiki(record, wiki_name)]          # Con un nome di wiki tiene solo quella; senza nome tiene tutte le pagine del file.
    
    pages = {record.get("path") or "": record.get("content") or "" for record in selected}  # Dizionario path -> testo originale, usato per incollare i figli; il testo espanso non rientra in questo dizionario.
    appearance = {path: index for index, path in enumerate(pages)}                          # Ricorda la posizione di ogni path nel file: i fratelli vanno rimessi in quell'ordine, che è l'ordine del download.
    children: dict[str, list[str]] = {path: [] for path in pages}                           # Prepara una lista vuota di figli per ogni path; le liste si riempiono nel ciclo successivo.
    # Il file non ha un campo padre: il padre si ricava dal path, togliendo l'ultimo pezzo.
    for path in pages:
        parent = path.rsplit("/", 1)[0]             # "/Prodotti/Backup/Guida" ha come padre "/Prodotti/Backup", perché rsplit("/", 1) taglia solo all'ultima barra.
        if parent in children:                      # Il padre entra nell'albero solo se anche lui è una pagina scaricata; un path il cui padre manca resta senza collegamento.
            children[parent].append(path)
    
    for kids in children.values():                  # I fratelli vanno ordinati come nel file, perché l'ordine di append dipende dall'ordine in cui il ciclo ha letto i path.
        kids.sort(key=lambda path: appearance[path])

    updated = 0
    
    for record in records:                          # Si visita ogni record del file, anche quelli di altre wiki, così il salvataggio finale riscrive il file intero.
        if not in_wiki(record, wiki_name):          # Una pagina di un'altra wiki non si espande e il suo content resta quello letto dal file.
            continue
        path = record.get("path") or ""             # Path della pagina che contiene il tag; se il campo manca si usa una stringa vuota.
        content = expand_child_pages(path, record.get("content") or "", pages, children)        # Sostituisce i {{child_pages}} usando il testo originale dei figli e l'albero appena ricostruito.
        if content != record.get("content"):        # Si scrive nel record solo se l'espansione ha cambiato il testo, così updated conta le pagine davvero modificate.
            record["content"] = content
            updated += 1
    save_records(output, records)                   # Riscrive tutto il JSONL, pagine non toccate comprese, perché save_records sostituisce l'intero file.
    return updated

def _include_name_variants(raw: str) -> list[str]:
    """Varianti del nome passato a {{include}}, da provare in ordine.
    In wiki il nome può avere "\\#", "#", una "~" iniziale, o spazi al posto degli underscore del path reale. Si provano tutte, senza duplicati.
    """
    
    variants: list[str] = []            # Nomi da provare in ordine: vince la prima variante che corrisponde a un path reale.
    for name in (raw, raw.replace("\\#", "").replace("#", ""), raw.strip("~"), raw.replace(" ", "_")):  # Prova il nome com'è, senza #, senza ~ iniziale e con gli spazi già diventati underscore.
        # Pulisce spazi e ~ rimasti ai bordi, perché nel path salvato quei caratteri non ci sono.
        name = name.strip().strip("~").strip()
        if name and name not in variants:               # Aggiunge la variante solo se contiene qualcosa e se non è già stata messa in lista.
            variants.append(name)
        underscored = name.replace(" ", "_")            # Prepara anche la stessa variante con gli spazi sostituiti da underscore, perché nel path spesso il titolo è scritto così.
        if underscored and underscored not in variants: # La aggiunge subito dopo, sempre evitando i duplicati, così si prova prima la forma con gli spazi e poi quella con gli underscore.
            variants.append(underscored)
    return variants                                     # L'ordine della lista è l'ordine dei tentativi di _page_named.

def _expand_includes(page_path: str, content: str, pages: dict[str, str], stack: set[str]) -> str:
    """Sostituisce {{include}} con il testo della pagina, e espande anche lì.
    stack è la catena delle include aperte. Se il nome non si trova, o se la pagina è già nella catena, il tag resta: un ciclo non deve riscrivere all'infinito.
    """
    # Viene chiamata una volta per ogni {{include}}; match.group(1) è il nome scritto dentro le parentesi.
    def replace(match: re.Match) -> str:
        found = None                                                # Path della pagina da incollare; resta None finché una variante del nome non trova un path.
        for variant in _include_name_variants(match.group(1)):      # Prova le varianti in ordine: nome originale, senza #, senza ~, con gli underscore al posto degli spazi.
            found = _page_named(page_path, variant, pages)          # Cerca quella variante con la stessa regola dei nomi di {{child_pages}}: figlia diretta, poi discendente, poi il resto della wiki.
            if found:                       # La prima variante che trova un path ferma la ricerca: le successive non si provano.
                break
        if not found or found in stack:     # Il nome non esiste, oppure la pagina è già nella catena delle include aperte: si lascia il tag, così un ciclo non continua all'infinito.
            return match.group(0)
        stack.add(found)                    # Segna la pagina come aperta prima di leggerne il testo, così un include interno che ripunta a lei viene riconosciuto.
        try:
            return _expand_includes(found, pages.get(found, ""), pages, stack).strip()  # Incolla il testo di found e, dentro quello, espande anche i suoi {{include}}; strip toglie gli a capo ai bordi del blocco.
        finally:
            stack.remove(found)                 # La toglie dalla catena al ritorno, così un include fratello, fuori da questo ramo, può includere la stessa pagina.
    return INCLUDE_PAGE.sub(replace, content)   # Sostituisce ogni {{include}} con il testo restituito da replace.


def expand_includes_file(output: Path, wiki_name: str | None) -> tuple[int, int]:
    """Espande gli include nel JSONL. Ritorna (pagine cambiate, tag rimasti).
    Un tag resta quando la pagina inclusa non esiste o chiuderebbe un ciclo.
    """
    
    records = load_records(output)          # Carica tutte le pagine; anche qui l'espansione usa il testo già presente nel file.
    pages = {
        record.get("path") or "": record.get("content") or ""       # path -> testo originale della sola wiki richiesta: l'include cerca la pagina dentro questo dizionario.
        for record in records
        if in_wiki(record, wiki_name)}
    
    updated = 0                             # Conta le pagine il cui testo cambia dopo aver sostituito gli include.
    
    for record in records:                  # Si visita ogni record perché alla fine il file va riscritto per intero.
        if not in_wiki(record, wiki_name):  # Le pagine delle altre wiki restano intatte.
            continue                        # Path della pagina che contiene gli include.
        path = record.get("path") or ""
        content = _expand_includes(path, record.get("content") or "", pages, {path})        # La catena parte già con la pagina corrente, così un {{include}} che punta a se stessa si ferma subito.
        
        if content != record.get("content"):        # Aggiorna il record solo quando almeno un include è stato sostituito.
            record["content"] = content
            updated += 1

    save_records(output, records)                   # Scrive nel file sia le pagine espanse sia quelle lasciate com'erano.
    remaining = sum(len(INCLUDE_PAGE.findall(record.get("content") or "")) for record in records)       # Conta i {{include}} ancora visibili in tutto il file: sono pagine mancanti o cicli, anche fuori dalla wiki scelta.
    return updated, remaining       # Il primo numero sono le pagine modificate, il secondo sono i tag che non si sono potuti espandere.


def expand_saved_file(client, output: Path, wiki_name: str | None) -> int:
    """Riespande [[_TOSP_]] su un JSONL già scaricato.
    A differenza degli altri passaggi, rilegge l'albero dalla API: l'elenco dei figli e il campo order stanno lì, non nel file.
    """
    records = load_records(output)  # Legge le pagine già salvate: il loro testo si aggiorna, ma l'elenco dei figli si rilegge dalla API.
    trees: dict[str, dict[str, dict]] = {}      # Memorizza l'albero di ogni wiki alla prima pagina incontrata, così le pagine successive della stessa wiki non ripetono la chiamata.
    updated = 0             # Conta le pagine in cui [[_TOSP_]] ha cambiato il testo.

    for record in records:      # Una pagina del file alla volta.
        identifier = record.get("wiki") or ""       # Nome della wiki di questo record; serve sia per filtrare sia per chiedere l'albero giusto alla API.
        if not in_wiki(record, wiki_name):          # Le altre wiki non si toccano.
            continue
        if identifier not in trees:                 # La prima pagina di una wiki scarica l'albero; le successive trovano identifier già presente e riusano nodes.
            nodes: dict[str, dict] = {}             # Dizionario path -> nodo, vuoto finché index_nodes non lo riempie con l'albero ricevuto.
            index_nodes(client.get_wiki_page_tree(identifier), nodes)       # Chiede alla API l'albero di questa wiki, con figli e order, e lo copia in nodes
            trees[identifier] = nodes                # Conserva l'albero per tutte le pagine successive della stessa wiki.
        path = record.get("path") or ""             # Path della pagina il cui [[_TOSP_]] va sostituito.
        content = expand_tosp(record.get("content") or "", trees[identifier].get(path)) # expand_tosp usa il nodo di questo path; se il path non è nell'albero, get restituisce None e il testo resta da gestire a expand_tosp.
        
        if content != record.get("content"):        # Scrive il nuovo testo solo se [[_TOSP_]] è stato davvero sostituito.
            record["content"] = content
            updated += 1
    
    save_records(output, records)       # Riscrive il JSONL completo con i [[_TOSP_]] già sostituiti.
    return updated # Numero di pagine il cui testo è cambiato.