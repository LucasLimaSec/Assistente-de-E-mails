"""Carrega e valida o config.yaml."""

import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

DIAS_SEMANA = ["seg", "ter", "qua", "qui", "sex", "sab", "dom"]
TIPOS_CONTA = {"imap", "outlook_oauth"}
PROVEDORES_LLM = {"regras", "ollama", "claude"}
FALLBACKS_LLM = {"none", "regras", "ollama"}
MODOS_RASCUNHO = {"sob_demanda", "lote"}
_HORARIO = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def carregar_config(caminho: str | Path) -> dict:
    caminho = Path(caminho).resolve()
    with open(caminho, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg["_pasta"] = caminho.parent
    return cfg


def caminho_banco(cfg: dict) -> Path:
    banco = Path(cfg["geral"]["banco"])
    return banco if banco.is_absolute() else cfg["_pasta"] / banco


def perfil(cfg: dict) -> str:
    """Perfil profissional (do .env), usado para avaliar oportunidades e escrever rascunhos."""
    variavel = (cfg.get("oportunidades") or {}).get("perfil_env")
    return os.environ.get(variavel, "").strip() if variavel else ""


def perfil_vagas(cfg: dict) -> str:
    """Perfil para avaliar vagas de emprego (do .env); vazio = usa o perfil de oportunidades."""
    variavel = (cfg.get("vagas") or {}).get("perfil_env")
    texto = os.environ.get(variavel, "").strip() if variavel else ""
    return texto or perfil(cfg)


def validar_config(cfg: dict) -> list[str]:
    """Retorna a lista de erros encontrados (vazia se o config está ok)."""
    erros = []

    geral = cfg.get("geral") or {}
    try:
        ZoneInfo(str(geral.get("fuso_horario")))
    except (ZoneInfoNotFoundError, ValueError):
        erros.append(f"geral.fuso_horario inválido: {geral.get('fuso_horario')!r}")
    if not _HORARIO.match(str(geral.get("horario_relatorio", ""))):
        erros.append("geral.horario_relatorio deve estar no formato HH:MM")
    dias = geral.get("dias_uteis") or []
    if not dias or any(d not in DIAS_SEMANA for d in dias):
        erros.append(f"geral.dias_uteis deve listar dias entre {DIAS_SEMANA}")
    if not geral.get("banco"):
        erros.append("geral.banco não definido")

    contas = cfg.get("contas") or []
    if not contas:
        erros.append("nenhuma conta de e-mail em 'contas'")
    nomes = [c.get("nome") for c in contas]
    if len(set(nomes)) != len(nomes):
        erros.append("contas: nomes repetidos")
    for i, conta in enumerate(contas):
        rotulo = f"contas[{conta.get('nome') or i}]"
        if not conta.get("nome"):
            erros.append(f"{rotulo}: falta 'nome'")
        if not conta.get("endereco_env"):
            erros.append(f"{rotulo}: falta 'endereco_env'")
        if conta.get("tipo") not in TIPOS_CONTA:
            erros.append(f"{rotulo}: tipo deve ser um de {sorted(TIPOS_CONTA)}")
        if conta.get("tipo") == "imap":
            for campo in ("servidor", "porta", "senha_env"):
                if not conta.get(campo):
                    erros.append(f"{rotulo}: falta '{campo}'")

    filtros = cfg.get("filtros") or {}
    for lista in ("excluir_remetentes", "incluir_sempre", "vip"):
        if not isinstance(filtros.get(lista, []), list):
            erros.append(f"filtros.{lista} deve ser uma lista")

    kanban = cfg.get("kanban") or {}
    for campo in ("dias_para_atraso", "max_itens_por_coluna"):
        valor = kanban.get(campo)
        if not isinstance(valor, int) or valor < 1:
            erros.append(f"kanban.{campo} deve ser um inteiro positivo")

    semanal = cfg.get("resumo_semanal") or {}
    if semanal.get("enabled"):
        if semanal.get("dia") not in DIAS_SEMANA:
            erros.append(f"resumo_semanal.dia deve ser um de {DIAS_SEMANA}")
        if not _HORARIO.match(str(semanal.get("horario", ""))):
            erros.append("resumo_semanal.horario deve estar no formato HH:MM")

    oportunidades = cfg.get("oportunidades") or {}
    if not isinstance(oportunidades.get("fontes", []), list):
        erros.append("oportunidades.fontes deve ser uma lista")
    maximo = oportunidades.get("max_no_relatorio", 5)
    if not isinstance(maximo, int) or maximo < 1:
        erros.append("oportunidades.max_no_relatorio deve ser um inteiro positivo")

    erros += _validar_vagas(cfg.get("vagas"))

    llm = cfg.get("llm") or {}
    provedor, reserva = llm.get("provider"), llm.get("fallback", "none")
    if provedor not in PROVEDORES_LLM:
        erros.append(f"llm.provider deve ser um de {sorted(PROVEDORES_LLM)}")
    if reserva not in FALLBACKS_LLM:
        erros.append(f"llm.fallback deve ser um de {sorted(FALLBACKS_LLM)}")
    if not _HORARIO.match(str(llm.get("horario_analise", ""))):
        erros.append("llm.horario_analise deve estar no formato HH:MM")
    lote = llm.get("lote_emails")
    if not isinstance(lote, int) or lote < 1:
        erros.append("llm.lote_emails deve ser um inteiro positivo")
    if llm.get("rascunhos") not in MODOS_RASCUNHO:
        erros.append(f"llm.rascunhos deve ser um de {sorted(MODOS_RASCUNHO)}")
    if "ollama" in (provedor, reserva):
        ollama = llm.get("ollama") or {}
        for campo in ("url", "model"):
            if not ollama.get(campo):
                erros.append(f"llm.ollama.{campo} não definido")
    if provedor == "claude" and not (llm.get("claude") or {}).get("model"):
        erros.append("llm.claude.model não definido")

    return erros


def _validar_vagas(vagas) -> list[str]:
    """Seção opcional `vagas` (alertas de vagas do LinkedIn)."""
    if vagas is None:
        return []
    if not isinstance(vagas, dict):
        return ["vagas deve ser uma seção (chave: valor)"]
    erros = []
    if not isinstance(vagas.get("enabled", False), bool):
        erros.append("vagas.enabled deve ser true ou false")
    fontes = vagas.get("fontes", [])
    if not isinstance(fontes, list) or not all(isinstance(f, str) and f for f in fontes):
        erros.append("vagas.fontes deve ser uma lista de endereços ou domínios")
    elif vagas.get("enabled") and not fontes:
        erros.append("vagas.fontes vazia com vagas.enabled: true")
    for campo, minimo, maximo in (("max_no_relatorio", 1, None), ("nota_minima", 0, 10),
                                  ("dias_validade", 1, None), ("lote", 1, None)):
        valor = vagas.get(campo)
        if (not isinstance(valor, int) or isinstance(valor, bool) or valor < minimo
                or (maximo is not None and valor > maximo)):
            faixa = f"entre {minimo} e {maximo}" if maximo is not None else f"maior ou igual a {minimo}"
            erros.append(f"vagas.{campo} deve ser um inteiro {faixa}")
    pre = vagas.get("pre_filtro") or {}
    if not isinstance(pre, dict):
        erros.append("vagas.pre_filtro deve ser uma seção (chave: valor)")
    else:
        for lista in ("excluir_titulo", "excluir_empresas", "locais"):
            if not isinstance(pre.get(lista, []), list):
                erros.append(f"vagas.pre_filtro.{lista} deve ser uma lista")
    return erros
