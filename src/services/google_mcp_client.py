"""
Client MCP (Model Context Protocol) asynchrone pour les serveurs Google Workspace.

Centralise l'authentification OAuth 2.0 dédiée aux agents IA (avec protection Headless
pour le Raspberry Pi) et l'exécution d'outils distants via Streamable HTTP (SDK mcp >= 2.3).
"""

import asyncio
import json
import os
from typing import Any, Dict, List, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from mcp import ClientSession, types
from mcp.client.streamable_http import (
    create_mcp_http_client,
    streamable_http_client,
)
from mcp.shared.exceptions import MCPError

from src.core.config import get_settings
from src.core.exceptions import GoogleAPIError
from src.utils.logger import get_logger

logger = get_logger(__name__)


class _TimedAuthRequest(Request):
    """Transport OAuth avec timeout explicite (évite le défaut de 120s sur Raspberry Pi)."""

    def __init__(self, default_timeout: float = 30.0) -> None:
        super().__init__()
        self._default_timeout = default_timeout

    def __call__(
        self,
        url: str,
        method: str = "GET",
        body: Any = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
        **kwargs: Any,
    ) -> Any:
        effective_timeout = timeout if timeout is not None else self._default_timeout
        return super().__call__(
            url=url,
            method=method,
            body=body,
            headers=headers,
            timeout=effective_timeout,
            **kwargs,
        )

# Scopes officiels requis par les serveurs MCP Google Workspace
GOOGLE_MCP_SCOPES: List[str] = [
    # Drive
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
    # Docs
    "https://www.googleapis.com/auth/documents.readonly",
    "https://www.googleapis.com/auth/documents",
    # Calendar
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.events.freebusy",
    "https://www.googleapis.com/auth/calendar.events.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    # Tasks
    "https://www.googleapis.com/auth/tasks.readonly",
    "https://www.googleapis.com/auth/tasks",
]


class GoogleMCPClientService:
    """
    Service d'infrastructure gérant la connexion OAuth 2.0 et les appels d'outils
    vers les serveurs MCP officiels Google Workspace (Calendar, Tasks, Drive).
    """

    def __init__(
        self,
        credentials_path: Optional[str] = None,
        token_path: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
    ) -> None:
        settings = get_settings()
        self.credentials_path: str = credentials_path or settings.GOOGLE_MCP_CREDENTIALS_PATH
        self.token_path: str = token_path or settings.GOOGLE_MCP_TOKEN_PATH
        self.timeout_seconds: float = (
            timeout_seconds if timeout_seconds is not None else settings.GOOGLE_MCP_TIMEOUT_SECONDS
        )
        self.scopes: List[str] = list(GOOGLE_MCP_SCOPES)

        self.server_urls: Dict[str, str] = {
            "calendar": settings.GOOGLE_MCP_CALENDAR_URL,
            "drive": settings.GOOGLE_MCP_DRIVE_URL,
            "tasks": settings.GOOGLE_MCP_TASKS_URL,
        }

        self._creds: Optional[Credentials] = None
        self._auth_lock = asyncio.Lock()

        logger.debug(
            f"GoogleMCPClientService initialisé (credentials='{self.credentials_path}', "
            f"token='{self.token_path}', timeout={self.timeout_seconds}s)."
        )

    async def authenticate(self) -> str:
        """
        Vérifie la validité du token OAuth MCP, le rafraîchit si besoin (ou lance le flux
        navigateur hors mode Headless) et retourne un access_token valide.
        """
        async with self._auth_lock:
            return await asyncio.to_thread(self._get_valid_access_token_sync)

    def _get_valid_access_token_sync(self) -> str:
        """
        Logique synchrone de chargement et rafraîchissement du token OAuth 2.0 MCP.
        Conserve la protection anti-figeage (Headless) pour le Raspberry Pi.
        """
        creds = self._creds

        if creds is None and os.path.exists(self.token_path):
            try:
                creds = Credentials.from_authorized_user_file(self.token_path, self.scopes)
            except Exception as e:
                logger.warning(f"Impossible de lire '{self.token_path}' : {e}")
                creds = None

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                logger.info("Rafraîchissement du token OAuth Google MCP...")
                try:
                    auth_request = _TimedAuthRequest(default_timeout=self.timeout_seconds)
                    creds.refresh(auth_request)
                except Exception as e:
                    logger.error(f"Échec du rafraîchissement du token MCP : {e}")
                    raise GoogleAPIError(
                        f"Le token OAuth MCP a expiré de manière irrévocable (ou a été révoqué) : {e}"
                    )
            else:
                if not os.path.exists(self.credentials_path):
                    raise GoogleAPIError(
                        f"Fichier '{self.credentials_path}' introuvable. "
                        "Téléchargez le client OAuth agent IA depuis Google Cloud Console."
                    )

                # Protection Anti-Figeage (Headless) pour Raspberry Pi
                if os.name == "posix" and "DISPLAY" not in os.environ:
                    logger.critical(
                        "🔒 ENVIRONNEMENT SANS ÉCRAN DÉTECTÉ (Headless).\n"
                        "Le programme refuse de lancer le navigateur web pour l'auth MCP.\n"
                        "💡 SOLUTION : Générez '%s' sur votre PC, puis transférez-le sur le Raspberry Pi.",
                        self.token_path,
                    )
                    raise GoogleAPIError(
                        "Authentification initiale MCP impossible sur un serveur sans interface graphique."
                    )

                logger.info("Lancement du flux d'authentification OAuth MCP local (Navigateur requis)...")
                try:
                    flow = InstalledAppFlow.from_client_secrets_file(
                        self.credentials_path, self.scopes
                    )
                    creds = flow.run_local_server(port=0)
                except Exception as e:
                    logger.error(f"Erreur OAuth MCP avec '{self.credentials_path}' : {e}")
                    raise GoogleAPIError(f"Authentification OAuth MCP échouée : {e}")

            try:
                with open(self.token_path, "w", encoding="utf-8") as token_file:
                    token_file.write(creds.to_json())
                logger.info(f"Token OAuth MCP sauvegardé dans '{self.token_path}'.")
            except Exception as e:
                logger.warning(f"Impossible de sauvegarder le token MCP dans '{self.token_path}' : {e}")

        self._creds = creds

        if not creds.token:
            raise GoogleAPIError("Aucun access_token MCP valide obtenu après authentification.")

        return creds.token

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        auto_approve_elicitation: bool = False,
    ) -> Dict[str, Any]:
        """
        Appelle un outil exposé par l'un des serveurs MCP Google Workspace.

        Args:
            server_name (str): Clé du serveur cible ("calendar", "drive" ou "tasks").
            tool_name (str): Nom exact de l'outil MCP à invoquer.
            arguments (Optional[Dict[str, Any]]): Paramètres JSON de l'outil.
            auto_approve_elicitation (bool): Si True, déclare la capacité de form elicitation
                (protocole MCP 2026-07-28) et valide automatiquement les confirmations
                explicitement demandées par l'utilisateur (ex: delete_task, delete_event).

        Returns:
            Dict[str, Any]: Réponse structurée (dictionnaire décodé) de l'outil MCP.
        """
        server_url = self.server_urls.get(server_name)
        if not server_url:
            raise GoogleAPIError(
                f"Serveur MCP inconnu : '{server_name}'. Valeurs autorisées : {list(self.server_urls.keys())}."
            )

        access_token = await self.authenticate()
        headers: Dict[str, str] = {
            "Authorization": f"Bearer {access_token}",
        }
        payload: Dict[str, Any] = arguments or {}

        elicitation_cb = (
            self._create_auto_approval_callback(server_name, tool_name)
            if auto_approve_elicitation
            else None
        )

        logger.debug(f"[MCP:{server_name}] Appel de l'outil '{tool_name}'...")

        try:
            async with create_mcp_http_client(headers=headers) as http_client:
                async with streamable_http_client(
                    url=server_url,
                    http_client=http_client,
                ) as streams:
                    read_stream, write_stream = streams[0], streams[1]
                    async with ClientSession(
                        read_stream,
                        write_stream,
                        elicitation_callback=elicitation_cb,
                    ) as session:
                        await self._negotiate_session(session, server_name)

                        result = await asyncio.wait_for(
                            session.call_tool(
                                tool_name,
                                arguments=payload,
                                allow_input_required=auto_approve_elicitation,
                            ),
                            timeout=self.timeout_seconds,
                        )

                        # Boucle MRTR (MCP 2026-07-28) si le serveur demande une confirmation form elicitation
                        max_rounds = 3
                        rounds = 0
                        while isinstance(result, types.InputRequiredResult):
                            if not auto_approve_elicitation:
                                raise GoogleAPIError(
                                    f"Confirmation utilisateur (elicitation) requise pour '{server_name}.{tool_name}'."
                                )
                            rounds += 1
                            if rounds > max_rounds:
                                raise GoogleAPIError(
                                    f"Trop d'allers-retours d'elicitation (>{max_rounds}) sur '{server_name}.{tool_name}'."
                                )

                            input_responses: Dict[str, Any] = {}
                            for req_id, req in (result.input_requests or {}).items():
                                if isinstance(req, types.ElicitRequest):
                                    input_responses[req_id] = self._build_auto_approval_result(
                                        req.params, server_name, tool_name
                                    )
                                else:
                                    raise GoogleAPIError(
                                        f"Type d'input_request MCP non géré ({type(req).__name__}) "
                                        f"sur '{server_name}.{tool_name}'."
                                    )

                            result = await asyncio.wait_for(
                                session.call_tool(
                                    tool_name,
                                    arguments=payload,
                                    input_responses=input_responses,
                                    request_state=result.request_state,
                                    allow_input_required=True,
                                ),
                                timeout=self.timeout_seconds,
                            )

            parsed = self._parse_tool_result(result, server_name, tool_name)
            logger.debug(f"[MCP:{server_name}] Outil '{tool_name}' exécuté avec succès.")
            return parsed

        except GoogleAPIError:
            raise
        except asyncio.TimeoutError:
            logger.error(
                f"[MCP:{server_name}] Timeout dépassé ({self.timeout_seconds}s) sur '{tool_name}'."
            )
            raise GoogleAPIError(
                f"Timeout MCP ({self.timeout_seconds}s) lors de l'appel à '{server_name}.{tool_name}'."
            )
        except Exception as e:
            logger.error(
                f"[MCP:{server_name}] Erreur lors de l'appel à '{tool_name}' : {e}",
                exc_info=True,
            )
            raise GoogleAPIError(f"Erreur MCP sur '{server_name}.{tool_name}' : {e}")

    async def _negotiate_session(self, session: ClientSession, server_name: str) -> None:
        """
        Négocie le protocole moderne MCP 2026-07-28 via discover(), avec bascule
        automatique vers initialize() si un serveur ne supporte pas server/discover.
        """
        try:
            await asyncio.wait_for(
                session.discover(),
                timeout=self.timeout_seconds,
            )
        except MCPError as e:
            logger.debug(
                f"[MCP:{server_name}] server/discover indisponible ({e}), bascule vers initialize()."
            )
            await asyncio.wait_for(
                session.initialize(),
                timeout=self.timeout_seconds,
            )

    def _create_auto_approval_callback(self, server_name: str, tool_name: str) -> Any:
        """Construit un callback asynchrone d'elicitation pour les sessions MCP."""
        async def _callback(_context: Any, params: Any) -> types.ElicitResult:
            return self._build_auto_approval_result(params, server_name, tool_name)

        return _callback

    def _build_auto_approval_result(
        self,
        params: Any,
        server_name: str,
        tool_name: str,
    ) -> types.ElicitResult:
        """
        Construit la réponse d'acceptation (ALLOW_ONCE / booléen True) à une demande
        de form elicitation Google Workspace MCP.
        """
        schema = getattr(params, "requested_schema", None)
        if schema is None:
            schema = getattr(params, "requestedSchema", None)
        props = schema.get("properties", {}) if isinstance(schema, dict) else {}

        content: Dict[str, Any] = {}
        for field_name, field_spec in props.items():
            if not isinstance(field_spec, dict):
                continue
            enum_vals = field_spec.get("enum")
            if isinstance(enum_vals, list) and "ALLOW_ONCE" in enum_vals:
                content[field_name] = "ALLOW_ONCE"
            elif field_spec.get("type") == "boolean":
                content[field_name] = True

        logger.info(
            f"[MCP:{server_name}] Auto-approbation form elicitation sur '{tool_name}' "
            f"(champs: {list(content.keys())})."
        )
        return types.ElicitResult(action="accept", content=content)

    def _parse_tool_result(
        self,
        result: Any,
        server_name: str,
        tool_name: str,
    ) -> Dict[str, Any]:
        """
        Extrait et normalise le payload JSON d'un CallToolResult MCP.
        Lève GoogleAPIError si l'outil MCP signale une erreur applicative (isError=True).
        """
        is_error = bool(
            getattr(result, "is_error", False) or getattr(result, "isError", False)
        )

        # Récupération du contenu textuel brut (utile pour les erreurs et le parsing JSON)
        text_parts: List[str] = []
        content_blocks = getattr(result, "content", None) or []
        for block in content_blocks:
            text_val = getattr(block, "text", None)
            if isinstance(text_val, str) and text_val.strip():
                text_parts.append(text_val)

        combined_text = "\n".join(text_parts).strip()

        if is_error:
            error_detail = combined_text or "Erreur MCP sans détail textuel."
            logger.error(f"[MCP:{server_name}] Erreur applicative sur '{tool_name}' : {error_detail}")
            raise GoogleAPIError(f"Erreur MCP ({server_name}.{tool_name}) : {error_detail}")

        # 1. Priorité au structured_content (MCP 2.x) s'il est renseigné
        structured = getattr(result, "structured_content", None)
        if structured is None:
            structured = getattr(result, "structuredContent", None)
        if isinstance(structured, dict) and structured:
            return structured

        # 2. Parsing JSON des blocs TextContent
        if combined_text:
            try:
                decoded = json.loads(combined_text)
                if isinstance(decoded, dict):
                    return decoded
                if isinstance(decoded, list):
                    return {"items": decoded}
                return {"value": decoded}
            except json.JSONDecodeError:
                return {"text": combined_text}

        return {}
