"""Lê os alertas de vagas do LinkedIn: um e-mail traz várias vagas, e cada uma vira um item.

O parser procura os links /jobs/view/<id> e o texto dentro deles, sem depender de classes CSS,
que mudam com mais frequência. Em cada cartão de vaga, o primeiro texto é o título e o que tem
" · " é "Empresa · Local". O resto (ex-alunos, "Recrutando agora", salário) é ignorado, exceto o
selo de Candidatura simplificada (Easy Apply).
"""

import re
from dataclasses import dataclass
from email.message import EmailMessage
from html.parser import HTMLParser

_ID_VAGA = re.compile(r"/jobs/view/(\d+)")
_EASY_APPLY = {"candidatura simplificada", "easy apply"}
_SEPARADOR = " · "
_TAGS_IGNORADAS = {"style", "script", "head", "title"}


@dataclass
class Vaga:
    linkedin_id: str
    titulo: str
    empresa: str
    local: str
    easy_apply: bool

    @property
    def link(self) -> str:
        """Link limpo, sem rastreio nem tokens de login."""
        return link_vaga(self.linkedin_id)


def link_vaga(linkedin_id: str) -> str:
    return f"https://www.linkedin.com/jobs/view/{linkedin_id}/"


class _LeitorAlerta(HTMLParser):
    """Junta os textos de cada link de vaga, na ordem em que aparecem."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[str | None] = []    # pilha de <a>: id da vaga de cada link aberto
        self.ignorando = 0
        self.textos: dict[str, list[str]] = {}

    def handle_starttag(self, tag, attrs):
        if tag in _TAGS_IGNORADAS:
            self.ignorando += 1
        elif tag == "a":
            achado = _ID_VAGA.search(dict(attrs).get("href") or "")
            self.links.append(achado.group(1) if achado else None)

    def handle_endtag(self, tag):
        if tag in _TAGS_IGNORADAS:
            self.ignorando = max(0, self.ignorando - 1)
        elif tag == "a" and self.links:
            self.links.pop()

    def handle_data(self, data):
        texto = " ".join(data.split())
        if not texto or self.ignorando:
            return
        # O LinkedIn aninha <a> dentro de <a>: vale o link de vaga mais interno.
        vaga = next((v for v in reversed(self.links) if v), None)
        if vaga:
            self.textos.setdefault(vaga, []).append(texto)


def extrair_vagas_html(html: str) -> list[Vaga]:
    leitor = _LeitorAlerta()
    leitor.feed(html)
    leitor.close()
    vagas = []
    for linkedin_id, textos in leitor.textos.items():
        titulo = textos[0]
        if _SEPARADOR in titulo:          # link sem título (só empresa e local): não é um cartão
            continue
        detalhe = next((t for t in textos[1:] if _SEPARADOR in t), "")
        empresa, _, local = detalhe.rpartition(_SEPARADOR) if detalhe else ("", "", "")
        easy = any(t.lower() in _EASY_APPLY for t in textos[1:])
        vagas.append(Vaga(linkedin_id, titulo, empresa.strip(), local.strip(), easy))
    return vagas


def extrair_vagas(msg: EmailMessage) -> list[Vaga]:
    """Vagas do alerta, na ordem do e-mail, sem repetir. Lista vazia = formato não reconhecido."""
    parte = msg.get_body(preferencelist=("html",))
    if parte is None:
        return []
    try:
        html = parte.get_content()
    except (LookupError, UnicodeDecodeError):
        html = (parte.get_payload(decode=True) or b"").decode("utf-8", errors="replace")
    return extrair_vagas_html(html)
