"""
Service Google Drive REST dédié exclusivement à la commande déterministe /drive
(synchronisation d'archives Nextcloud -> Google Drive sans agent IA).

Utilise google-api-python-client avec MediaFileUpload(resumable=True) pour supporter
le transfert en streaming de fichiers volumineux, avec les identifiants OAuth classiques
(credentials.json / token.json) séparés des identifiants MCP des agents IA.
"""

import asyncio
import mimetypes
import os
from typing import Any, List, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from src.core.exceptions import GoogleAPIError
from src.utils.logger import get_logger

logger = get_logger(__name__)


class GoogleDriveRestService:
    """
    Client REST minimal pour Google Drive, réservé aux opérations déterministes
    hors agent IA (commande /drive).
    """

    def __init__(
        self,
        credentials_path: str = "credentials.json",
        token_path: str = "token.json",
    ) -> None:
        self.credentials_path: str = credentials_path
        self.token_path: str = token_path
        self.scopes: List[str] = ["https://www.googleapis.com/auth/drive"]
        self.service: Optional[Any] = None
        self._lock = asyncio.Lock()

        logger.debug(
            f"GoogleDriveRestService initialisé (credentials='{self.credentials_path}', "
            f"token='{self.token_path}')."
        )

    async def authenticate(self) -> None:
        """
        Vérifie la validité du token OAuth REST existant (ou lance le flux navigateur
        hors environnement Headless) et construit le client Drive v3.
        """
        async with self._lock:
            await asyncio.to_thread(self._authenticate_sync)

    def _authenticate_sync(self) -> None:
        """Logique synchrone d'authentification Google Drive REST avec protection Headless."""
        creds: Optional[Credentials] = None
        logger.debug("Vérification des tokens Google Drive REST (/drive)...")

        if os.path.exists(self.token_path):
            try:
                creds = Credentials.from_authorized_user_file(self.token_path, self.scopes)
            except Exception as e:
                logger.warning(f"Le fichier '{self.token_path}' est corrompu ou illisible : {e}")
                creds = None

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                logger.info("Rafraîchissement du token Google Drive REST...")
                try:
                    creds.refresh(Request())
                except Exception as e:
                    logger.error(f"Échec du rafraîchissement du token REST : {e}")
                    raise GoogleAPIError(
                        "Le token Google Drive REST a expiré de manière irrévocable (ou a été révoqué)."
                    )
            else:
                # Protection Anti-Figeage (Headless) pour Raspberry Pi
                if os.name == "posix" and "DISPLAY" not in os.environ:
                    logger.critical(
                        "🔒 ENVIRONNEMENT SANS ÉCRAN DÉTECTÉ (Headless).\n"
                        "Le programme refuse de lancer le navigateur web pour éviter de se figer.\n"
                        "💡 SOLUTION : Générez '%s' sur votre PC puis transférez-le sur le Raspberry Pi.",
                        self.token_path,
                    )
                    raise GoogleAPIError(
                        "Authentification initiale Google Drive REST impossible en environnement sans écran."
                    )

                logger.info("Lancement du flux d'authentification OAuth REST local (Navigateur requis)...")
                try:
                    flow = InstalledAppFlow.from_client_secrets_file(
                        self.credentials_path, self.scopes
                    )
                    creds = flow.run_local_server(port=0)
                except Exception as e:
                    logger.error(f"Erreur OAuth REST via '{self.credentials_path}' : {e}")
                    raise GoogleAPIError(f"Vérifiez votre fichier '{self.credentials_path}' : {e}")

            try:
                with open(self.token_path, "w", encoding="utf-8") as token_file:
                    token_file.write(creds.to_json())
            except Exception as e:
                logger.warning(f"Impossible de sauvegarder le token REST dans '{self.token_path}' : {e}")

        try:
            self.service = build("drive", "v3", credentials=creds)
            logger.info("Authentification Google Drive REST (/drive) réussie.")
        except Exception as e:
            logger.error(f"Erreur lors de la construction du service Drive REST : {e}")
            raise GoogleAPIError(f"Construction du service Drive REST échouée : {e}")

    async def create_folder(self, folder_name: str, parent_id: Optional[str] = None) -> str:
        """Crée un nouveau dossier sur Google Drive via REST et retourne son ID."""
        async with self._lock:
            return await asyncio.to_thread(self._create_folder_sync, folder_name, parent_id)

    def _create_folder_sync(self, folder_name: str, parent_id: Optional[str] = None) -> str:
        if not self.service:
            raise GoogleAPIError("Service Drive REST non authentifié. Appelez authenticate() d'abord.")

        file_metadata: dict[str, Any] = {
            "name": folder_name,
            "mimeType": "application/vnd.google-apps.folder",
        }
        if parent_id:
            file_metadata["parents"] = [parent_id]

        try:
            created = self.service.files().create(body=file_metadata, fields="id").execute()
            folder_id = str(created.get("id", ""))
            if not folder_id:
                raise GoogleAPIError(f"Création du dossier '{folder_name}' sans ID retourné.")
            logger.info(f"Dossier '{folder_name}' créé via Drive REST (ID: {folder_id}).")
            return folder_id
        except GoogleAPIError:
            raise
        except Exception as e:
            logger.error(f"Erreur lors de la création du dossier '{folder_name}' (REST) : {e}")
            raise GoogleAPIError(f"Création de dossier REST échouée : {e}")

    async def upload_physical_file(
        self,
        file_path: str,
        parent_id: Optional[str] = None,
    ) -> Optional[str]:
        """
        Uploade un fichier physique local vers Google Drive en streaming (MediaFileUpload resumable).
        """
        async with self._lock:
            return await asyncio.to_thread(self._upload_physical_file_sync, file_path, parent_id)

    def _upload_physical_file_sync(
        self,
        file_path: str,
        parent_id: Optional[str] = None,
    ) -> Optional[str]:
        if not self.service:
            raise GoogleAPIError("Service Drive REST non authentifié. Appelez authenticate() d'abord.")

        filename = os.path.basename(file_path)
        mime_type, _ = mimetypes.guess_type(file_path)
        if mime_type is None:
            mime_type = "application/octet-stream"

        logger.debug(f"Upload REST vers Drive : '{filename}' (MIME: {mime_type})...")

        file_metadata: dict[str, Any] = {"name": filename}
        if parent_id:
            file_metadata["parents"] = [parent_id]

        try:
            media = MediaFileUpload(file_path, mimetype=mime_type, resumable=True)
            created = (
                self.service.files()
                .create(body=file_metadata, media_body=media, fields="id")
                .execute()
            )
            uploaded_id = created.get("id")
            logger.info(f"Fichier '{filename}' uploadé via Drive REST (ID: {uploaded_id}).")
            return str(uploaded_id) if uploaded_id else None
        except Exception as e:
            logger.error(f"Échec de l'upload REST de '{filename}' : {e}")
            raise GoogleAPIError(f"Upload physique REST échoué : {e}")

    async def delete_file(self, file_id: str) -> bool:
        """
        Supprime un fichier ou dossier Drive via REST (utile notamment pour le nettoyage de tests).
        """
        async with self._lock:
            return await asyncio.to_thread(self._delete_file_sync, file_id)

    def _delete_file_sync(self, file_id: str) -> bool:
        if not self.service:
            raise GoogleAPIError("Service Drive REST non authentifié. Appelez authenticate() d'abord.")

        try:
            self.service.files().delete(fileId=file_id).execute()
            logger.info(f"Élément Drive {file_id} supprimé via REST.")
            return True
        except Exception as e:
            logger.error(f"Erreur lors de la suppression REST de {file_id} : {e}")
            return False
