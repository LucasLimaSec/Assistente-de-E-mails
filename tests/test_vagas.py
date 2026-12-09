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


# --- comandos /vagas, /aplicar, /descartar (etapa 9.5) ------------------------------------------

from src import comandos, kanban, resumo  # noqa: E402

CFG_CMD = {**CFG, "vagas": {**CFG["vagas"], "enabled": True, "nota_minima": 5, "dias_validade": 14},
           "geral": {"dias_uteis": ["seg", "ter", "qua", "qui", "sex", "sab"]}, "kanban": {"dias_para_atraso": 3},
           "llm": {"provider": "regras"}}
AGORA = DIA + timedelta(days=1)


@pytest.fixture
def com_vagas(conn):
    """v1 nota 9 (Easy Apply), v2 nota 3, v3 sem nota, v4 filtrada (sênior), v5 antiga (20 dias)."""
    vagas.registrar(conn, [alerta(1, [vaga("10", easy=True), vaga("11", titulo="Dev <Java> & Cia"), vaga("12"),
                                      vaga("13", titulo="Analista Sênior")]),
                           alerta(2, [vaga("14", titulo="Vaga antiga")], quando=DIA - timedelta(days=20))], CFG)
    vagas.gravar_notas(conn, [(1, 9, "ollama"), (2, 3, "ollama"), (5, 8, "ollama")])
    return conn


def test_numeros_de_vaga():
    assert comandos.numeros_vaga(["v31", "V30,v29", "#28"]) == [31, 30, 29, 28]
    with pytest.raises(ValueError):
        comandos.numeros_vaga(["vx"])


def test_vagas_lista_abertas_e_todas(com_vagas):
    texto = comandos.vagas(com_vagas, CFG_CMD, [], AGORA)
    assert "Vagas dos últimos 14 dias</b> (2)" in texto
    linhas = [l for l in texto.splitlines() if l.startswith("v")]
    assert [l.split(" · ")[0] for l in linhas] == ["v1", "v3"]     # nota 9, depois a sem nota
    assert linhas[0].endswith("⚡") and "–/10" in linhas[1]
    assert "+2 com nota baixa ou filtrada(s): /vagas todas" in texto
    assert "/aplicar v1" in texto
    todas = comandos.vagas(com_vagas, CFG_CMD, ["todas"], AGORA)
    assert "(todas) (4)" in todas and "Dev &lt;Java&gt; &amp; Cia" in todas
    assert "<i>(filtrada: título com &#x27;sênior&#x27;)</i>" in todas
    assert "v5 " not in todas                                       # fora dos 14 dias


def test_vagas_desligadas_e_vazias(conn):
    assert "desligadas" in comandos.vagas(conn, {}, [], AGORA)
    assert "desligadas" in comandos.aplicar(conn, {"vagas": {"enabled": False}}, ["v1"], AGORA)
    assert "Nenhuma vaga aberta." in comandos.vagas(conn, CFG_CMD, [], AGORA)


def test_aplicar_cria_tarefa_e_feito_marca_aplicada(com_vagas):
    resposta = comandos.aplicar(com_vagas, CFG_CMD, ["v1"], AGORA)
    assert resposta.startswith("🎯 Criada a tarefa #1: Candidatar-se a Analista de Segurança Jr (Banco X)")
    assert '<a href="https://www.linkedin.com/jobs/view/10/">Abrir a vaga</a>' in resposta
    assert "/feito 1" in resposta
    t = kanban.obter(com_vagas, 1)
    assert (t.tipo, t.origem, t.coluna) == ("realizar", "telegram", "a_fazer")
    v = vagas.obter(com_vagas, 1)
    assert (v.status, v.tarefa_id) == ("interesse", 1)
    # Repetir não cria outra tarefa; a vaga aparece no /vagas apontando para a tarefa.
    assert comandos.aplicar(com_vagas, CFG_CMD, ["1"], AGORA) == "v1 já tem a tarefa #1 no quadro."
    assert "→ tarefa #1" in comandos.vagas(com_vagas, CFG_CMD, [], AGORA)

    resposta = comandos.mover(com_vagas, "feito", ["1"], AGORA)
    assert resposta.splitlines()[-1] == "🎯 v1 marcada como aplicada."
    assert vagas.obter(com_vagas, 1).status == "aplicada"
    assert "v1 " not in comandos.vagas(com_vagas, CFG_CMD, [], AGORA)
    assert comandos.aplicar(com_vagas, CFG_CMD, ["v1"], AGORA) == "v1 já está como aplicada (tarefa #1)."
    # Reabrir a tarefa devolve a vaga para interesse.
    assert "voltou para interesse" in comandos.mover(com_vagas, "afazer", ["1"], AGORA)
    assert vagas.obter(com_vagas, 1).status == "interesse"


def test_aplicar_erros(com_vagas):
    assert comandos.aplicar(com_vagas, CFG_CMD, [], AGORA).startswith("Diga o número")
    assert "não é um número de vaga" in comandos.aplicar(com_vagas, CFG_CMD, ["abc"], AGORA)
    assert comandos.aplicar(com_vagas, CFG_CMD, ["v99"], AGORA) == "❌ v99 não existe."


def test_descartar_varias_e_aplicar_desfaz(com_vagas):
    resposta = comandos.descartar(com_vagas, CFG_CMD, ["v2", "v3", "v99"], AGORA)
    assert resposta.splitlines() == ["🗑️ v2 Dev &lt;Java&gt; &amp; Cia descartada.",
                                     "🗑️ v3 Analista de Segurança Jr descartada.", "❌ v99 não existe."]
    assert comandos.descartar(com_vagas, CFG_CMD, ["v2"], AGORA) == "v2 já estava descartada."
    todas = comandos.vagas(com_vagas, CFG_CMD, ["todas"], AGORA)
    assert "v2 " not in todas and "v3 " not in todas
    # Descartar uma vaga com tarefa aberta avisa que a tarefa fica; /aplicar traz a vaga de volta.
    comandos.aplicar(com_vagas, CFG_CMD, ["v1"], AGORA)
    assert comandos.descartar(com_vagas, CFG_CMD, ["v1"], AGORA).endswith("A tarefa #1 continua no quadro.")
    assert comandos.aplicar(com_vagas, CFG_CMD, ["v1"], AGORA) == "v1 já tem a tarefa #1 no quadro."
    assert vagas.obter(com_vagas, 1).status == "interesse"


def test_vagas_no_resumo_semanal(com_vagas):
    comandos.aplicar(com_vagas, CFG_CMD, ["v1", "v3"], AGORA)
    comandos.mover(com_vagas, "feito", ["1"], AGORA)
    semana = vagas.da_semana(com_vagas, DIA - timedelta(days=4))   # segunda 30/11
    assert (semana.recebidas, semana.interesse, semana.aplicadas) == (4, 1, 1)
    cfg = {**CFG_CMD, "geral": {**CFG_CMD["geral"], "fuso_horario": "America/Sao_Paulo"}}
    texto = resumo.montar(com_vagas, cfg, AGORA)
    assert "🎯 4 vaga(s) recebida(s), 1 com interesse, 1 aplicada(s)." in texto
    assert "🎯" not in resumo.montar(com_vagas, {**cfg, "vagas": {"enabled": False}}, AGORA)
