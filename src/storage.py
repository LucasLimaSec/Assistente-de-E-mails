"""SQLite: tarefas, e-mails vistos, vagas, histórico de movimentos, notas, snapshots e execuções.

Datas são gravadas como texto ISO 8601 com fuso (ex.: 2026-10-29T07:00:00-03:00).
"""

import sqlite3
from pathlib import Path

VERSAO_SCHEMA = 3

SCHEMA_VAGAS = """-- Vagas de emprego tiradas dos alertas (LinkedIn); uma linha por vaga, sem repetir.
CREATE TABLE vagas (
    numero       INTEGER PRIMARY KEY AUTOINCREMENT,  -- o "v31" dos comandos
    linkedin_id  TEXT NOT NULL UNIQUE,               -- id em /jobs/view/<id>; base da deduplicação
    titulo       TEXT NOT NULL,
    empresa      TEXT,
    local        TEXT,                                -- como veio no alerta (cidade, remoto, híbrido)
    easy_apply   INTEGER NOT NULL DEFAULT 0,
    link         TEXT NOT NULL,
    conta        TEXT NOT NULL,
    message_id   TEXT NOT NULL,                       -- primeiro alerta que trouxe a vaga
    recebida_em  TEXT NOT NULL,
    nota         INTEGER CHECK (nota BETWEEN 0 AND 10),  -- NULL = ainda sem análise
    provedor     TEXT,                                -- ollama | claude | regras
    status       TEXT NOT NULL DEFAULT 'nova'
                 CHECK (status IN ('nova', 'filtrada', 'interesse', 'aplicada', 'descartada')),
    motivo       TEXT,                                -- por que foi filtrada (pré-filtro)
    tarefa_id    INTEGER REFERENCES tarefas (id)      -- criada pelo /aplicar
);
CREATE INDEX idx_vagas_status ON vagas (status, recebida_em);
"""

SCHEMA = """
CREATE TABLE tarefas (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,  -- número fixo usado nos comandos (/feito 12)
    tipo          TEXT NOT NULL CHECK (tipo IN ('responder', 'realizar')),
    titulo        TEXT NOT NULL,
    coluna        TEXT NOT NULL DEFAULT 'a_fazer'
                  CHECK (coluna IN ('a_fazer', 'em_andamento', 'aguardando', 'feito')),
    prioridade    TEXT NOT NULL DEFAULT 'media' CHECK (prioridade IN ('alta', 'media', 'baixa')),
    origem        TEXT NOT NULL CHECK (origem IN ('email', 'telegram', 'agenda')),
    conta         TEXT,             -- nome da conta no config.yaml
    remetente     TEXT,
    assunto_chave TEXT,             -- assunto normalizado, para não duplicar tarefas
    rascunho      TEXT,             -- rascunho de resposta sugerido pela IA (/rascunho N)
    prazo         TEXT,
    criada_em     TEXT NOT NULL,
    coluna_desde  TEXT NOT NULL,    -- entrada na coluna atual; base do cálculo de atraso
    concluida_em  TEXT
);
CREATE INDEX idx_tarefas_coluna ON tarefas (coluna);
CREATE INDEX idx_tarefas_assunto ON tarefas (assunto_chave);

-- E-mails já processados, recebidos ou enviados por você.
CREATE TABLE emails (
    conta       TEXT NOT NULL,
    message_id  TEXT NOT NULL,
    conversa    TEXT,               -- Message-ID raiz da conversa (References/In-Reply-To)
    remetente   TEXT,
    assunto     TEXT,
    data        TEXT NOT NULL,
    enviado     INTEGER NOT NULL DEFAULT 0,   -- 1 = veio da pasta de enviados
    tarefa_id   INTEGER REFERENCES tarefas (id),
    categoria   TEXT,               -- tarefa | oportunidade | informativo (resultado da análise)
    titulo      TEXT,               -- título dado pela análise (oportunidades e informativos)
    aderencia   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (conta, message_id)
);
CREATE INDEX idx_emails_conversa ON emails (conversa);

""" + SCHEMA_VAGAS + """
CREATE TABLE movimentos (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tarefa_id   INTEGER NOT NULL REFERENCES tarefas (id),
    de_coluna   TEXT,               -- NULL na criação
    para_coluna TEXT NOT NULL,
    motivo      TEXT NOT NULL,      -- ia | comando | email_enviado | resposta_recebida
    em          TEXT NOT NULL
);
CREATE INDEX idx_movimentos_em ON movimentos (em);

-- Notas livres mandadas ao bot ("Fechei o orçamento com o cliente X").
CREATE TABLE notas (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    texto     TEXT NOT NULL,
    criada_em TEXT NOT NULL
);

-- Retrato do quadro (JSON) após cada relatório.
CREATE TABLE snapshots (
    data   TEXT PRIMARY KEY,        -- AAAA-MM-DD
    quadro TEXT NOT NULL
);

-- Cada execução do relatório; a última com status 'ok' define a janela de leitura da próxima.
CREATE TABLE execucoes (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo           TEXT NOT NULL CHECK (tipo IN ('diario', 'semanal')),
    iniciada_em    TEXT NOT NULL,
    terminada_em   TEXT,
    status         TEXT NOT NULL DEFAULT 'em_andamento'
                   CHECK (status IN ('em_andamento', 'ok', 'falha')),
    tokens_entrada INTEGER NOT NULL DEFAULT 0,
    tokens_saida   INTEGER NOT NULL DEFAULT 0,
    erro           TEXT
);
"""


def conectar(caminho: str | Path) -> sqlite3.Connection:
    """Abre o banco (criando a pasta se preciso) e garante o schema."""
    caminho = Path(caminho)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(caminho)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL permite o bot e o relatório usarem o banco ao mesmo tempo.
    conn.execute("PRAGMA journal_mode = WAL")
    inicializar(conn)
    return conn


# Mudanças aplicadas em bancos já existentes: versão -> comandos para chegar nela.
MIGRACOES = {
    2: """
ALTER TABLE emails ADD COLUMN categoria TEXT;
ALTER TABLE emails ADD COLUMN titulo TEXT;
ALTER TABLE emails ADD COLUMN aderencia INTEGER NOT NULL DEFAULT 0;
""",
    3: SCHEMA_VAGAS,
}


def inicializar(conn: sqlite3.Connection) -> None:
    versao = conn.execute("PRAGMA user_version").fetchone()[0]
    if versao >= VERSAO_SCHEMA:
        return
    if versao == 0:
        conn.executescript("BEGIN;" + SCHEMA + f"PRAGMA user_version = {VERSAO_SCHEMA}; COMMIT;")
        return
    for alvo in range(versao + 1, VERSAO_SCHEMA + 1):
        conn.executescript("BEGIN;" + MIGRACOES[alvo] + f"PRAGMA user_version = {alvo}; COMMIT;")


def tabelas(conn: sqlite3.Connection) -> list[str]:
    linhas = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    return [linha[0] for linha in linhas]
