import re
from typing import Any, Optional, List, Callable
from google import genai
from google.genai import types

from src.core.models import ChatHistory
from src.core.config import get_settings
from src.core.exceptions import AgentError
from src.core.dependencies import get_drive_service
from src.utils.logger import get_logger
from src.core.dependencies import get_gemini_router_service

# Importation des constructeurs de prompts
from src.prompts.orchestrator_prompts import (
    get_orchestrator_system_prompt,
    build_orchestrator_prompt
)

# Importation de tous les outils (Function Calling) mis à disposition de l'IA
from src.tools import (
    gerer_agenda, 
    gerer_taches,
    programmer_alerte, 
    preparer_brouillon_main_courante,
    sauvegarder_main_courante_validee,
    rechercher_info_drive,
    lire_memoire_etablissement,
    rechercher_dans_les_emails, 
    enregistrer_brouillon_mail, 
    generer_briefing_emails,
    generer_brouillon_synthese_hebdo,
    gerer_consignes_triage,
    lister_dossiers_racine_drive,
    transferer_pj_vers_drive
)

# Initialisation du logger pour ce module
logger = get_logger(__name__)

class OrchestratorAgent:
    """
    Agent central et autonome du Pipeline B (Agentic Loop).
    Il gère la mémoire conversationnelle, raisonne sur l'intention de l'utilisateur, 
    et invoque dynamiquement des outils (Function Calling) si des actions sont nécessaires.
    """

    def __init__(self) -> None:
        """
        Initialise le client de l'API Gemini pour l'orchestrateur.

        """
        try:
            self.router = get_gemini_router_service()
            
            logger.debug(f"OrchestratorAgent initialisé avec succès via GeminiRouterService.")
        except Exception as e:
            logger.error(f"Erreur lors de l'initialisation du client Gemini (Orchestrateur) : {e}")
            raise AgentError(f"Impossible d'initialiser l'Orchestrateur : {e}")

    def _get_available_tools(self) -> List[Callable]:
        """
        Définit et retourne la liste des fonctions (outils) Python mises 
        à la disposition de l'agent.
        
        Returns:
            List[Callable]: Les références aux fonctions utilisables via le Function Calling.
        """
        return [
            gerer_agenda,
            gerer_taches,
            programmer_alerte,
            preparer_brouillon_main_courante,
            sauvegarder_main_courante_validee,
            rechercher_info_drive,
            lire_memoire_etablissement,
            rechercher_dans_les_emails,
            enregistrer_brouillon_mail,
            generer_briefing_emails,
            generer_brouillon_synthese_hebdo,
            gerer_consignes_triage,
            lister_dossiers_racine_drive,
            transferer_pj_vers_drive
        ]

    def _format_chat_history(self, chat_history: ChatHistory, current_user_message: str) -> List[types.Content]:
        """
        Convertit l'historique conversationnel local (Pydantic) au format 
        attendu par le SDK google-genai pour maintenir le contexte.

        Args:
            chat_history (ChatHistory): L'historique des échanges.

        Returns:
            List[types.Content]: La liste formatée pour l'API Gemini.
        """
        formatted_history = []
        turns_to_process = chat_history.turns
        
        # SÉCURITÉ ANTI-DOUBLON :
        # Le Pipeline B enregistre le message en RAM avant d'appeler l'IA.
        # Si on laisse ce dernier message dans l'historique ET qu'on l'envoie 
        # "en direct" via send_message, l'IA le lira en double !
        if turns_to_process and turns_to_process[-1].message == current_user_message:
            turns_to_process = turns_to_process[:-1]

        timestamp_prefix_re = re.compile(r"^\s*\[\d{2}/\d{2}/\d{4}\s+à\s+\d{2}:\d{2}\]\s*")

        for turn in turns_to_process:
            role = turn.role if turn.role in ["user", "model"] else "user"

            # --- INJECTION DE L'HORODATAGE (UNIQUEMENT SUR LES TOURS UTILISATEUR) ---
            # Préfixer aussi les réponses "model" incite Gemini à recopier [JJ/MM/AAAA à HH:MM]
            # au début de sa sortie, ce qui peut casser son canal natif thought=True.
            if role == "user":
                timestamp_str = turn.timestamp.strftime("%d/%m/%Y à %H:%M")
                formatted_text = f"[{timestamp_str}] {turn.message}"
            else:
                formatted_text = timestamp_prefix_re.sub("", turn.message).strip()

            formatted_history.append(
                types.Content(
                    role=role,
                    parts=[types.Part.from_text(text=formatted_text)]
                )
            )
        return formatted_history

    # Téléchargement asynchrone de la mémoire de l'établissement depuis le Drive pour enrichir le prompt
    async def _fetch_memoire_etablissement(self) -> Optional[str]:
        """
        Récupère le contenu du document Mémoire de l'Établissement depuis le Drive.
        Gère les erreurs silencieusement pour ne pas bloquer l'Orchestrateur.
        """
        try:
            settings = get_settings()
            drive_service = get_drive_service()
            file_id = settings.MEMOIRE_FILE_ID
            
            logger.debug("Téléchargement de la mémoire de l'établissement depuis Google Drive...")
            # On utilise l'exportation en TEXTE BRUT pour diviser le poids du prompt par 10 !
            content = await drive_service.get_file_text_content(
                file_id=file_id, 
                mime_type='application/vnd.google-apps.document'
            )
            return content
        except Exception as e:
            # Dégradation gracieuse : On loggue l'erreur mais on ne crashe pas
            logger.warning(f"Impossible de récupérer la mémoire de l'établissement (Drive injoignable ?) : {e}")
            return None

    def _extract_clean_response_text(self, response: Any) -> str:
        """
        Extrait uniquement le texte destiné à l'utilisateur depuis une réponse Gemini,
        en excluant les blocs de réflexion interne (parts marquées thought=True ou
        fuites littérales de type [thought] / <thought>).

        Args:
            response (Any): L'objet GenerateContentResponse retourné par google-genai.

        Returns:
            str: Le texte final nettoyé de toute pensée interne.
        """
        timestamp_prefix_re = re.compile(r"^\s*(?:\[\d{2}/\d{2}/\d{4}\s+à\s+\d{2}:\d{2}\]\s*)+")
        thought_prefix_re = re.compile(
            r"^\s*(?:\[\d{2}/\d{2}/\d{4}[^\]]*\]\s*)*(?:\[thought\]|<thought>|<thinking>)",
            re.IGNORECASE,
        )
        thought_block_re = re.compile(
            r"(?:\[thought\].*?\[/thought\]|<thought>.*?</thought>|<thinking>.*?</thinking>)",
            re.IGNORECASE | re.DOTALL,
        )

        candidates = getattr(response, "candidates", None)
        if candidates and getattr(candidates[0], "content", None) and getattr(candidates[0].content, "parts", None):
            raw_parts = candidates[0].content.parts
            text_parts: List[str] = []
            for part in raw_parts:
                if getattr(part, "thought", False) is True:
                    logger.debug("Part de réflexion interne (thought=True) ignorée.")
                    continue
                part_text = getattr(part, "text", None)
                if isinstance(part_text, str) and part_text:
                    text_parts.append(part_text)

            # Si Gemini a émis un bloc [thought] (éventuellement précédé d'un horodatage copié)
            # dans une part dédiée suivie de la vraie réponse, on élimine proprement cette part parasite.
            if len(text_parts) > 1:
                non_thought_parts = [p for p in text_parts if not thought_prefix_re.match(p)]
                if non_thought_parts and len(non_thought_parts) < len(text_parts):
                    # Écarter aussi une éventuelle part initiale ne contenant qu'un horodatage isolé
                    if len(non_thought_parts) > 1 and timestamp_prefix_re.fullmatch(non_thought_parts[0]):
                        non_thought_parts = non_thought_parts[1:]
                    logger.warning(
                        "Fuite de réflexion interne ([thought]) détectée dans une part dédiée et filtrée."
                    )
                    text_parts = non_thought_parts

            combined = "".join(text_parts)
        else:
            combined = getattr(response, "text", None) or ""

        # Suppression d'éventuels blocs explicitement délimités ([thought]...[/thought], <thought>...</thought>)
        cleaned = thought_block_re.sub("", combined)

        # Retrait d'un éventuel préfixe d'horodatage copié par mimétisme au début de la réponse
        cleaned = timestamp_prefix_re.sub("", cleaned)

        if thought_prefix_re.match(cleaned):
            logger.warning(
                "Préfixe de réflexion interne ([thought]) détecté sans balise de fermeture dans la réponse Gemini."
            )

        return cleaned.strip()

    async def process_user_request(self, user_message: str, chat_history: ChatHistory) -> str:
        """
        Traite une nouvelle demande du chef d'établissement.
        L'agent analyse le contexte, vérifie s'il doit interroger l'utilisateur 
        pour des paramètres manquants, ou déclenche ses outils de façon autonome.

        Args:
            user_message (str): Le message texte (ou transcription audio) de l'utilisateur.
            chat_history (ChatHistory): L'historique des échanges pour le maintien du contexte.

        Returns:
            str: La réponse finale et naturelle formulée par l'IA.
        """
        logger.info("Début du cycle de raisonnement de l'Orchestrateur (Agentic Loop).")
        
        try:
            # 1. Préparation du contexte et des prompts
            system_prompt = get_orchestrator_system_prompt()
            
            enriched_user_prompt = build_orchestrator_prompt(
                user_message=user_message
            )
            formatted_history = self._format_chat_history(chat_history, user_message)

            settings = get_settings()
            
            # 3. Création de la session de chat asynchrone avec les outils injectés
            response = await self.router.send_chat_message(
                model_tier=settings.MODEL_ORCHESTRATOR,
                history=formatted_history,
                user_message=enriched_user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    tools=self._get_available_tools(),
                    temperature=0.4,
                    thinking_config=types.ThinkingConfig(include_thoughts=False),
                ),
                action_context="Orchestrateur_Agentic_Loop",
                force_paid=True
            )

            final_text = self._extract_clean_response_text(response)
            if not final_text:
                raise AgentError("La réponse générée par l'Orchestrateur est vide.")

            # --- Filet de sécurité (car normalement géré par le prompt) : Nettoyage et conversion forcée du Markdown en HTML
            # 1. Convertir le gras Markdown (**texte**) en HTML (<b>texte</b>)
            final_text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', final_text)
            
            # 2. Convertir les gros titres Markdown (### Titre) en HTML (<b>Titre</b>)
            final_text = re.sub(r'^#+\s+(.+)$', r'<b>\1</b>', final_text, flags=re.MULTILINE)
            # --------------------------------------------------------------------

            logger.info("Cycle de l'Orchestrateur terminé avec succès.")
            return final_text

        except Exception as e:
            logger.error(f"Échec lors du traitement de la requête par l'Orchestrateur : {e}", exc_info=True)
            # Dégradation gracieuse : on ne fait pas crasher l'application, on remonte l'erreur
            return (
                "⚠️ Excusez-moi, j'ai rencontré une défaillance technique en essayant "
                "de traiter votre demande. Les services pourraient être temporairement indisponibles."
            )