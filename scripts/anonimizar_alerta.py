"""Anonimiza alertas de vagas (.eml) para virarem fixtures de teste.

Uso:
    python scripts/anonimizar_alerta.py alerta.eml [...] --saida tests/fixtures \\
        --trocar "Seu Nome=Pessoa Exemplo" --trocar "Sua Cidade=Curitiba"

O que sai do e-mail, sempre:
- cabeçalhos de entrega (Received, DKIM, X-*...); o destinatário vira voce@example.org;
- a query de todo link (otpToken, midToken, trk, lipi e afins), deixando só o caminho;
- o link do seu perfil (/in/<slug>), o número do seu alerta e todas as imagens (foto de perfil, logos, pixels);
- a linha "Este e-mail foi enviado a <nome> (<título do perfil>)".
Os pares --trocar cobrem o resto (nome, cidade, instituição de ensino). O script falha se algum
token de login ou texto trocado continuar no resultado.
"""

import argparse
import re
import sys
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

DESTINATARIO = "voce@example.org"
_URL = re.compile(r"(https?://[^\s\"'<>?#]+)[?#][^\s\"'<>]*")
_PERFIL = re.compile(r"(linkedin\.com/(?:comm/)?in/)[^/\s\"'<>?]+")
_ALERTA_ID = re.compile(r"(/jobs/jam/manage/)\d+")
_IMG_SRC = re.compile(r"(<img\b[^>]*?\bsrc=)(\"[^\"]*\"|'[^']*')", re.IGNORECASE)
_RODAPE = re.compile(r"(foi enviado a )[^<\n]+")
_SUSPEITOS = re.compile(r"otpToken|midToken|midSig|trkEmail|lipi=|savedSearchId")


def _variantes(texto: str) -> re.Pattern:
    """Casa o texto também com acentos em entidade HTML (á, &aacute;, &#225;)."""
    partes = []
    for c in texto:
        if ord(c) < 128:
            partes.append(re.escape(c))
        else:
            partes.append(f"(?:{re.escape(c)}|&[a-zA-Z]+;|&#{ord(c)};|&#x{ord(c):x};)")
    return re.compile("".join(partes), re.IGNORECASE)


def limpar(texto: str, trocas: list[tuple[str, str]], html: bool) -> str:
    texto = _URL.sub(r"\1", texto)
    texto = _PERFIL.sub(r"\1pessoa-exemplo", texto)
    texto = _ALERTA_ID.sub(r"\g<1>0", texto)
    texto = _RODAPE.sub(r"\1Pessoa Exemplo (Título do perfil)", texto)
    if html:
        texto = _IMG_SRC.sub(r'\1""', texto)
    for original, novo in trocas:
        texto = _variantes(original).sub(novo, texto)
    return texto


def anonimizar(bruto: bytes, trocas: list[tuple[str, str]], numero: int) -> EmailMessage:
    msg = BytesParser(policy=policy.default).parsebytes(bruto)
    texto = msg.get_body(preferencelist=("plain",))
    html = msg.get_body(preferencelist=("html",))

    novo = EmailMessage()
    novo["From"] = msg["From"]
    novo["To"] = DESTINATARIO
    assunto = str(msg.get("Subject", ""))
    for original, troca in trocas:
        assunto = _variantes(original).sub(troca, assunto)
    novo["Subject"] = assunto
    novo["Date"] = msg["Date"]
    novo["Message-ID"] = f"<alerta-vagas-{numero}@linkedin.example>"
    # Alertas reais têm List-Unsubscribe: é o que faria o filtro descartá-los como newsletter.
    novo["List-Unsubscribe"] = "<https://www.linkedin.com/job-alert-email-unsubscribe>"
    if texto is not None:
        novo.set_content(limpar(texto.get_content(), trocas, html=False))
    if html is not None:
        conteudo = limpar(html.get_content(), trocas, html=True)
        if texto is not None:
            novo.add_alternative(conteudo, subtype="html")
        else:
            novo.set_content(conteudo, subtype="html")

    resultado = novo.as_string()
    sobras = [m.group() for m in _SUSPEITOS.finditer(resultado)]
    sobras += [o for o, _ in trocas if _variantes(o).search(resultado)]
    if sobras:
        raise ValueError(f"ainda há dados sensíveis: {sorted(set(sobras))}")
    return novo


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("arquivos", nargs="+", type=Path)
    parser.add_argument("--saida", type=Path, required=True)
    parser.add_argument("--prefixo", default="linkedin_")
    parser.add_argument("--trocar", action="append", default=[], metavar="ORIGINAL=NOVO")
    args = parser.parse_args(argv)
    trocas = []
    for par in args.trocar:
        original, _, novo = par.partition("=")
        if not original:
            parser.error(f"--trocar inválido: {par!r}")
        trocas.append((original, novo))
    # Textos maiores primeiro: "Nome Sobrenome" antes de "Nome".
    trocas.sort(key=lambda t: -len(t[0]))

    args.saida.mkdir(parents=True, exist_ok=True)
    for numero, arquivo in enumerate(sorted(args.arquivos), start=1):
        novo = anonimizar(arquivo.read_bytes(), trocas, numero)
        destino = args.saida / f"{args.prefixo}{numero:02d}.eml"
        destino.write_bytes(novo.as_bytes(policy=policy.SMTP.clone(max_line_length=998)))
        print(f"{arquivo.name} -> {destino} ({destino.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
