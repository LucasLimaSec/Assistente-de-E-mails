"""Atualização diária do quadro: coleta, análise e gravação no banco (o envio ao Telegram vem na Fase 5)."""

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from src import kanban
from src import vagas as vagas_db
from src.ai_analyzer import ResultadoAnalise, ResultadoNotas, analisar, montar_contexto, pontuar_vagas
from src.email_reader import Coleta, coletar


@dataclass
class ResultadoFluxo:
    coleta: Coleta
    analise: ResultadoAnalise | None
    resumo: kanban.Resumo
    ja_vistos: int = 0
    anexados: int = 0
    para_ia: int = 0
    vagas: vagas_db.ResultadoVagas = field(default_factory=vagas_db.ResultadoVagas)
    notas_vagas: ResultadoNotas | None = None      # vagas que receberam nota nesta rodada
    erros: list[str] = field(default_factory=list)


def atualizar_quadro(cfg: dict, conn: sqlite3.Connection, inicio: datetime, agora: datetime,
                     prazo_limite: datetime | None = None, coletar_fn=coletar, analisar_fn=analisar,
                     pontuar_fn=pontuar_vagas) -> ResultadoFluxo:
    """Lê os e-mails da janela e aplica ao quadro. Rodar de novo não duplica nada nem reanalisa."""
    execucao = _iniciar_execucao(conn, agora)
    try:
        coleta = coletar_fn(cfg, inicio, agora)
        resumo = kanban.Resumo.vazio()
        # Alertas de vagas não passam pela análise de e-mails: cada vaga vira uma linha em `vagas`.
        resultado_vagas = vagas_db.registrar(conn, coleta.alertas_vagas, cfg)

        novos, conhecidos, vistos = kanban.separar(conn, coleta.emails)
        for e, tarefa_id in conhecidos:
            kanban.anexar(conn, e, tarefa_id, agora, resumo)

        analise = None
        if novos:
            contexto = montar_contexto(cfg, agora.date(), kanban.para_ia(conn))
            analise = analisar_fn(novos, cfg, contexto, prazo_limite=prazo_limite)
            kanban.aplicar(conn, novos, analise.analises, agora, resumo)

        # Depois das tarefas novas: uma resposta já enviada hoje fecha a tarefa criada agora.
        kanban.registrar_enviados(conn, coleta.enviados, agora, resumo)

        # Vagas depois dos e-mails, no mesmo prazo; inclui as que ficaram sem nota em rodadas anteriores.
        notas = None
        sem_nota = vagas_db.sem_nota(conn)
        if sem_nota:
            notas = pontuar_fn(sem_nota, cfg, prazo_limite=prazo_limite)
            vagas_db.gravar_notas(conn, [(v.numero, *n) for v, n in zip(sem_nota, notas.notas) if n])

        resultado = ResultadoFluxo(coleta, analise, resumo, ja_vistos=vistos, anexados=len(conhecidos),
                                   para_ia=len(novos), vagas=resultado_vagas, notas_vagas=notas,
                                   erros=list(coleta.erros) + (analise.erros if analise else [])
                                   + (notas.erros if notas else []))
        _terminar_execucao(conn, execucao, datetime.now(agora.tzinfo), "ok", [analise, notas],
                           "; ".join(resultado.erros) or None)
        return resultado
    except Exception as e:
        _terminar_execucao(conn, execucao, datetime.now(agora.tzinfo), "falha", [], f"{type(e).__name__}: {e}")
        raise


def _iniciar_execucao(conn: sqlite3.Connection, agora: datetime) -> int:
    with conn:
        cur = conn.execute("INSERT INTO execucoes (tipo, iniciada_em) VALUES ('diario', ?)", (agora.isoformat(),))
    return cur.lastrowid


def _terminar_execucao(conn: sqlite3.Connection, execucao: int, fim: datetime, status: str,
                       analises: list[ResultadoAnalise | ResultadoNotas | None], erro: str | None) -> None:
    entrada = sum(a.tokens_entrada for a in analises if a)
    saida = sum(a.tokens_saida for a in analises if a)
    with conn:
        conn.execute(
            "UPDATE execucoes SET terminada_em = ?, status = ?, tokens_entrada = ?, tokens_saida = ?, erro = ? "
            "WHERE id = ?",
            (fim.isoformat(), status, entrada, saida, erro, execucao))
