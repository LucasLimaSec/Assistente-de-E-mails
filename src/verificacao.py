"""Verificações do `main.py --check`: config, banco, chaves e conexões."""

import asyncio
import imaplib
import os
import urllib.request
from dataclasses import dataclass

import anthropic
import telegram
import telegram.error

from src import storage
from src.config import caminho_banco, perfil, perfil_vagas, validar_config
from src.email_reader import pasta_enviados
from src.llm import criar_provedor

TIMEOUT = 20


@dataclass
class Resultado:
    nome: str
    ok: bool
    detalhe: str


def verificar_tudo(cfg: dict) -> list[Resultado]:
    erros = validar_config(cfg)
    if erros:
        # Sem config válido as demais verificações não fazem sentido.
        return [Resultado("Config", False, "; ".join(erros))]

    resultados = [Resultado("Config", True, "config.yaml válido"), verificar_banco(cfg)]
    resultados += verificar_ia(cfg)
    resultados.append(verificar_perfil(cfg))
    if (cfg.get("vagas") or {}).get("enabled"):
        resultados.append(verificar_vagas(cfg))
    resultados.append(verificar_telegram())
    for conta in cfg["contas"]:
        resultados.append(verificar_conta(conta))
    if cfg.get("agenda", {}).get("enabled"):
        resultados.append(verificar_agenda())
    return resultados


def verificar_banco(cfg: dict) -> Resultado:
    caminho = caminho_banco(cfg)
    try:
        conn = storage.conectar(caminho)
        nomes = storage.tabelas(conn)
        conn.close()
    except Exception as e:
        dica = ""
        if "unable to open" in str(e) or isinstance(e, PermissionError):
            dica = f"; a pasta data/ deve pertencer ao UID {os.getuid()} (veja o README)"
        return Resultado("Banco", False, f"{caminho}: {e}{dica}")
    return Resultado("Banco", True, f"{caminho} ({len(nomes)} tabelas: {', '.join(nomes)})")


def verificar_ia(cfg: dict) -> list[Resultado]:
    """Testa o provedor principal e a reserva (llm.provider e llm.fallback)."""
    llm = cfg["llm"]
    resultados = []
    for papel, nome in (("principal", llm["provider"]), ("reserva", llm.get("fallback", "none"))):
        if nome == "none" or (papel == "reserva" and nome == llm["provider"]):
            continue
        rotulo = f"IA {papel} ({nome})"
        if nome == "regras":
            resultados.append(Resultado(rotulo, True, "sem IA, sempre disponível"))
        elif nome == "claude":
            r = verificar_anthropic(llm["claude"]["model"])
            resultados.append(Resultado(rotulo, r.ok, r.detalhe))
        else:
            ok, detalhe = criar_provedor(nome, cfg).disponivel()
            resultados.append(Resultado(rotulo, ok, detalhe))
    return resultados


def verificar_perfil(cfg: dict) -> Resultado:
    variavel = (cfg.get("oportunidades") or {}).get("perfil_env", "PERFIL_OPORTUNIDADES")
    texto = perfil(cfg)
    if not texto:
        return Resultado("Perfil", False, f"{variavel} vazio no .env; as oportunidades ficam sem ordem de aderência")
    return Resultado("Perfil", True, f"{len(texto)} caracteres")


def verificar_vagas(cfg: dict) -> Resultado:
    vagas = cfg["vagas"]
    variavel = vagas.get("perfil_env", "PERFIL_VAGAS")
    fontes = ", ".join(vagas.get("fontes") or [])
    proprio = bool(os.environ.get(variavel, "").strip()) if variavel else False
    texto = perfil_vagas(cfg)
    if not texto:
        return Resultado("Vagas", False, f"{variavel} e o perfil de oportunidades vazios no .env; "
                                         f"as vagas ficam sem nota de aderência (fontes: {fontes})")
    origem = variavel if proprio else "perfil de oportunidades (PERFIL_VAGAS vazio)"
    return Resultado("Vagas", True, f"perfil de vagas: {len(texto)} caracteres de {origem}; fontes: {fontes}")


def verificar_anthropic(modelo: str) -> Resultado:
    nome = "Claude API"
    chave = os.environ.get("ANTHROPIC_API_KEY")
    if not chave:
        return Resultado(nome, False, "ANTHROPIC_API_KEY não definida no .env")
    # models.retrieve não gera custo e confirma a chave e o modelo de uma vez.
    client = anthropic.Anthropic(api_key=chave, timeout=TIMEOUT, max_retries=1)
    try:
        info = client.models.retrieve(modelo)
    except anthropic.AuthenticationError:
        return Resultado(nome, False, "chave recusada (401); confira ANTHROPIC_API_KEY")
    except anthropic.PermissionDeniedError:
        return Resultado(nome, False, f"chave sem permissão para {modelo} (403)")
    except anthropic.NotFoundError:
        return Resultado(nome, False, f"modelo {modelo!r} não encontrado; confira llm.model")
    except anthropic.APIStatusError as e:
        return Resultado(nome, False, f"erro {e.status_code} da API")
    except anthropic.APIConnectionError:
        return Resultado(nome, False, "sem conexão com api.anthropic.com")
    return Resultado(nome, True, f"chave válida, modelo {info.id} disponível")


def verificar_telegram() -> Resultado:
    nome = "Telegram"
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return Resultado(nome, False, "TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID precisam estar no .env")

    async def consultar():
        async with telegram.Bot(token) as bot:
            eu = await bot.get_me()
            chat = await bot.get_chat(chat_id)
            return eu, chat

    try:
        eu, chat = asyncio.run(consultar())
    except telegram.error.InvalidToken:
        return Resultado(nome, False, "token recusado; confira TELEGRAM_BOT_TOKEN")
    except telegram.error.BadRequest as e:
        return Resultado(nome, False, f"chat {chat_id} inacessível ({e.message}); mande /start ao bot")
    except telegram.error.NetworkError as e:
        return Resultado(nome, False, f"sem conexão com o Telegram ({e.message})")
    quem = chat.first_name or chat.title or chat_id
    return Resultado(nome, True, f"bot @{eu.username} acessa o chat de {quem}")


def verificar_conta(conta: dict) -> Resultado:
    nome = f"E-mail [{conta['nome']}]"
    if conta["tipo"] != "imap":
        return Resultado(nome, False, f"tipo {conta['tipo']!r} ainda não implementado")
    endereco = os.environ.get(conta["endereco_env"])
    senha = os.environ.get(conta["senha_env"])
    faltando = [var for var, valor in ((conta["endereco_env"], endereco), (conta["senha_env"], senha)) if not valor]
    if faltando:
        return Resultado(nome, False, f"{' e '.join(faltando)} não definida(s) no .env")
    try:
        imap = imaplib.IMAP4_SSL(conta["servidor"], conta["porta"], timeout=TIMEOUT)
    except OSError as e:
        return Resultado(nome, False, f"sem conexão com {conta['servidor']}:{conta['porta']} ({e})")
    try:
        imap.login(endereco, senha)
        status, dados = imap.select("INBOX", readonly=True)
        if status != "OK":
            return Resultado(nome, False, "login ok, mas não abriu a caixa de entrada")
        total = int(dados[0])
        enviados = pasta_enviados(imap)
    except imaplib.IMAP4.error as e:
        return Resultado(nome, False, f"login recusado ({e}); use uma senha de app")
    finally:
        try:
            imap.logout()
        except (imaplib.IMAP4.error, OSError):
            pass
    pasta = (f"pasta de enviados {enviados}" if enviados
             else "pasta de enviados NÃO encontrada (respostas suas não vão fechar tarefas)")
    return Resultado(nome, True, f"{endereco} conectado, {total} mensagens na caixa de entrada, {pasta}")


def verificar_agenda() -> Resultado:
    nome = "Google Agenda"
    url = os.environ.get("GOOGLE_AGENDA_ICAL_URL")
    if not url:
        return Resultado(nome, False, "GOOGLE_AGENDA_ICAL_URL não definida no .env")
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as resposta:
            inicio = resposta.read(64)
    except OSError as e:
        return Resultado(nome, False, f"não foi possível baixar a agenda ({e})")
    if not inicio.lstrip().startswith(b"BEGIN:VCALENDAR"):
        return Resultado(nome, False, "a URL não retornou um calendário iCal")
    return Resultado(nome, True, "endereço iCal acessível")
