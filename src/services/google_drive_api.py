"""
Service Google Drive basé sur le serveur MCP officiel Google Workspace (drivemcp).

Conserve exactement la même façade publique et les mêmes contrats de retour que
l'ancienne implémentation REST afin que src/tools/drive_tools.py, src/tools/mail_tools.py
et OrchestratorAgent fonctionnent sans aucune modification.
"""

from __future__ import annotations

import asyncio
import base64
import mimetypes
import os
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from src.core.config import get_settings
from src.core.dependencies import get_mcp_client_service
from src.core.exceptions import GoogleAPIError
from src.utils import get_logger

if TYPE_CHECKING:
    from src.services.google_mcp_client import GoogleMCPClientService

logger = get_logger(__name__)

# Formats riches pris en charge nativement par l'outil MCP read_file_content
_MCP_READ_SUPPORTED_MIMES = (
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.",
    "application/vnd.oasis.opendocument.",
    "application/x-vnd.oasis.opendocument.text",
    "application/vnd.google-apps.spreadsheet",
    "application/vnd.google-apps.presentation",
)


class GoogleDriveService:
    """
    Gère les opérations Google Drive des agents IA via le serveur MCP officiel drivemcp.
    """

    def __init__(
        self,
        credentials_path: Optional[str] = None,
        token_path: Optional[str] = None,
        mcp_client: Optional[GoogleMCPClientService] = None,
    ) -> None:
        """
        Initialise le service Drive MCP.

        Les paramètres credentials_path et token_path sont conservés par compatibilité
        avec les appelants existants ; l'authentification réelle est déléguée à GoogleMCPClientService.
        """
        settings = get_settings()
        self.credentials_path: str = credentials_path or settings.GOOGLE_MCP_CREDENTIALS_PATH
        self.token_path: str = token_path or settings.GOOGLE_MCP_TOKEN_PATH
        self._mcp_client: Optional[GoogleMCPClientService] = mcp_client
        self._lock = asyncio.Lock()

        logger.debug("GoogleDriveService (MCP) initialisé.")

    def _get_mcp_client(self) -> GoogleMCPClientService:
        """Récupère le client MCP injecté ou le singleton du registre de dépendances."""
        if self._mcp_client is not None:
            return self._mcp_client
        try:
            return get_mcp_client_service()
        except RuntimeError as e:
            logger.error(f"Client MCP non initialisé dans le registre : {e}")
            raise GoogleAPIError(f"Service MCP Google non initialisé : {e}")

    @staticmethod
    def _escape_query(value: str) -> str:
        """Échappe les apostrophes pour les clauses de requête Drive search_files."""
        return value.replace("\\", "\\\\").replace("'", "\\'")

    @staticmethod
    def _extract_file_obj(result: Dict[str, Any]) -> Dict[str, Any]:
        """Extrait le dictionnaire représentant un fichier depuis la réponse MCP."""
        nested = result.get("file")
        if isinstance(nested, dict):
            return nested
        return result

    @staticmethod
    def _decode_base64_utf8(encoded: str) -> str:
        """Décode un contenu base64 renvoyé par download_file_content en texte UTF-8 propre."""
        if not encoded:
            return ""
        raw_bytes = base64.b64decode(encoded)
        return raw_bytes.decode("utf-8-sig")

    @staticmethod
    def _read_file_bytes_sync(file_path: str) -> bytes:
        """Lit un fichier binaire local (appelé via asyncio.to_thread)."""
        with open(file_path, "rb") as f:
            return f.read()

    async def authenticate(self) -> None:
        """
        Valide l'authentification OAuth 2.0 MCP via GoogleMCPClientService.
        """
        mcp_client = self._get_mcp_client()
        await mcp_client.authenticate()
        logger.info("Authentification Google Drive (MCP) validée.")

    async def find_file_or_folder(
        self,
        name: str,
        mime_type: Optional[str] = None,
        parent_id: Optional[str] = None,
    ) -> Optional[str]:
        """
        Recherche un fichier ou un dossier par son nom exact dans Google Drive via MCP.
        """
        async with self._lock:
            mcp_client = self._get_mcp_client()
            escaped_name = self._escape_query(name)
            query = f"title = '{escaped_name}' and trashed = false"
            if mime_type:
                query += f" and mimeType = '{self._escape_query(mime_type)}'"
            if parent_id:
                query += f" and parentId = '{self._escape_query(parent_id)}'"

            logger.debug(f"Recherche Google Drive (MCP) avec la requête : {query}")

            try:
                result = await mcp_client.call_tool(
                    "drive",
                    "search_files",
                    {
                        "query": query,
                        "pageSize": 1,
                        "excludeContentSnippets": True,
                    },
                )
                items = result.get("files", [])
                if not items or not isinstance(items, list):
                    return None
                first = items[0]
                return str(first.get("id")) if isinstance(first, dict) and first.get("id") else None
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la recherche Drive (MCP) pour '{name}' : {e}")
                raise GoogleAPIError(f"Recherche Drive échouée : {e}")

    async def create_folder(self, folder_name: str, parent_id: Optional[str] = None) -> str:
        """
        Crée un nouveau dossier sur Google Drive via MCP et retourne son ID.
        """
        async with self._lock:
            mcp_client = self._get_mcp_client()
            payload: Dict[str, Any] = {
                "title": folder_name,
                "contentMimeType": "application/vnd.google-apps.folder",
            }
            if parent_id:
                payload["parentId"] = parent_id

            try:
                result = await mcp_client.call_tool(
                    "drive",
                    "create_file",
                    payload,
                    auto_approve_elicitation=True,
                )
                file_obj = self._extract_file_obj(result)
                folder_id = str(file_obj.get("id", ""))
                if not folder_id:
                    raise GoogleAPIError(f"Réponse MCP create_file dossier sans ID : {result}")
                logger.info(f"Dossier '{folder_name}' créé avec succès via MCP (ID: {folder_id}).")
                return folder_id
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la création du dossier '{folder_name}' (MCP) : {e}")
                raise GoogleAPIError(f"Création de dossier échouée : {e}")

    async def download_file_content(self, file_id: str) -> str:
        """
        Télécharge le contenu textuel brut d'un fichier hébergé sur Drive (ex: .md, .txt) via MCP.
        Sert à l'étape 'Read' de la mécanique Read-Rewrite-Replace (Main Courante).
        """
        async with self._lock:
            mcp_client = self._get_mcp_client()
            logger.debug(f"Téléchargement (MCP) du fichier ID {file_id}...")
            try:
                result = await mcp_client.call_tool(
                    "drive",
                    "download_file_content",
                    {"fileId": file_id},
                )
                encoded = result.get("content", "")
                if not isinstance(encoded, str):
                    raise GoogleAPIError(f"Format de contenu inattendu pour le fichier {file_id}.")
                content = self._decode_base64_utf8(encoded)
                logger.info(f"Contenu du fichier {file_id} téléchargé avec succès via MCP.")
                return content
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur de téléchargement (MCP) pour le fichier {file_id} : {e}")
                raise GoogleAPIError(f"Téléchargement Drive échoué : {e}")

    async def search_files_by_content(
        self,
        query_string: str,
        limit: int = 3,
        excluded_prefixes: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Recherche plein texte dans Google Drive via MCP.
        Normalise la sortie (id, name, mimeType, webViewLink) pour compatibilité stricte avec drive_tools.py.
        """
        async with self._lock:
            mcp_client = self._get_mcp_client()
            escaped_q = self._escape_query(query_string)
            query = f"fullText contains '{escaped_q}' and trashed = false"

            if excluded_prefixes:
                for prefix in excluded_prefixes:
                    query += f" and not title contains '{self._escape_query(prefix)}'"

            logger.debug(f"Recherche plein texte Drive (MCP) : {query}")

            try:
                result = await mcp_client.call_tool(
                    "drive",
                    "search_files",
                    {
                        "query": query,
                        "pageSize": limit,
                        "orderBy": "modifiedTime desc",
                        "excludeContentSnippets": True,
                    },
                )
                raw_files = result.get("files", [])
                if not isinstance(raw_files, list):
                    return []

                normalized: List[Dict[str, Any]] = []
                for f in raw_files:
                    if not isinstance(f, dict):
                        continue
                    normalized.append(
                        {
                            "id": str(f.get("id", "")),
                            "name": f.get("title") or f.get("name") or "",
                            "mimeType": f.get("mimeType", ""),
                            "webViewLink": f.get("viewUrl") or f.get("webViewLink") or "",
                        }
                    )
                return normalized
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la recherche plein texte Drive (MCP) : {e}")
                raise GoogleAPIError(f"Recherche plein texte échouée : {e}")

    async def get_file_text_content(self, file_id: str, mime_type: str) -> str:
        """
        Exporte (Google Docs), télécharge (texte brut/.md) ou extrait (PDF/Office via read_file_content)
        le contenu textuel d'un fichier Drive via MCP.
        """
        async with self._lock:
            mcp_client = self._get_mcp_client()
            try:
                if "application/vnd.google-apps.document" in mime_type:
                    result = await mcp_client.call_tool(
                        "drive",
                        "download_file_content",
                        {"fileId": file_id, "exportMimeType": "text/plain"},
                    )
                    return self._decode_base64_utf8(str(result.get("content", "")))

                if "text/plain" in mime_type or "text/markdown" in mime_type:
                    result = await mcp_client.call_tool(
                        "drive",
                        "download_file_content",
                        {"fileId": file_id},
                    )
                    return self._decode_base64_utf8(str(result.get("content", "")))

                if any(mime_type.startswith(prefix) for prefix in _MCP_READ_SUPPORTED_MIMES):
                    result = await mcp_client.call_tool(
                        "drive",
                        "read_file_content",
                        {"fileId": file_id},
                    )
                    return str(result.get("fileContent", ""))

                raise ValueError(f"Type de fichier non supporté pour l'extraction : {mime_type}")
            except ValueError:
                raise
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur d'extraction de texte (MCP) pour {file_id} : {e}")
                raise GoogleAPIError(f"Extraction de texte échouée : {e}")

    async def create_google_doc(
        self,
        title: str,
        html_content: str,
        parent_id: Optional[str] = None,
    ) -> Dict[str, str]:
        """
        Crée un document Google Docs formaté à partir de code HTML via MCP.
        """
        async with self._lock:
            mcp_client = self._get_mcp_client()
            logger.debug(f"Création (MCP) du Google Doc '{title}'...")

            payload: Dict[str, Any] = {
                "title": title,
                "textContent": html_content,
                "contentMimeType": "text/html",
                "disableConversionToGoogleType": False,
            }
            if parent_id:
                payload["parentId"] = parent_id

            try:
                result = await mcp_client.call_tool(
                    "drive",
                    "create_file",
                    payload,
                    auto_approve_elicitation=True,
                )
                file_obj = self._extract_file_obj(result)
                doc_id = str(file_obj.get("id", ""))
                doc_link = str(file_obj.get("viewUrl") or file_obj.get("webViewLink") or "")
                if not doc_id:
                    raise GoogleAPIError(f"Réponse MCP create_file Google Doc sans ID : {result}")
                logger.info(f"Document '{title}' créé avec succès via MCP (ID: {doc_id}).")
                return {"id": doc_id, "link": doc_link}
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la création du Google Doc (MCP) : {e}")
                raise GoogleAPIError(f"Création de document échouée : {e}")

    async def update_file_content(self, file_id: str, new_content: str) -> bool:
        """
        Écrase intégralement le contenu d'un fichier texte/blob existant sur Drive
        via MCP upload_file_revision (utilisé pour la Main Courante).
        """
        async with self._lock:
            mcp_client = self._get_mcp_client()
            logger.debug(f"Mise à jour (MCP) du fichier ID {file_id}...")

            payload: Dict[str, Any] = {
                "fileId": file_id,
                "textContent": new_content,
                "contentMimeType": "text/plain",
            }

            try:
                await mcp_client.call_tool(
                    "drive",
                    "upload_file_revision",
                    payload,
                    auto_approve_elicitation=True,
                )
                logger.info(f"Fichier {file_id} écrasé et mis à jour avec succès via MCP.")
                return True
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la mise à jour (MCP) du fichier {file_id} : {e}")
                raise GoogleAPIError(f"Mise à jour Drive échouée : {e}")

    async def upload_physical_file(
        self,
        file_path: str,
        parent_id: Optional[str] = None,
    ) -> Optional[str]:
        """
        Uploade un fichier physique local (ex: pièce jointe e-mail) vers Google Drive via MCP
        en conservant son type MIME d'origine (disableConversionToGoogleType=True).
        """
        async with self._lock:
            mcp_client = self._get_mcp_client()
            filename = os.path.basename(file_path)
            mime_type, _ = mimetypes.guess_type(file_path)
            if mime_type is None:
                mime_type = "application/octet-stream"

            logger.debug(f"Début de l'upload (MCP) vers Drive : '{filename}' (Type: {mime_type})...")

            try:
                raw_bytes = await asyncio.to_thread(self._read_file_bytes_sync, file_path)
                b64_content = base64.b64encode(raw_bytes).decode("ascii")

                payload: Dict[str, Any] = {
                    "title": filename,
                    "base64Content": b64_content,
                    "contentMimeType": mime_type,
                    "disableConversionToGoogleType": True,
                }
                if parent_id:
                    payload["parentId"] = parent_id

                result = await mcp_client.call_tool(
                    "drive",
                    "create_file",
                    payload,
                    auto_approve_elicitation=True,
                )
                file_obj = self._extract_file_obj(result)
                uploaded_id = file_obj.get("id")
                logger.info(f"Fichier '{filename}' uploadé avec succès via MCP (ID: {uploaded_id}).")
                return str(uploaded_id) if uploaded_id else None
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Échec de l'upload (MCP) de '{filename}' vers Google Drive : {e}")
                raise GoogleAPIError(f"Upload physique échoué : {e}")

    async def lister_dossiers_drive(self, parent_id: Optional[str] = None) -> List[Dict[str, str]]:
        """
        Liste récursivement tous les sous-dossiers contenus sous un dossier parent spécifique
        en utilisant l'opérateur MCP `ancestors` (cloisonnement garanti sans scanner tout le Drive).
        """
        async with self._lock:
            mcp_client = self._get_mcp_client()
            target_parent_id = parent_id or get_settings().TARGET_DRIVE_FOLDER_ID

            logger.debug(
                f"Récupération de l'arborescence Drive (MCP) pour le parent ID : {target_parent_id}"
            )

            escaped_parent = self._escape_query(target_parent_id)
            query = (
                f"'{escaped_parent}' in ancestors "
                "and mimeType = 'application/vnd.google-apps.folder' "
                "and trashed = false"
            )

            all_folders: List[Dict[str, Any]] = []
            seen_ids: set[str] = set()
            page_token: Optional[str] = None
            max_pages = 30

            try:
                for _ in range(max_pages):
                    arguments: Dict[str, Any] = {
                        "query": query,
                        "pageSize": 100,
                        "excludeContentSnippets": True,
                    }
                    if page_token:
                        arguments["pageToken"] = page_token

                    result = await mcp_client.call_tool("drive", "search_files", arguments)
                    page_items = result.get("files", [])
                    if isinstance(page_items, list):
                        for item in page_items:
                            if not isinstance(item, dict):
                                continue
                            fid = item.get("id")
                            if fid and fid not in seen_ids:
                                seen_ids.add(fid)
                                all_folders.append(item)

                    page_token = result.get("nextPageToken")
                    if not page_token:
                        break

                # Construction de l'index parent -> enfants directs
                enfants_par_parent: Dict[str, List[Dict[str, Any]]] = {}
                for folder in all_folders:
                    p_id = folder.get("parentId")
                    if not p_id:
                        parents_list = folder.get("parents")
                        if isinstance(parents_list, list) and parents_list:
                            p_id = parents_list[0]
                    if p_id:
                        enfants_par_parent.setdefault(str(p_id), []).append(folder)

                dossiers_cibles: List[Dict[str, str]] = []

                def explorer(dossier_id: str, chemin_actuel: str) -> None:
                    enfants = sorted(
                        enfants_par_parent.get(dossier_id, []),
                        key=lambda x: str(x.get("title") or x.get("name") or "").lower(),
                    )
                    for enfant in enfants:
                        nom_enfant = str(enfant.get("title") or enfant.get("name") or "")
                        id_enfant = str(enfant.get("id", ""))
                        if not id_enfant:
                            continue
                        nouveau_chemin = f"{chemin_actuel} / {nom_enfant}" if chemin_actuel else nom_enfant
                        dossiers_cibles.append({"id": id_enfant, "nom": nouveau_chemin})
                        explorer(id_enfant, nouveau_chemin)

                explorer(target_parent_id, "")
                logger.info(
                    f"{len(dossiers_cibles)} sous-dossier(s) trouvés dans l'arborescence cible (MCP)."
                )
                return dossiers_cibles

            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la récupération des dossiers Drive (MCP) : {e}")
                raise GoogleAPIError(f"Récupération de l'arborescence échouée : {e}")
