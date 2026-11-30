"""Client minimale per scaricare dati dalle wiki di Azure DevOps.

Flusso:
1. from_settings() legge la configurazione e ottiene un token OAuth.
2. Il client usa il token per chiamare le REST API della wiki.
3. I metodi get_* restituiscono l'elenco wiki, l'albero o una pagina.
"""
import json
import os
from pathlib import Path
from urllib.parse import quote
import msal
import requests
from dotenv import load_dotenv


DEVOPS_SCOPE = "499b84ac-1321-427f-aa17-267ca6975798/.default"                     # Scope Azure DevOps: richiede i permessi già concessi all'app.
API_VERSION = "7.1-preview.1"
DEFAULT_APPSETTINGS = Path(__file__).resolve().parent / "appsettings.json"         # Configurazione predefinita

def get_access_token(tenant_id: str, client_id: str, client_secret: str,) -> str:  # Ottiene un token OAuth tramite il flusso client credentials.
    app = msal.ConfidentialClientApplication(
        client_id,
        authority=f"https://login.microsoftonline.com/{tenant_id}",
        client_credential=client_secret,)
    result = app.acquire_token_for_client(scopes=[DEVOPS_SCOPE]) 
    token = result.get("access_token")
    if not token:
        message = (result.get("error_description") or result.get("error") or "token non ottenuto")  # visualizzazione erorre in case di problemi con il token
        raise RuntimeError(message)
    return token


class WikiClient:
    """Client autenticato per un progetto Azure DevOps."""
    def __init__(self, organization: str, project: str, access_token: str):
        self.organization = organization
        self.project = project
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {access_token}"

    @classmethod
    def from_settings(cls) -> "WikiClient":                                                         # Legge la configurazione e crea un client autenticato.
        load_dotenv()
        settings = _load_appsettings()
        devops = settings.get("DevOps") or {}
        azure_ad = settings.get("AzureAd") or {}
        tenant_id = _pick("AZURE_TENANT_ID", azure_ad.get("TenantId"))
        client_id = _pick("AZURE_CLIENT_ID", devops.get("ClientId"))
        client_secret = _pick("AZURE_CLIENT_SECRET", devops.get("Token"))
        organization = _pick("AZURE_DEVOPS_ORGANIZATION", devops.get("Organization"), "MEIDevFactory",)
        project = _pick("AZURE_DEVOPS_PROJECT", None, "RnD")
        token = get_access_token(tenant_id, client_id, client_secret)                               # estraggo il token di accesso
        return cls(organization, project, token)

    @property
    def _wikis_url(self) -> str:  # URL di base per le wiki
        return (f"https://dev.azure.com/{self.organization}/{self.project}"
            "/_apis/wiki/wikis")

    def _pages_url(self, wiki_identifier: str) -> str:                                              # URL delle pagine della wiki indicata per nome o ID
        wiki_id = quote(wiki_identifier, safe="")
        return f"{self._wikis_url}/{wiki_id}/pages"

    def get_wiki_list(self) -> list[dict]:                                                          # Restituisce l'elenco delle wiki
        url = f"{self._wikis_url}?api-version={API_VERSION}"
        # Azure DevOps inserisce la lista nel campo "value".
        return self._get(url).get("value") or []

    def get_wiki_page_tree(self, wiki_identifier: str) -> dict:                                     # Restituisce l'albero completo delle pagine della wiki
        url = (f"{self._pages_url(wiki_identifier)}"                                                # Full include anche le sottopagine, nel campo "subPages".
            f"?path=/&recursionLevel=Full&api-version={API_VERSION}")
        return self._get(url)

    def get_wiki_page(self, wiki_identifier: str, page_path: str,) -> dict | None:                  # Restituisce una pagina con il markdown, oppure None se assente.
        encoded_path = quote(page_path, safe="")
        url = (f"{self._pages_url(wiki_identifier)}"
            f"?path={encoded_path}&includeContent=True&api-version={API_VERSION}")

        # Solo per questo metodo un 404 indica una pagina assente.
        response = self._request(url, allow_404=True)
        return None if response.status_code == 404 else response.json()

    def get_page_modified_at(self, repository_id: str, git_item_path: str) -> str | None:
        """Data dell'ultimo commit del file della pagina. None se Git non ha commit per quel path."""
        repository = quote(repository_id, safe="")
        item_path = quote(git_item_path, safe="")
        url = (
            f"https://dev.azure.com/{self.organization}/{self.project}"
            f"/_apis/git/repositories/{repository}/commits"
            f"?searchCriteria.itemPath={item_path}&searchCriteria.$top=1&api-version=7.1")
        commits = self._get(url).get("value") or []
        if not commits:
            return None
        committer = commits[0].get("committer") or {}
        return committer.get("date")

    def _get(self, url: str) -> dict:                                                               # Esegue un GET e restituisce il JSON.
        return self._request(url).json()

    def _request(self, url: str, allow_404: bool = False) -> requests.Response:
        """Esegue un GET e gestisce gli errori HTTP. Un timeout di Azure viene ripetuto."""
        attempts = 3
        for attempt in range(attempts):
            try:
                response = self.session.get(url, timeout=60)
                break
            except requests.exceptions.Timeout:
                if attempt == attempts - 1:
                    raise
                print(f"Azure non ha risposto, riprovo ({attempt + 1}/{attempts})", flush=True)

        if not response.ok and not (allow_404 and response.status_code == 404):
            raise RuntimeError(f"{response.status_code} {url}\n{response.text[:500]}")
        return response

def _load_appsettings() -> dict:                                                                    # Legge il file di configurazione
    raw_path = os.environ.get("APPSETTINGS_PATH", "").strip()                                       # APPSETTINGS_PATH permette di usare un file diverso da quello predefinito.
    path = Path(raw_path) if raw_path else DEFAULT_APPSETTINGS
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _pick(env_name: str, file_value: str | None, default: str | None = None,) -> str:
    """Sceglie un valore da ambiente, file o default, in quest'ordine."""
    env_value = os.environ.get(env_name, "").strip()
    if env_value:
        return env_value
    if file_value and str(file_value).strip():
        return str(file_value).strip()
    if default:
        return default
    # Senza un valore disponibile, la configurazione è incompleta.
    raise RuntimeError(f"Manca {env_name}. Lo script lo cerca in {DEFAULT_APPSETTINGS}.")   