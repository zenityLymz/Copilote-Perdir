from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import pytz
from typing import Any, List, Dict, Optional, TYPE_CHECKING

from src.core import AgendaTaskRequest, GoogleAPIError
from src.core.dependencies import get_mcp_client_service
from src.utils import get_logger

if TYPE_CHECKING:
    from src.services.google_mcp_client import GoogleMCPClientService

logger = get_logger(__name__)

class GoogleCalendarTasksService:
    """
    Gère les interactions avec Google Calendar et Google Tasks via les serveurs MCP officiels pour l'Agent IA.
    """

    def __init__(self, drive_service: Any = None, mcp_client: Optional[GoogleMCPClientService] = None) -> None:
        self.drive_service = drive_service
        self.token_path = getattr(drive_service, 'token_path', 'token.json')
        self._mcp_client = mcp_client
        self.timezone = pytz.timezone("Europe/Paris")
        self._lock = asyncio.Lock()
        logger.debug("GoogleCalendarTasksService initialisé.")

    def _get_mcp_client(self) -> GoogleMCPClientService:
        """Récupère le client MCP injecté ou le singleton enregistré dans les dépendances."""
        if self._mcp_client is not None:
            return self._mcp_client
        try:
            return get_mcp_client_service()
        except RuntimeError as e:
            logger.error(f"Client MCP non initialisé dans le registre : {e}")
            raise GoogleAPIError(f"Service MCP Google non initialisé : {e}")

    # ==========================================
    # --- MÉTHODES GOOGLE CALENDAR (AGENDA MCP) ---
    # ==========================================

    def _format_mcp_local_datetime(self, dt: datetime) -> str:
        """
        Convertit un datetime en chaîne ISO 8601 locale (Europe/Paris) sans offset UTC ni 'Z',
        conformément au schéma attendu par calendarmcp.
        """
        local_dt = self._ensure_timezone(dt)
        return local_dt.strftime("%Y-%m-%dT%H:%M:%S")

    def _normalize_mcp_event(self, raw_event: Dict[str, Any]) -> Dict[str, Any]:
        """
        Assure la compatibilité stricte de l'événement renvoyé par calendarmcp
        avec src/tools/calendar_tools.py (clés 'id', 'summary', 'start', 'end', 'location', 'htmlLink').
        """
        normalized = dict(raw_event)
        for field in ("start", "end"):
            val = normalized.get(field)
            if isinstance(val, str):
                key = "dateTime" if "T" in val else "date"
                normalized[field] = {key: val}
        return normalized

    async def list_calendar_events(self, date_cible: datetime, date_fin: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Récupère les événements d'une journée ou d'une période spécifique via Google Calendar MCP."""
        async with self._lock:
            mcp_client = self._get_mcp_client()

            start_of_day = date_cible.replace(hour=0, minute=0, second=0, microsecond=0)
            end_date = date_fin if date_fin else date_cible
            end_of_day = end_date.replace(hour=23, minute=59, second=59, microsecond=0)

            start_str = self._format_mcp_local_datetime(start_of_day)
            end_str = self._format_mcp_local_datetime(end_of_day)

            events: List[Dict[str, Any]] = []
            page_token: Optional[str] = None
            max_pages = 20

            try:
                for _ in range(max_pages):
                    arguments: Dict[str, Any] = {
                        "calendarId": "primary",
                        "startTime": start_str,
                        "endTime": end_str,
                        "timeZone": "Europe/Paris",
                        "orderBy": "startTime",
                        "pageSize": 100,
                    }
                    if page_token:
                        arguments["pageToken"] = page_token

                    result = await mcp_client.call_tool("calendar", "list_events", arguments)
                    page_items = result.get("events", result.get("items", []))
                    if isinstance(page_items, list):
                        events.extend(
                            self._normalize_mcp_event(ev)
                            for ev in page_items
                            if isinstance(ev, dict)
                        )

                    page_token = result.get("nextPageToken")
                    if not page_token:
                        break

                return events
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la lecture de l'agenda (MCP) : {e}")
                raise GoogleAPIError(f"Lecture agenda échouée : {e}")

    async def create_calendar_event(self, request: AgendaTaskRequest, duree_minutes: int, lieu: Optional[str] = None) -> Dict[str, str]:
        """Crée un événement avec gestion du lieu via Google Calendar MCP."""
        async with self._lock:
            mcp_client = self._get_mcp_client()

            start_dt = self._ensure_timezone(request.date_cible)
            end_dt = start_dt + timedelta(minutes=duree_minutes)

            payload: Dict[str, Any] = {
                "calendarId": "primary",
                "summary": request.titre,
                "startTime": start_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                "endTime": end_dt.strftime("%Y-%m-%dT%H:%M:%S"),
                "timeZone": "Europe/Paris",
            }
            if request.description:
                payload["description"] = request.description
            if lieu:
                payload["location"] = lieu

            try:
                result = await mcp_client.call_tool(
                    "calendar",
                    "create_event",
                    payload,
                    auto_approve_elicitation=True,
                )
                event_obj = result.get("event") if isinstance(result.get("event"), dict) else result
                event_id = str(event_obj.get("id", ""))
                event_link = str(event_obj.get("htmlLink", ""))
                if not event_id:
                    raise GoogleAPIError(f"Réponse MCP create_event sans identifiant : {result}")
                logger.info(f"Événement créé avec succès via MCP (ID: {event_id}).")
                return {"id": event_id, "link": event_link}
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la création de l'événement (MCP) : {e}")
                raise GoogleAPIError(f"Création événement échouée : {e}")

    async def delete_calendar_event(self, event_id: str) -> bool:
        """Supprime un événement via son ID via Google Calendar MCP."""
        async with self._lock:
            mcp_client = self._get_mcp_client()
            try:
                await mcp_client.call_tool(
                    "calendar",
                    "delete_event",
                    {"calendarId": "primary", "eventId": event_id},
                    auto_approve_elicitation=True,
                )
                logger.info(f"Événement {event_id} supprimé avec succès via MCP.")
                return True
            except Exception as e:
                logger.error(f"Erreur lors de la suppression de l'événement {event_id} (MCP) : {e}")
                return False

    async def modify_calendar_event(
        self,
        event_id: str,
        new_date: Optional[datetime] = None,
        new_title: Optional[str] = None,
        duree_minutes: Optional[int] = None,
        lieu: Optional[str] = None,
        description: Optional[str] = None,
    ) -> str:
        """Met à jour partiellement un événement existant via Google Calendar MCP."""
        async with self._lock:
            mcp_client = self._get_mcp_client()

            payload: Dict[str, Any] = {
                "calendarId": "primary",
                "eventId": event_id,
            }

            # Utilisation de "is not None" pour permettre d'effacer un champ en envoyant ""
            if new_title is not None:
                payload["summary"] = new_title

            if lieu is not None:
                payload["location"] = lieu

            if description is not None:
                payload["description"] = description

            if new_date is not None:
                start_dt = self._ensure_timezone(new_date)
                payload["startTime"] = start_dt.strftime("%Y-%m-%dT%H:%M:%S")
                payload["timeZone"] = "Europe/Paris"
                if duree_minutes:
                    end_dt = start_dt + timedelta(minutes=duree_minutes)
                    payload["endTime"] = end_dt.strftime("%Y-%m-%dT%H:%M:%S")

            try:
                result = await mcp_client.call_tool(
                    "calendar",
                    "update_event",
                    payload,
                    auto_approve_elicitation=True,
                )
                event_obj = result.get("event") if isinstance(result.get("event"), dict) else result
                logger.info(f"Événement {event_id} modifié avec succès via MCP.")
                return str(event_obj.get("htmlLink", ""))
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la modification de l'événement {event_id} (MCP) : {e}")
                raise GoogleAPIError(f"Modification événement échouée : {e}")
        
    # ==========================================
    # --- MÉTHODES GOOGLE TASKS (TÂCHES MCP) ---
    # ==========================================

    def _normalize_mcp_task(self, raw_task: Dict[str, Any]) -> Dict[str, Any]:
        """
        Normalise une tâche renvoyée par tasksmcp vers le format attendu par src/tools/calendar_tools.py
        (clés 'id', 'title', 'notes', 'due', 'status').
        """
        date_str = raw_task.get("scheduledDate") or raw_task.get("deadlineDate") or ""
        due_iso = ""
        if isinstance(date_str, str) and date_str.strip():
            clean_date = date_str.strip()
            due_iso = clean_date if "T" in clean_date else f"{clean_date}T00:00:00.000Z"

        return {
            "id": str(raw_task.get("id", "")),
            "title": raw_task.get("title", ""),
            "notes": raw_task.get("description", ""),
            "due": due_iso,
            "status": "completed" if raw_task.get("completed") else "needsAction",
        }

    async def list_google_tasks(self, include_completed: bool = False) -> List[Dict[str, Any]]:
        """Récupère la liste des tâches via Google Tasks MCP (par défaut, uniquement celles non terminées)."""
        async with self._lock:
            mcp_client = self._get_mcp_client()
            task_filter: Dict[str, Any] = {
                "taskListId": "~default",
                "state": "ALL" if include_completed else "UNCOMPLETED",
            }

            raw_tasks: List[Dict[str, Any]] = []
            page_token: Optional[str] = None
            max_pages = 20

            try:
                for _ in range(max_pages):
                    arguments: Dict[str, Any] = {
                        "filter": task_filter,
                        "pageSize": 100,
                    }
                    if page_token:
                        arguments["pageToken"] = page_token

                    result = await mcp_client.call_tool("tasks", "list_tasks", arguments)
                    page_items = result.get("tasks", result.get("items", []))
                    if isinstance(page_items, list):
                        raw_tasks.extend(
                            t for t in page_items
                            if isinstance(t, dict) and not t.get("deleted", False)
                        )

                    page_token = result.get("nextPageToken")
                    if not page_token:
                        break

                raw_tasks.sort(key=lambda t: t.get("position", 0))
                return [self._normalize_mcp_task(t) for t in raw_tasks]
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la lecture des tâches (MCP) : {e}")
                raise GoogleAPIError(f"Lecture des tâches échouée : {e}")

    async def create_google_task(self, titre: str, date_cible: Optional[datetime] = None, description: Optional[str] = None) -> str:
        """Crée une nouvelle tâche via Google Tasks MCP et retourne son ID."""
        async with self._lock:
            mcp_client = self._get_mcp_client()
            payload: Dict[str, Any] = {
                "taskListId": "~default",
                "title": titre,
            }
            if description:
                payload["description"] = description
            if date_cible:
                local_dt = self._ensure_timezone(date_cible)
                payload["scheduledDate"] = local_dt.strftime("%Y-%m-%d")
                payload["timeZone"] = "Europe/Paris"

            try:
                result = await mcp_client.call_tool("tasks", "create_task", payload)
                task_obj = result.get("task") if isinstance(result.get("task"), dict) else result
                task_id = str(task_obj.get("id", ""))
                if not task_id:
                    raise GoogleAPIError(f"Réponse MCP create_task sans identifiant de tâche : {result}")
                logger.info(f"Tâche Google Tasks créée via MCP (ID: {task_id}).")
                return task_id
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la création de la tâche Tasks (MCP) : {e}")
                raise GoogleAPIError(f"Création de la tâche échouée : {e}")

    async def complete_google_task(self, task_id: str) -> bool:
        """Marque une tâche comme 'terminée' (cochée) via Google Tasks MCP."""
        async with self._lock:
            mcp_client = self._get_mcp_client()
            try:
                await mcp_client.call_tool("tasks", "complete_task", {"taskId": task_id})
                logger.info(f"Tâche {task_id} marquée comme terminée via MCP.")
                return True
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la validation de la tâche {task_id} (MCP) : {e}")
                raise GoogleAPIError(f"Validation de la tâche échouée : {e}")

    async def delete_google_task(self, task_id: str) -> bool:
        """Supprime définitivement une tâche via Google Tasks MCP."""
        async with self._lock:
            mcp_client = self._get_mcp_client()
            try:
                await mcp_client.call_tool(
                    "tasks",
                    "delete_task",
                    {"taskId": task_id},
                    auto_approve_elicitation=True,
                )
                logger.info(f"Tâche {task_id} supprimée avec succès via MCP.")
                return True
            except Exception as e:
                logger.error(f"Erreur lors de la suppression de la tâche {task_id} (MCP) : {e}")
                return False

    async def modify_google_task(self, task_id: str, new_title: Optional[str] = None, new_due: Optional[datetime] = None, new_notes: Optional[str] = None) -> str:
        """Met à jour une tâche existante via Google Tasks MCP."""
        async with self._lock:
            mcp_client = self._get_mcp_client()
            payload: Dict[str, Any] = {"taskId": task_id}

            # Utilisation de "is not None" pour permettre d'effacer les notes en envoyant ""
            if new_title is not None:
                payload["title"] = new_title

            if new_notes is not None:
                payload["description"] = new_notes

            if new_due is not None:
                local_dt = self._ensure_timezone(new_due)
                payload["scheduledDate"] = local_dt.strftime("%Y-%m-%d")
                payload["timeZone"] = "Europe/Paris"

            try:
                result = await mcp_client.call_tool("tasks", "update_task", payload)
                task_obj = result.get("task") if isinstance(result.get("task"), dict) else result
                updated_id = str(task_obj.get("id", "") or task_id)
                logger.info(f"Tâche {task_id} modifiée avec succès via MCP.")
                return updated_id
            except GoogleAPIError:
                raise
            except Exception as e:
                logger.error(f"Erreur lors de la modification de la tâche {task_id} (MCP) : {e}")
                raise GoogleAPIError(f"Modification de la tâche échouée : {e}")


    def _ensure_timezone(self, dt: datetime) -> datetime:
        """
        Assure que l'objet datetime est correctement localisé dans le fuseau configuré,
        qu'il provienne d'une chaîne ISO naïve ou déjà "aware".
        """
        if dt.tzinfo is None:
            # S'il est naïf, on lui impose notre fuseau
            return self.timezone.localize(dt)
        else:
            # S'il a déjà un fuseau (ex: +02:00), on le convertit proprement dans le nôtre
            return dt.astimezone(self.timezone)