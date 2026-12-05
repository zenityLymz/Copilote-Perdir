"""
Registre des dépendances (Service Locator)

Ce module stocke les instances uniques (Singletons) des services 
nécessitant une connexion persistante (IMAP, Base de données, API Google).
Cela évite de recréer et reconnecter les services à chaque appel d'outil,
garantissant ainsi des performances optimales et le respect des limites des serveurs.
"""
from __future__ import annotations
from typing import Any, Optional, TYPE_CHECKING

# TYPE_CHECKING est Vrai pour l'éditeur de code (VS Code), 
# mais Faux quand le programme s'exécute, ce qui évite l'import circulaire !
if TYPE_CHECKING:
    from src.services.imap_service import IMAPService
    from src.services.chroma_service import ChromaDBService
    from src.services.google_drive_api import GoogleDriveService
    from src.services.google_mcp_client import GoogleMCPClientService
    from src.services.telegram_bot import TelegramBotService
    from src.services.token_tracker import TokenTrackerService
    from src.services.gemini_router import GeminiRouterService
    from src.workflows.pipeline_b_telegram import PipelineBTelegram
    from src.services.academic_cloud_service import AcademicCloudService

# L'astuce est de mettre le nom du type entre guillemets ('IMAPService') 
# car la classe n'est pas "réellement" importée à l'exécution.
_imap_service: Optional['IMAPService'] = None
_chroma_service: Optional['ChromaDBService'] = None
_drive_service: Optional['GoogleDriveService'] = None
_mcp_client_service: Optional['GoogleMCPClientService'] = None
_drive_rest_service: Optional[Any] = None
_telegram_service: Optional['TelegramBotService'] = None
_token_tracker_service: Optional['TokenTrackerService'] = None
_gemini_router_service: Optional['GeminiRouterService'] = None
_pipeline_b: Optional['PipelineBTelegram'] = None
_academic_cloud_service: Optional['AcademicCloudService'] = None

# --- Service IMAP ---
def get_imap_service() -> IMAPService:
    if _imap_service is None:
        raise RuntimeError("Le service IMAP n'a pas été initialisé dans le registre.")
    return _imap_service

def set_imap_service(service: IMAPService) -> None:
    global _imap_service
    _imap_service = service

# --- Service ChromaDB (Base vectorielle) ---
def get_chroma_service() -> ChromaDBService:
    if _chroma_service is None:
        raise RuntimeError("Le service ChromaDB n'a pas été initialisé dans le registre.")
    return _chroma_service

def set_chroma_service(service: ChromaDBService) -> None:
    global _chroma_service
    _chroma_service = service

# --- Service Google Drive ---
def get_drive_service() -> GoogleDriveService:
    if _drive_service is None:
        raise RuntimeError("Le service Google Drive n'a pas été initialisé dans le registre.")
    return _drive_service

def set_drive_service(service: GoogleDriveService) -> None:
    global _drive_service
    _drive_service = service

# --- Service Telegram ---
def get_telegram_service() -> TelegramBotService:
    if _telegram_service is None:
        raise RuntimeError("Le service Telegram n'a pas été initialisé dans le registre.")
    return _telegram_service

def set_telegram_service(service: TelegramBotService) -> None:
    global _telegram_service
    _telegram_service = service

def get_token_tracker_service() -> TokenTrackerService:
    if _token_tracker_service is None:
        raise RuntimeError("Le service Token Tracker n'a pas été initialisé dans le registre.")
    return _token_tracker_service

def set_token_tracker_service(service: TokenTrackerService) -> None:
    global _token_tracker_service
    _token_tracker_service = service

def get_gemini_router_service() -> GeminiRouterService:
    if _gemini_router_service is None:
        raise RuntimeError("Le service Gemini Router n'a pas été initialisé dans le registre.")
    return _gemini_router_service

def set_gemini_router_service(service: GeminiRouterService) -> None:
    global _gemini_router_service
    _gemini_router_service = service

def get_pipeline_b() -> 'PipelineBTelegram':
    if _pipeline_b is None:
        raise RuntimeError("Le Pipeline B n'a pas été initialisé dans le registre.")
    return _pipeline_b

def set_pipeline_b(pipeline: 'PipelineBTelegram') -> None:
    global _pipeline_b
    _pipeline_b = pipeline

# --- Service Cloud Académique ---
def get_academic_cloud_service() -> 'AcademicCloudService':
    if _academic_cloud_service is None:
        raise RuntimeError("Le service Cloud Académique n'a pas été initialisé dans le registre.")
    return _academic_cloud_service

def set_academic_cloud_service(service: 'AcademicCloudService') -> None:
    global _academic_cloud_service
    _academic_cloud_service = service

# --- Service Client MCP Google Workspace ---
def get_mcp_client_service() -> GoogleMCPClientService:
    if _mcp_client_service is None:
        raise RuntimeError("Le service Google MCP Client n'a pas été initialisé dans le registre.")
    return _mcp_client_service

def set_mcp_client_service(service: GoogleMCPClientService) -> None:
    global _mcp_client_service
    _mcp_client_service = service

# --- Service Google Drive REST (dédié à la commande /drive) ---
def get_drive_rest_service() -> Any:
    if _drive_rest_service is None:
        raise RuntimeError("Le service Google Drive REST n'a pas été initialisé dans le registre.")
    return _drive_rest_service

def set_drive_rest_service(service: Any) -> None:
    global _drive_rest_service
    _drive_rest_service = service