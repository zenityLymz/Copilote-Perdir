import html
from html.parser import HTMLParser
from typing import Optional, List, Tuple
from bs4 import BeautifulSoup
import re
from email.utils import parseaddr

from src.utils.logger import get_logger

# Initialisation du logger pour le module
logger = get_logger(__name__)

def clean_html_content(raw_html: str) -> str:
    """
    Nettoie le contenu HTML d'un e-mail pour en extraire uniquement le texte brut.
    Crucial pour préparer un e-mail avant de l'envoyer au TriageAgent (Pipeline A) 
    ou de générer ses embeddings vectoriels.

    Args:
        raw_html (str): Le corps du message au format HTML brut.

    Returns:
        str: Le texte extrait et nettoyé des balises et scripts.
    """
    if not raw_html or not isinstance(raw_html, str):
        return ""

    try:
        # Initialisation de BeautifulSoup avec le parser standard de Python
        soup = BeautifulSoup(raw_html, "html.parser")

        # Destruction des balises invisibles ou polluantes
        for script_or_style in soup(["script", "style", "head", "title", "meta"]):
            script_or_style.decompose()

        # Extraction du texte en utilisant un saut de ligne comme séparateur de blocs
        text = soup.get_text(separator="\n")

        # Nettoyage des espaces superflus et des sauts de ligne multiples
        lines = (line.strip() for line in text.splitlines())
        chunks = (phrase.strip() for line in lines for phrase in line.split("  "))
        
        # Reconstitution d'un texte propre et aéré
        cleaned_text = "\n".join(chunk for chunk in chunks if chunk)

        return cleaned_text

    except Exception as e:
        logger.error(f"Échec du nettoyage HTML : {e}", exc_info=True)
        # Dégradation gracieuse : on renvoie la chaîne d'origine au lieu de crasher le pipeline
        return raw_html

    
def extract_email_address(header_string: str) -> Optional[str]:
    """
    Extrait l'adresse e-mail pure à partir d'un en-tête d'expéditeur complexe.
    Exemple: "Jean Dupont <jean.dupont@ac-lyon.fr>" -> "jean.dupont@ac-lyon.fr"

    Args:
        header_string (str): La chaîne de l'en-tête (From) contenant le contact.

    Returns:
        Optional[str]: L'adresse e-mail isolée, ou None si le format n'est pas reconnu.
    """
    # 1. Vérification défensive des types et de la validité de l'entrée
    if not header_string or not isinstance(header_string, str):
        return None

    try:
        # 2. Utilisation de la librairie standard (robuste pour la norme RFC 2822)
        # parseaddr renvoie un tuple ('Nom complet', 'adresse@email.com')
        _, email_address = parseaddr(header_string)
        
        if email_address and '@' in email_address:
            return email_address.strip().lower()
        
        # 3. Fallback (Solution de repli) : Regex si l'en-tête est sévèrement malformé
        # Cherche le motif standard d'un e-mail n'importe où dans la chaîne
        match = re.search(r'[\w\.-]+@[\w\.-]+\.\w+', header_string)
        if match:
            return match.group(0).strip().lower()

        # Si on arrive ici, c'est qu'aucune adresse valide n'a pu être extraite
        return None
        
    except Exception as e:
        logger.warning(f"Erreur inattendue lors de l'extraction de l'e-mail depuis '{header_string}' : {e}")
        return None

    
def estimate_token_count(text: str) -> int:
    """
    Estime de manière heuristique le nombre de tokens d'une chaîne de caractères.
    Permet de sécuriser l'envoi vers l'API Gemini ou l'API d'embeddings en évitant 
    les erreurs de dépassement de la fenêtre de contexte.

    Args:
        text (str): Le texte dont on souhaite évaluer la taille.

    Returns:
        int: Une estimation du nombre de tokens.
    """
    if not text or not isinstance(text, str):
        return 0
        
    try:
        # Heuristique prudente pour la langue française : ~3 caractères = 1 token.
        # On utilise la division entière (//) pour des raisons de performance.
        # On ajoute un "buffer" arbitraire de 5 tokens pour couvrir d'éventuels 
        # marqueurs de début/fin de séquence ajoutés par le modèle en interne.
        estimation = (len(text) // 3) + 5
        
        return estimation
        
    except Exception as e:
        logger.warning(f"Erreur inattendue lors de l'estimation des tokens : {e}")
        # Dégradation gracieuse : on calcule rudimentairement pour éviter de crasher
        return len(str(text)) // 3
    

def truncate_text_for_llm(text: str, max_tokens: int) -> str:
    """
    Tronque intelligemment un texte s'il dépasse une certaine limite de tokens.
    Coupe proprement (au dernier point ou saut de ligne) plutôt qu'en plein milieu d'un mot.

    Args:
        text (str): Le texte source à potentiellement raccourcir.
        max_tokens (int): La limite de tolérance haute de tokens.

    Returns:
        str: Le texte tronqué (avec un indicateur "[...]") ou le texte original.
    """
    if not text or not isinstance(text, str):
        return ""
        
    try:
        # Conversion de la limite de tokens en limite de caractères 
        # (Basé sur notre heuristique : 1 token ~ 3 caractères)
        max_chars = max_tokens * 3
        
        # Si le texte est déjà dans les limites, on le retourne intact
        if len(text) <= max_chars:
            return text
            
        # Coupe brute initiale à la limite autorisée
        truncated = text[:max_chars]
        
        # Recherche du meilleur point de coupure naturel en partant de la fin
        # 1er choix : Le dernier saut de ligne (le plus propre)
        cut_index = truncated.rfind('\n')
        
        # 2ème choix : Si pas de saut de ligne, on cherche la fin d'une phrase
        if cut_index == -1:
            cut_index = truncated.rfind('. ')
            
        # 3ème choix : Si pas de point, on cherche au moins un espace pour ne pas couper un mot
        if cut_index == -1:
            cut_index = truncated.rfind(' ')
            
        # Si un point de coupure logique a été trouvé, on réajuste la chaîne
        if cut_index > 0:
            # On inclut le point final s'il s'agit d'une fin de phrase
            if truncated[cut_index] == '.':
                cut_index += 1
            truncated = truncated[:cut_index]
            
        # Ajout d'une balise claire pour informer le LLM (et le Perdir) de la coupure
        return truncated.strip() + "\n\n... [DOCUMENT TRONQUÉ CAR TROP LONG] ..."
        
    except Exception as e:
        logger.warning(f"Erreur inattendue lors de la troncature du texte : {e}")
        # Dégradation gracieuse : coupe de force sans réflexion
        return text[:(max_tokens * 3)] + " [...]"


_TELEGRAM_TAG_MAP = {
    "b": "b",
    "strong": "b",
    "i": "i",
    "em": "i",
    "u": "u",
    "ins": "u",
    "s": "s",
    "strike": "s",
    "del": "s",
    "code": "code",
    "pre": "pre",
    "blockquote": "blockquote",
    "tg-spoiler": "tg-spoiler",
    "a": "a",
}

_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BLOCK_TAGS = {"p", "div", "ul", "ol", "tr", "section", "article", "header", "footer"}
_SKIP_CONTENT_TAGS = {"script", "style", "head", "title"}
_ALLOWED_HREF_SCHEMES = ("http://", "https://", "mailto:", "tg://")
_EMAIL_ANGLE_RE = re.compile(r"<([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})>")
_CODE_LANG_RE = re.compile(r"^language-[A-Za-z0-9_+-]+$")


class _TelegramHTMLSanitizer(HTMLParser):
    """
    Parseur HTML léger convertissant du HTML arbitraire en HTML strictement
    compatible avec le ParseMode.HTML de l'API Telegram.
    Garantit une imbrication et une fermeture valides de toutes les balises.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: List[str] = []
        # Pile des balises Telegram réellement ouvertes dans la sortie : (nom_canonique, balise_ouvrante)
        self._emitted_stack: List[Tuple[str, str]] = []
        # Pile des balises sources qui influencent l'état : (tag_source, a_ouvert_une_balise, nom_canonique)
        self._source_stack: List[Tuple[str, bool, str]] = []
        self._skip_depth: int = 0
        self._strip_next_leading_ws: bool = False

    def _ends_with_newlines(self, count: int) -> bool:
        tail = "".join(self._parts[-4:]) if self._parts else ""
        return tail.endswith("\n" * count)

    def _strip_trailing_spaces(self) -> None:
        while self._parts:
            last = self._parts[-1]
            stripped = last.rstrip(" \t")
            if stripped != last:
                if stripped:
                    self._parts[-1] = stripped
                    break
                self._parts.pop()
            else:
                break

    def _ensure_newline(self, count: int = 1) -> None:
        if not self._parts:
            return
        self._strip_trailing_spaces()
        if not self._parts:
            return
        for needed in range(count, 0, -1):
            if self._ends_with_newlines(needed):
                missing = count - needed
                if missing > 0:
                    self._parts.append("\n" * missing)
                return
        self._parts.append("\n" * count)

    def _open_emitted_tag(self, canonical: str, open_html: str) -> bool:
        # Évite d'imbriquer deux balises identiques (ex: <b> dans <h3>)
        if canonical in {"b", "i", "u", "s", "tg-spoiler"} and any(t == canonical for t, _ in self._emitted_stack):
            return False
        self._parts.append(open_html)
        self._emitted_stack.append((canonical, open_html))
        return True

    def _close_emitted_tag(self, canonical: str) -> None:
        idx = -1
        for i in range(len(self._emitted_stack) - 1, -1, -1):
            if self._emitted_stack[i][0] == canonical:
                idx = i
                break
        if idx == -1:
            return

        # Fermer dans l'ordre LIFO les balises internes pour garantir une imbrication stricte
        to_reopen: List[Tuple[str, str]] = []
        while len(self._emitted_stack) - 1 > idx:
            inner_tag, inner_open = self._emitted_stack.pop()
            self._parts.append(f"</{inner_tag}>")
            to_reopen.append((inner_tag, inner_open))

        target_tag, _ = self._emitted_stack.pop()
        self._parts.append(f"</{target_tag}>")

        # Réouvrir les balises internes dans leur ordre d'origine
        for inner_tag, inner_open in reversed(to_reopen):
            self._parts.append(inner_open)
            self._emitted_stack.append((inner_tag, inner_open))

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in _SKIP_CONTENT_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        attrs_dict = {k.lower(): (v or "") for k, v in attrs}

        if tag_lower in _HEADING_TAGS:
            self._ensure_newline(2)
            opened = self._open_emitted_tag("b", "<b>")
            self._source_stack.append((tag_lower, opened, "b"))
            self._strip_next_leading_ws = True
            return

        if tag_lower == "br":
            self._strip_trailing_spaces()
            self._parts.append("\n")
            self._strip_next_leading_ws = True
            return

        if tag_lower == "hr":
            self._ensure_newline(1)
            self._parts.append("──────────\n")
            self._strip_next_leading_ws = True
            return

        if tag_lower == "li":
            self._ensure_newline(1)
            self._parts.append("• ")
            self._strip_next_leading_ws = True
            return

        if tag_lower in _BLOCK_TAGS:
            self._ensure_newline(1)
            self._strip_next_leading_ws = True
            return

        if tag_lower == "span":
            classes = attrs_dict.get("class", "").split()
            if "tg-spoiler" in classes:
                opened = self._open_emitted_tag("tg-spoiler", "<tg-spoiler>")
                self._source_stack.append(("span", opened, "tg-spoiler"))
            else:
                self._source_stack.append(("span", False, ""))
            return

        canonical = _TELEGRAM_TAG_MAP.get(tag_lower)
        if not canonical:
            return

        if canonical == "a":
            href = attrs_dict.get("href", "").strip()
            if href.lower().startswith(_ALLOWED_HREF_SCHEMES):
                safe_href = html.escape(href, quote=True)
                opened = self._open_emitted_tag("a", f'<a href="{safe_href}">')
                self._source_stack.append((tag_lower, opened, "a"))
            else:
                self._source_stack.append((tag_lower, False, ""))
            return

        if canonical == "code":
            classes = attrs_dict.get("class", "").split()
            lang_class = next((c for c in classes if _CODE_LANG_RE.match(c)), None)
            in_pre = any(t == "pre" for t, _ in self._emitted_stack)
            open_html = f'<code class="{lang_class}">' if (lang_class and in_pre) else "<code>"
            opened = self._open_emitted_tag("code", open_html)
            self._source_stack.append((tag_lower, opened, "code"))
            return

        if canonical == "blockquote":
            open_html = "<blockquote expandable>" if "expandable" in attrs_dict else "<blockquote>"
            opened = self._open_emitted_tag("blockquote", open_html)
            self._source_stack.append((tag_lower, opened, "blockquote"))
            return

        opened = self._open_emitted_tag(canonical, f"<{canonical}>")
        self._source_stack.append((tag_lower, opened, canonical))

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower in _SKIP_CONTENT_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return

        if tag_lower in _HEADING_TAGS:
            for i in range(len(self._source_stack) - 1, -1, -1):
                src_tag, opened, canonical = self._source_stack[i]
                if src_tag == tag_lower:
                    self._source_stack.pop(i)
                    if opened:
                        self._close_emitted_tag(canonical)
                    break
            self._ensure_newline(1)
            self._strip_next_leading_ws = True
            return

        if tag_lower in _BLOCK_TAGS or tag_lower == "li":
            self._ensure_newline(1)
            self._strip_next_leading_ws = True
            return

        if tag_lower == "span" or tag_lower in _TELEGRAM_TAG_MAP:
            for i in range(len(self._source_stack) - 1, -1, -1):
                src_tag, opened, canonical = self._source_stack[i]
                if src_tag == tag_lower:
                    self._source_stack.pop(i)
                    if opened and canonical:
                        self._close_emitted_tag(canonical)
                    break

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return

        text = data.replace("\xa0", " ")
        if self._strip_next_leading_ws:
            # Ne consomme que les espaces/retours induits par la structure HTML
            if text.strip() == "":
                return
            text = text.lstrip(" \t\r\n")
            self._strip_next_leading_ws = False

        # Évite les doubles puces si un <li> contenait déjà "• " ou "- "
        if self._parts and self._parts[-1] == "• ":
            if text.startswith(("• ", "- ")):
                text = text[2:]

        self._parts.append(html.escape(text, quote=False))

    def get_sanitized_html(self) -> str:
        while self._emitted_stack:
            tag_name, _ = self._emitted_stack.pop()
            self._parts.append(f"</{tag_name}>")

        result = "".join(self._parts)
        result = re.sub(r"[ \t]+\n", "\n", result)
        result = re.sub(r"\n{3,}", "\n\n", result)
        return result.strip()


def sanitize_telegram_html(text: str) -> str:
    """
    Nettoie et normalise un texte HTML pour garantir sa compatibilité stricte
    avec ParseMode.HTML de l'API Telegram.

    Convertit les balises structurelles courantes (<h1>-<h6> en gras, <br>/<p>
    en retours à la ligne, <li> en puces), supprime les balises non supportées,
    échappe les caractères spéciaux (<, >, &) ainsi que les adresses e-mail
    entre chevrons, et garantit la fermeture correcte de toutes les balises.

    Args:
        text (str): Le texte potentiellement enrichi en HTML généré par le LLM.

    Returns:
        str: Un texte HTML valide prêt à être envoyé via Telegram ParseMode.HTML.
    """
    if not text or not isinstance(text, str):
        return ""

    try:
        # Pré-échappement des adresses e-mail entre chevrons (ex: <nom@domaine.fr>)
        # afin que HTMLParser ne les interprète pas comme des balises HTML inconnues.
        prepared = _EMAIL_ANGLE_RE.sub(r"&lt;\1&gt;", text)

        sanitizer = _TelegramHTMLSanitizer()
        sanitizer.feed(prepared)
        sanitizer.close()
        return sanitizer.get_sanitized_html()

    except Exception as e:
        logger.warning(f"Échec du nettoyage HTML Telegram, repli sur texte échappé : {e}")
        return html.escape(text, quote=False)


def _extract_unclosed_telegram_tags(fragment: str) -> List[Tuple[str, str]]:
    """
    Identifie la pile des balises HTML Telegram encore ouvertes à la fin d'un fragment.
    Utilisé par split_telegram_message pour préserver la validité HTML entre deux morceaux.
    """
    open_tags: List[Tuple[str, str]] = []
    tag_re = re.compile(r"<(/?)([a-zA-Z0-9-]+)([^>]*)>")
    for match in tag_re.finditer(fragment):
        is_closing = bool(match.group(1))
        tag_name = match.group(2).lower()
        if tag_name not in _TELEGRAM_TAG_MAP:
            continue
        if not is_closing:
            open_tags.append((tag_name, match.group(0)))
        else:
            for i in range(len(open_tags) - 1, -1, -1):
                if open_tags[i][0] == tag_name:
                    open_tags.pop(i)
                    break
    return open_tags


def split_telegram_message(text: str, max_length: int = 4096) -> List[str]:
    """
    Découpe un texte trop long en plusieurs morceaux pour respecter 
    la limite de caractères de l'API Telegram.
    
    Tente de couper intelligemment sur les sauts de ligne pour éviter 
    de casser des phrases, ne coupe jamais au milieu d'une balise HTML, et
    referme/réouvre proprement les balises HTML Telegram à cheval sur deux morceaux.

    Args:
        text (str): Le texte généré par l'IA à envoyer.
        max_length (int): La limite maximale de Telegram (4096).

    Returns:
        List[str]: Une liste contenant les différents morceaux du message.
    """
    if not text:
        return []

    chunks: List[str] = []
    remaining = text

    while len(remaining) > max_length:
        # Marge réservée pour d'éventuelles balises de fermeture ajoutées en fin de morceau
        effective_limit = max(1, max_length - 64) if max_length > 128 else max_length

        # On cherche le dernier saut de ligne présent AVANT la limite
        split_index = remaining.rfind("\n", 0, effective_limit)

        # Si on ne trouve aucun saut de ligne (texte très compact), on coupe à la limite
        if split_index <= 0:
            split_index = effective_limit

        # Ne jamais couper en plein milieu d'une balise HTML (<...>)
        last_lt = remaining.rfind("<", 0, split_index)
        last_gt = remaining.rfind(">", 0, split_index)
        if last_lt > last_gt and last_lt > 0:
            split_index = last_lt

        raw_chunk = remaining[:split_index]
        open_tags = _extract_unclosed_telegram_tags(raw_chunk)

        if open_tags:
            closing_suffix = "".join(f"</{tag_name}>" for tag_name, _ in reversed(open_tags))
            reopen_prefix = "".join(open_html for _, open_html in open_tags)
            chunks.append(raw_chunk + closing_suffix)
            remaining = reopen_prefix + remaining[split_index:].lstrip()
        else:
            chunks.append(raw_chunk)
            remaining = remaining[split_index:].lstrip()

    # S'il reste du texte à la fin de la boucle, on l'ajoute
    if remaining:
        chunks.append(remaining)

    return chunks

import io

# Imports conditionnels pour éviter un crash si les dépendances ne sont pas installées
try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

try:
    import docx
except ImportError:
    docx = None

def extract_text_from_attachment(part, filename: str) -> str:
    """
    Extrait le texte brut d'une pièce jointe (PDF, DOCX, TXT) de manière sécurisée.
    Conçu pour être léger sur un Raspberry Pi.
    """
    if not filename:
        return ""

    ext = filename.split('.')[-1].lower()
    if ext not in ['txt', 'pdf', 'docx', 'doc']:
        return ""

    try:
        payload = part.get_payload(decode=True)
        if not payload:
            return ""

        # --- Sécurisation du type binaire ---
        # Si l'e-mail est mal formé et renvoie une chaîne au lieu d'octets,
        # on la force en binaire pour ne pas faire crasher io.BytesIO.
        if isinstance(payload, str):
            charset = part.get_content_charset() or 'utf-8'
            payload = payload.encode(charset, errors='replace')

        if ext == 'txt':
            return payload.decode(part.get_content_charset() or 'utf-8', errors='replace')

        elif ext == 'pdf' and PdfReader:
            reader = PdfReader(io.BytesIO(payload))
            # On limite la lecture aux 10 premières pages pour préserver le CPU du Raspberry
            text_pages = [page.extract_text() for page in reader.pages[:10] if page.extract_text()]
            return "\n".join(text_pages)

        elif ext == 'docx' and docx:
            doc = docx.Document(io.BytesIO(payload))
            return "\n".join([paragraph.text for paragraph in doc.paragraphs])

        elif ext == 'doc':
            return "[Format obsolète (.doc) non analysé. Demandez un format .docx ou .pdf]"
            
        else:
            return f"[Impossible de lire le fichier {filename} : bibliothèques manquantes]"

    except Exception as e:
        logger.error(f"Erreur lors de la lecture de la PJ '{filename}' : {e}")
        return f"[Erreur technique lors de la lecture du fichier {filename}]"