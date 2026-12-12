import asyncio
import re
import socket
from typing import Optional

from src.core.config import get_settings
from src.core.exceptions import AssistantPerdirError
from src.utils.logger import get_logger

# Initialisation du logger pour ce module
logger = get_logger(__name__)

_HEX_MAC_RE = re.compile(r"^[0-9A-Fa-f]{12}$")


class WakeOnLanService:
    """
    Service technique léger chargé d'envoyer un Magic Packet Wake-on-LAN (UDP)
    sur le réseau local pour allumer à distance un poste de travail (ex. PC de bureau).
    """

    def __init__(
        self,
        default_mac: Optional[str] = None,
        broadcast_ip: Optional[str] = None,
        port: Optional[int] = None,
    ) -> None:
        """
        Initialise le service Wake-on-LAN avec les paramètres par défaut issus de la configuration.

        Args:
            default_mac (Optional[str]): Adresse MAC cible par défaut (sinon lue depuis Settings.WOL_PC_MAC).
            broadcast_ip (Optional[str]): Adresse IP de broadcast UDP (sinon Settings.WOL_BROADCAST_IP).
            port (Optional[int]): Port UDP cible (sinon Settings.WOL_PORT, généralement 9).
        """
        settings = get_settings()
        self.default_mac: Optional[str] = default_mac if default_mac is not None else settings.WOL_PC_MAC
        self.broadcast_ip: str = broadcast_ip if broadcast_ip is not None else settings.WOL_BROADCAST_IP
        self.port: int = port if port is not None else settings.WOL_PORT

    @staticmethod
    def normalize_mac(mac_address: str) -> str:
        """
        Valide et normalise une adresse MAC au format canonique 'AA:BB:CC:DD:EE:FF'.

        Accepte les séparateurs courants (':', '-', '.') ou une chaîne hexadécimale brute de 12 caractères.

        Args:
            mac_address (str): L'adresse MAC brute.

        Returns:
            str: L'adresse MAC normalisée en majuscules avec séparateur ':'.

        Raises:
            AssistantPerdirError: Si l'adresse MAC est vide ou mal formée.
        """
        if not mac_address or not isinstance(mac_address, str):
            raise AssistantPerdirError(
                "Aucune adresse MAC Wake-on-LAN n'est configurée (variable WOL_PC_MAC absente dans .env)."
            )

        cleaned = mac_address.strip().replace(":", "").replace("-", "").replace(".", "")
        if not _HEX_MAC_RE.match(cleaned):
            raise AssistantPerdirError(
                f"Format d'adresse MAC invalide : '{mac_address}'. Attendu : 12 caractères hexadécimaux (ex. AA:BB:CC:DD:EE:FF)."
            )

        cleaned_upper = cleaned.upper()
        return ":".join(cleaned_upper[i : i + 2] for i in range(0, 12, 2))

    @classmethod
    def build_magic_packet(cls, mac_address: str) -> bytes:
        """
        Construit la trame binaire standard Wake-on-LAN de 102 octets :
        6 octets 0xFF suivis de 16 répétitions de l'adresse MAC (6 octets).

        Args:
            mac_address (str): Adresse MAC cible (brute ou normalisée).

        Returns:
            bytes: Le Magic Packet prêt à être émis en UDP.
        """
        normalized = cls.normalize_mac(mac_address)
        mac_bytes = bytes.fromhex(normalized.replace(":", ""))
        return b"\xff" * 6 + mac_bytes * 16

    @staticmethod
    def _send_packet_sync(packet: bytes, broadcast_ip: str, port: int) -> None:
        """
        Opération socket synchrone isolée, destinée à être exécutée via asyncio.to_thread().
        """
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(packet, (broadcast_ip, port))

    async def send_magic_packet(
        self,
        mac_address: Optional[str] = None,
        broadcast_ip: Optional[str] = None,
        port: Optional[int] = None,
    ) -> str:
        """
        Valide l'adresse MAC, construit le Magic Packet et l'envoie de façon asynchrone en UDP broadcast.

        Args:
            mac_address (Optional[str]): Adresse MAC cible (utilise default_mac si omis).
            broadcast_ip (Optional[str]): IP de broadcast UDP (utilise self.broadcast_ip si omis).
            port (Optional[int]): Port UDP cible (utilise self.port si omis).

        Returns:
            str: L'adresse MAC normalisée vers laquelle le signal a été envoyé.

        Raises:
            AssistantPerdirError: En cas de configuration invalide ou d'erreur réseau UDP.
        """
        target_mac = mac_address if mac_address is not None else self.default_mac
        target_ip = (broadcast_ip if broadcast_ip is not None else self.broadcast_ip).strip()
        target_port = port if port is not None else self.port

        if not target_ip:
            raise AssistantPerdirError("L'adresse IP de broadcast Wake-on-LAN est vide.")
        if not isinstance(target_port, int) or not (1 <= target_port <= 65535):
            raise AssistantPerdirError(f"Port UDP Wake-on-LAN invalide : {target_port}.")

        normalized_mac = self.normalize_mac(target_mac or "")
        packet = self.build_magic_packet(normalized_mac)

        try:
            await asyncio.to_thread(self._send_packet_sync, packet, target_ip, target_port)
            logger.info(
                f"Magic Packet Wake-on-LAN envoyé avec succès vers {normalized_mac} ({target_ip}:{target_port})."
            )
            return normalized_mac
        except OSError as e:
            logger.error(
                f"Échec réseau lors de l'envoi du Magic Packet vers {normalized_mac} ({target_ip}:{target_port}) : {e}",
                exc_info=True,
            )
            raise AssistantPerdirError(f"Impossible d'envoyer le paquet Wake-on-LAN : {e}")
        except Exception as e:
            logger.error(f"Erreur inattendue dans WakeOnLanService : {e}", exc_info=True)
            raise AssistantPerdirError(f"Erreur inattendue Wake-on-LAN : {e}")
