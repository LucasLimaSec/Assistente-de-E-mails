"""Vagas de emprego tiradas dos alertas: gravar sem repetir, pré-filtro por regras e consultas.

Cada vaga tem um número fixo (o "v31" dos comandos). A mesma vaga em alertas diferentes é uma
linha só, pelo id do LinkedIn. O alerta fica em `emails` com categoria 'vagas', para não ser lido
de novo; por isso rodar --atualizar-quadro várias vezes não duplica nada.

Status: nova (aguarda nota ou decisão) | filtrada (barrada pelo pré-filtro, com o motivo) |
interesse (/aplicar) | aplicada (/feito na tarefa) | descartada (/descartar).
"""

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from src.email_reader import AlertaVagas
from src.linkedin import Vaga
from src.llm.base import sem_acento


@dataclass
class ResultadoVagas:
    alertas: int = 0        # alertas novos gravados
    novas: int = 0          # vagas inéditas que passaram pelo pré-filtro
    filtradas: int = 0      # vagas inéditas barradas pelo pré-filtro
    repetidas: int = 0      # vagas que já tinham vindo em outro alerta


@dataclass
class VagaSalva:
    numero: int
    linkedin_id: str
    titulo: str
    empresa: str
    local: str
    easy_apply: bool
    link: str
    conta: str
    recebida_em: datetime
    nota: int | None
    provedor: str | None
    status: str
    motivo: str | None
    tarefa_id: int | None


def _normal(texto: str) -> str:
    return " ".join(sem_acento(texto or "").lower().split())


def _tem_termo(texto: str, termo: str) -> bool:
    """Termo inteiro no texto, sem diferença de acento ou maiúscula ("sr" casa "Sr." e não "Srta")."""
    termo = _normal(termo)
    return bool(termo) and re.search(rf"(?<!\w){re.escape(termo)}(?!\w)", _normal(texto)) is not None


def motivo_filtro(vaga: Vaga, cfg: dict) -> str | None:
    """Por que a vaga não vai para a IA nem para o relatório, ou None se ela passa."""
    pre = (cfg.get("vagas") or {}).get("pre_filtro") or {}
    for termo in pre.get("excluir_titulo") or []:
        if _tem_termo(vaga.titulo, termo):
            return f"título com {termo!r}"
    for empresa in pre.get("excluir_empresas") or []:
        if _tem_termo(vaga.empresa, empresa):
            return f"empresa {empresa!r}"
    locais = pre.get("locais") or []
    if locais and not any(_tem_termo(vaga.local, local) for local in locais):
        return f"local fora da lista ({vaga.local or 'sem local'})"
    return None


def registrar(conn: sqlite3.Connection, alertas: list[AlertaVagas], cfg: dict,
              resultado: ResultadoVagas | None = None) -> ResultadoVagas:
    """Grava as vagas dos alertas ainda não processados. Rodar de novo não duplica nada."""
    resultado = resultado or ResultadoVagas()
    for alerta in alertas:
        if conn.execute("SELECT 1 FROM emails WHERE conta = ? AND message_id = ?",
                        (alerta.conta, alerta.message_id)).fetchone():
            continue
        with conn:
            for vaga in alerta.vagas:
                motivo = motivo_filtro(vaga, cfg)
                cur = conn.execute(
                    "INSERT OR IGNORE INTO vagas (linkedin_id, titulo, empresa, local, easy_apply, link, conta, "
                    "message_id, recebida_em, status, motivo) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (vaga.linkedin_id, vaga.titulo, vaga.empresa or None, vaga.local or None, int(vaga.easy_apply),
                     vaga.link, alerta.conta, alerta.message_id, alerta.data.isoformat(),
                     "filtrada" if motivo else "nova", motivo),
                )
                if cur.rowcount == 0:
                    resultado.repetidas += 1
                elif motivo:
                    resultado.filtradas += 1
                else:
                    resultado.novas += 1
            conn.execute(
                "INSERT INTO emails (conta, message_id, conversa, remetente, assunto, data, enviado, categoria, "
                "titulo, aderencia) VALUES (?, ?, ?, ?, ?, ?, 0, 'vagas', ?, 0)",
                (alerta.conta, alerta.message_id, alerta.message_id, alerta.remetente, alerta.assunto,
                 alerta.data.isoformat(), f"{len(alerta.vagas)} vaga(s)"),
            )
        resultado.alertas += 1
    return resultado


def _vaga(linha: sqlite3.Row) -> VagaSalva:
    return VagaSalva(
        numero=linha["numero"], linkedin_id=linha["linkedin_id"], titulo=linha["titulo"],
        empresa=linha["empresa"] or "", local=linha["local"] or "", easy_apply=bool(linha["easy_apply"]),
        link=linha["link"], conta=linha["conta"], recebida_em=datetime.fromisoformat(linha["recebida_em"]),
        nota=linha["nota"], provedor=linha["provedor"], status=linha["status"], motivo=linha["motivo"],
        tarefa_id=linha["tarefa_id"],
    )


def obter(conn: sqlite3.Connection, numero: int) -> VagaSalva | None:
    linha = conn.execute("SELECT * FROM vagas WHERE numero = ?", (numero,)).fetchone()
    return _vaga(linha) if linha else None


def listar(conn: sqlite3.Connection, desde: datetime | None = None,
           status: tuple[str, ...] = ("nova", "interesse")) -> list[VagaSalva]:
    """Vagas recebidas desde a data, das melhores notas para as piores (sem nota por último)."""
    marcadores = ", ".join("?" * len(status))
    sql = (f"SELECT * FROM vagas WHERE status IN ({marcadores}) "
           "ORDER BY nota IS NULL, nota DESC, recebida_em DESC, numero DESC")
    vagas = [_vaga(l) for l in conn.execute(sql, list(status))]
    # Datas podem ter fusos diferentes (INTERNALDATE de cada conta): a comparação é feita em Python.
    return [v for v in vagas if desde is None or v.recebida_em >= desde]


def do_relatorio(conn: sqlite3.Connection, desde: datetime, nota_minima: int) -> tuple[list[VagaSalva], int]:
    """(vagas novas da janela com nota >= nota_minima, total de vagas novas da janela)."""
    novas = listar(conn, desde, status=("nova",))
    return [v for v in novas if v.nota is not None and v.nota >= nota_minima], len(novas)


def sem_nota(conn: sqlite3.Connection) -> list[VagaSalva]:
    """Vagas novas que ainda não passaram pela IA (etapa 9.3)."""
    return [_vaga(l) for l in conn.execute("SELECT * FROM vagas WHERE status = 'nova' AND nota IS NULL "
                                           "ORDER BY numero")]


def gravar_notas(conn: sqlite3.Connection, notas: list[tuple[int, int, str]]) -> None:
    """Grava (número da vaga, nota, provedor)."""
    with conn:
        conn.executemany("UPDATE vagas SET nota = ?, provedor = ? WHERE numero = ?",
                         [(nota, provedor, numero) for numero, nota, provedor in notas])


# --- comandos (/vagas, /aplicar, /descartar) e resumo semanal -----------------------------------

def para_comando(conn: sqlite3.Connection, desde: datetime, nota_minima: int,
                 todas: bool = False) -> tuple[list[VagaSalva], int]:
    """Vagas do /vagas recebidas desde a data e quantas ficaram de fora (só aparecem no /vagas todas).

    /vagas: as de interesse e as novas com nota >= nota_minima ou ainda sem nota.
    /vagas todas: inclui as novas de nota baixa e as barradas pelo pré-filtro.
    """
    candidatas = listar(conn, desde, status=("nova", "interesse", "filtrada"))

    def visivel(v: VagaSalva) -> bool:
        return v.status == "interesse" or (v.status == "nova" and (v.nota is None or v.nota >= nota_minima))

    mostradas = [v for v in candidatas if todas or visivel(v)]
    return mostradas, len(candidatas) - len(mostradas)


def titulo_tarefa(vaga: VagaSalva) -> str:
    return f"Candidatar-se a {vaga.titulo}" + (f" ({vaga.empresa})" if vaga.empresa else "")


def marcar_interesse(conn: sqlite3.Connection, numero: int, tarefa_id: int) -> None:
    with conn:
        conn.execute("UPDATE vagas SET status = 'interesse', tarefa_id = ? WHERE numero = ?", (tarefa_id, numero))


def descartar(conn: sqlite3.Connection, numero: int) -> None:
    with conn:
        conn.execute("UPDATE vagas SET status = 'descartada' WHERE numero = ?", (numero,))


def sincronizar_tarefa(conn: sqlite3.Connection, tarefa_id: int, coluna: str) -> list[int]:
    """Tarefa de vaga em Feito marca a vaga como aplicada; reaberta, a vaga volta a 'interesse'.

    Devolve os números das vagas que mudaram.
    """
    de, para = ("interesse", "aplicada") if coluna == "feito" else ("aplicada", "interesse")
    numeros = [l["numero"] for l in conn.execute("SELECT numero FROM vagas WHERE tarefa_id = ? AND status = ?",
                                                 (tarefa_id, de))]
    if numeros:
        with conn:
            conn.execute("UPDATE vagas SET status = ? WHERE tarefa_id = ? AND status = ?", (para, tarefa_id, de))
    return numeros


@dataclass
class Semana:
    recebidas: int = 0       # vagas que chegaram na semana (inclusive as filtradas)
    interesse: int = 0       # com /aplicar e tarefa ainda aberta
    aplicadas: int = 0       # tarefa da vaga concluída na semana


def da_semana(conn: sqlite3.Connection, desde: datetime) -> Semana:
    semana = Semana()
    for linha in conn.execute("SELECT v.recebida_em, v.status, t.concluida_em FROM vagas v "
                              "LEFT JOIN tarefas t ON t.id = v.tarefa_id"):
        # Datas comparadas em Python: podem vir com fusos diferentes.
        if datetime.fromisoformat(linha["recebida_em"]) >= desde:
            semana.recebidas += 1
        if linha["status"] == "interesse":
            semana.interesse += 1
        elif (linha["status"] == "aplicada" and linha["concluida_em"]
              and datetime.fromisoformat(linha["concluida_em"]) >= desde):
            semana.aplicadas += 1
    return semana
