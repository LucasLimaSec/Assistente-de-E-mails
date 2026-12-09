from datetime import datetime, timedelta, timezone

import pytest

from src import storage, vagas
from src.email_reader import AlertaVagas
from src.linkedin import Vaga

BRT = timezone(timedelta(hours=-3))
DIA = datetime(2026, 12, 4, 10, 0, tzinfo=BRT)
CFG = {"vagas": {"pre_filtro": {"excluir_titulo": ["sênior", "sr", "especialista"],
                                "excluir_empresas": ["Empresa Atual"], "locais": []}}}


@pytest.fixture
def conn(tmp_path):
    conn = storage.conectar(tmp_path / "teste.db")
    yield conn
    conn.close()


def vaga(id_, titulo="Analista de Segurança Jr", empresa="Banco X", local="Brasil (Remoto)", easy=False):
    return Vaga(id_, titulo, empresa, local, easy)


def alerta(n, lista, quando=DIA):
    return AlertaVagas("pessoal", f"<alerta-{n}@linkedin.example>", "jobalerts-noreply@linkedin.com",
                       f"Alerta {n}", quando, lista)


@pytest.mark.parametrize("titulo, esperado", [
    ("Analista de Segurança Sênior", "título com 'sênior'"),
    ("Senior Security Analyst", "título com 'sênior'"),
    ("Analista Segurança da Informação Sr.", "título com 'sr'"),
    ("ESPECIALISTA EM PENTEST", "título com 'especialista'"),
    ("Analista de Segurança Jr", None),
    ("Srta. Analista", None),             # palavra inteira: "sr" não casa "Srta"
    ("Seniority Program", None),
])
def test_pre_filtro_por_titulo(titulo, esperado):
    assert vagas.motivo_filtro(vaga("1", titulo=titulo), CFG) == esperado


def test_pre_filtro_por_empresa_e_local():
    assert vagas.motivo_filtro(vaga("1", empresa="Empresa Atual S.A."), CFG) == "empresa 'Empresa Atual'"
    cfg = {"vagas": {"pre_filtro": {"locais": ["Remoto", "São Paulo"]}}}
    assert vagas.motivo_filtro(vaga("1", local="Sao Paulo, SP (Presencial)"), cfg) is None
    assert vagas.motivo_filtro(vaga("1", local="Brasil (Remoto)"), cfg) is None
    assert vagas.motivo_filtro(vaga("1", local="Curitiba, PR (Híbrido)"), cfg).startswith("local fora")


def test_sem_pre_filtro_tudo_passa():
    assert vagas.motivo_filtro(vaga("1", titulo="Analista Sênior"), {}) is None


def test_registra_sem_repetir_entre_alertas(conn):
    r = vagas.registrar(conn, [alerta(1, [vaga("10"), vaga("11", titulo="Analista Sênior")]),
                               alerta(2, [vaga("10"), vaga("12", easy=True)])], CFG)
    assert (r.alertas, r.novas, r.filtradas, r.repetidas) == (2, 2, 1, 1)

    linhas = {l["linkedin_id"]: l for l in conn.execute("SELECT * FROM vagas")}
    assert set(linhas) == {"10", "11", "12"}
    assert linhas["10"]["message_id"] == "<alerta-1@linkedin.example>"    # primeiro alerta que trouxe
    assert linhas["11"]["status"] == "filtrada" and linhas["11"]["motivo"] == "título com 'sênior'"
    assert linhas["12"]["easy_apply"] == 1 and linhas["12"]["link"] == "https://www.linkedin.com/jobs/view/12/"
    assert linhas["10"]["nota"] is None and linhas["10"]["status"] == "nova"

    emails = conn.execute("SELECT categoria, titulo FROM emails ORDER BY message_id").fetchall()
    assert [tuple(e) for e in emails] == [("vagas", "2 vaga(s)"), ("vagas", "2 vaga(s)")]


def test_registrar_de_novo_nao_duplica(conn):
    lote = [alerta(1, [vaga("10"), vaga("11")])]
    vagas.registrar(conn, lote, CFG)
    r = vagas.registrar(conn, lote, CFG)
    assert (r.alertas, r.novas, r.repetidas) == (0, 0, 0)
    assert conn.execute("SELECT COUNT(*) FROM vagas").fetchone()[0] == 2


def test_numeros_fixos_e_listagem(conn):
    vagas.registrar(conn, [alerta(1, [vaga("10"), vaga("11", titulo="Analista Sênior")]),
                           alerta(2, [vaga("12")], DIA + timedelta(days=1))], CFG)
    with conn:
        conn.execute("UPDATE vagas SET nota = 8 WHERE linkedin_id = '10'")
    abertas = vagas.listar(conn)
    assert [v.linkedin_id for v in abertas] == ["10", "12"]       # nota primeiro, sem nota depois
    assert abertas[0].numero == 1 and abertas[0].nota == 8
    assert [v.linkedin_id for v in vagas.listar(conn, desde=DIA + timedelta(hours=12))] == ["12"]
    todas = vagas.listar(conn, status=("nova", "filtrada"))
    assert {v.linkedin_id for v in todas} == {"10", "11", "12"}
    assert [v.linkedin_id for v in vagas.sem_nota(conn)] == ["12"]
    assert vagas.obter(conn, 2).titulo == "Analista Sênior"
    assert vagas.obter(conn, 99) is None
