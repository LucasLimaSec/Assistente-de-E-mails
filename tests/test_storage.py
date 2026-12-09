import sqlite3

import pytest

from src import storage

TABELAS = ["emails", "execucoes", "movimentos", "notas", "snapshots", "tarefas", "vagas"]
AGORA = "2026-10-29T07:00:00-03:00"


@pytest.fixture
def conn(tmp_path):
    conn = storage.conectar(tmp_path / "sub" / "teste.db")
    yield conn
    conn.close()


def nova_tarefa(conn, **campos):
    dados = {"tipo": "responder", "titulo": "Maria - aprovar orçamento", "origem": "email",
             "criada_em": AGORA, "coluna_desde": AGORA, **campos}
    colunas = ", ".join(dados)
    marcadores = ", ".join("?" * len(dados))
    with conn:
        cur = conn.execute(f"INSERT INTO tarefas ({colunas}) VALUES ({marcadores})", list(dados.values()))
    return cur.lastrowid


def test_cria_pasta_e_tabelas(conn):
    assert storage.tabelas(conn) == TABELAS
    assert conn.execute("PRAGMA user_version").fetchone()[0] == storage.VERSAO_SCHEMA


def test_reabrir_nao_recria_nem_apaga(tmp_path):
    caminho = tmp_path / "teste.db"
    conn = storage.conectar(caminho)
    nova_tarefa(conn)
    conn.close()

    conn = storage.conectar(caminho)
    assert conn.execute("SELECT COUNT(*) FROM tarefas").fetchone()[0] == 1
    conn.close()


def test_tarefa_nova_usa_padroes(conn):
    tarefa_id = nova_tarefa(conn)
    tarefa = conn.execute("SELECT * FROM tarefas WHERE id = ?", (tarefa_id,)).fetchone()
    assert tarefa["coluna"] == "a_fazer"
    assert tarefa["prioridade"] == "media"


def test_numeros_de_tarefa_nao_sao_reaproveitados(conn):
    primeira = nova_tarefa(conn)
    with conn:
        conn.execute("DELETE FROM tarefas WHERE id = ?", (primeira,))
    assert nova_tarefa(conn) == primeira + 1


@pytest.mark.parametrize("campo, valor", [
    ("coluna", "lixo"),
    ("prioridade", "urgente"),
    ("tipo", "ligar"),
    ("origem", "whatsapp"),
])
def test_rejeita_valores_fora_das_regras(conn, campo, valor):
    with pytest.raises(sqlite3.IntegrityError):
        nova_tarefa(conn, **{campo: valor})


def test_movimento_exige_tarefa_existente(conn):
    with pytest.raises(sqlite3.IntegrityError), conn:
        conn.execute(
            "INSERT INTO movimentos (tarefa_id, para_coluna, motivo, em) VALUES (999, 'feito', 'comando', ?)",
            (AGORA,),
        )


def nova_vaga(conn, **campos):
    dados = {"linkedin_id": "4012345678", "titulo": "Analista de Segurança Jr", "empresa": "Banco X",
             "local": "Remoto", "link": "https://www.linkedin.com/jobs/view/4012345678/",
             "conta": "pessoal", "message_id": "<alerta1@linkedin.com>", "recebida_em": AGORA, **campos}
    colunas = ", ".join(dados)
    marcadores = ", ".join("?" * len(dados))
    with conn:
        cur = conn.execute(f"INSERT INTO vagas ({colunas}) VALUES ({marcadores})", list(dados.values()))
    return cur.lastrowid


def test_vaga_nova_usa_padroes(conn):
    numero = nova_vaga(conn)
    vaga = conn.execute("SELECT * FROM vagas WHERE numero = ?", (numero,)).fetchone()
    assert vaga["status"] == "nova"
    assert vaga["nota"] is None
    assert vaga["easy_apply"] == 0


def test_mesma_vaga_do_linkedin_nao_duplica(conn):
    nova_vaga(conn)
    with pytest.raises(sqlite3.IntegrityError):
        nova_vaga(conn, message_id="<alerta2@linkedin.com>")


@pytest.mark.parametrize("campo, valor", [("status", "aberta"), ("nota", 11), ("nota", -1)])
def test_vaga_rejeita_valores_fora_das_regras(conn, campo, valor):
    with pytest.raises(sqlite3.IntegrityError):
        nova_vaga(conn, **{campo: valor})


def test_vaga_exige_tarefa_existente(conn):
    with pytest.raises(sqlite3.IntegrityError):
        nova_vaga(conn, tarefa_id=999)


SCHEMA_V2 = storage.SCHEMA.replace(storage.SCHEMA_VAGAS, "")


def test_migra_banco_v2_sem_perder_dados(tmp_path):
    caminho = tmp_path / "v2.db"
    antigo = sqlite3.connect(caminho)
    antigo.executescript(SCHEMA_V2 + "PRAGMA user_version = 2;")
    antigo.execute(
        "INSERT INTO tarefas (tipo, titulo, origem, criada_em, coluna_desde) VALUES ('responder', 'x', 'email', ?, ?)",
        (AGORA, AGORA))
    antigo.execute("INSERT INTO emails (conta, message_id, data, categoria, aderencia) "
                   "VALUES ('pessoal', '<a@b>', ?, 'oportunidade', 7)", (AGORA,))
    antigo.commit()
    antigo.close()

    conn = storage.conectar(caminho)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    assert storage.tabelas(conn) == TABELAS
    assert conn.execute("SELECT COUNT(*) FROM tarefas").fetchone()[0] == 1
    assert conn.execute("SELECT aderencia FROM emails").fetchone()[0] == 7
    nova_vaga(conn, tarefa_id=1)
    conn.close()

