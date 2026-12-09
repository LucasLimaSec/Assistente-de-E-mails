import copy
from pathlib import Path

import pytest

from src.config import caminho_banco, carregar_config, perfil_vagas, validar_config

RAIZ = Path(__file__).resolve().parent.parent


@pytest.fixture
def cfg():
    return carregar_config(RAIZ / "config.yaml")


def test_config_do_projeto_e_valido(cfg):
    assert validar_config(cfg) == []


def test_banco_relativo_a_pasta_do_config(cfg):
    assert caminho_banco(cfg) == RAIZ / "data" / "assistente.db"


@pytest.mark.parametrize("alterar, trecho_do_erro", [
    (lambda c: c["geral"].update(fuso_horario="Marte/Olympus"), "fuso_horario"),
    (lambda c: c["geral"].update(horario_relatorio="7h"), "horario_relatorio"),
    (lambda c: c["geral"].update(dias_uteis=["segunda"]), "dias_uteis"),
    (lambda c: c.update(contas=[]), "nenhuma conta"),
    (lambda c: c["contas"].append(copy.deepcopy(c["contas"][0])), "nomes repetidos"),
    (lambda c: c["contas"][0].update(tipo="pop3"), "tipo"),
    (lambda c: c["contas"][0].pop("senha_env"), "senha_env"),
    (lambda c: c["contas"][0].pop("endereco_env"), "endereco_env"),
    (lambda c: c["kanban"].update(dias_para_atraso=0), "dias_para_atraso"),
    (lambda c: c["resumo_semanal"].update(dia="sabado"), "resumo_semanal.dia"),
    (lambda c: c["llm"].update(provider="gemini"), "llm.provider"),
    (lambda c: c["llm"].update(lote_emails=0), "llm.lote_emails"),
    (lambda c: c["llm"].update(rascunhos="sempre"), "llm.rascunhos"),
    (lambda c: c["llm"].update(horario_analise="5h30"), "llm.horario_analise"),
    (lambda c: c["llm"]["ollama"].pop("model"), "llm.ollama.model"),
    (lambda c: c["llm"].update(provider="claude", claude={}), "llm.claude.model"),
    (lambda c: c["oportunidades"].update(fontes="@99freelas.com.br"), "oportunidades.fontes"),
    (lambda c: c["vagas"].update(fontes="jobalerts-noreply@linkedin.com"), "vagas.fontes"),
    (lambda c: c["vagas"].update(fontes=[]), "vagas.fontes"),
    (lambda c: c["vagas"].update(enabled="sim"), "vagas.enabled"),
    (lambda c: c["vagas"].update(nota_minima=11), "vagas.nota_minima"),
    (lambda c: c["vagas"].update(nota_minima=-1), "vagas.nota_minima"),
    (lambda c: c["vagas"].update(max_no_relatorio=0), "vagas.max_no_relatorio"),
    (lambda c: c["vagas"].update(dias_validade="14"), "vagas.dias_validade"),
    (lambda c: c["vagas"].update(lote=0), "vagas.lote"),
    (lambda c: c["vagas"]["pre_filtro"].update(locais="Remoto"), "vagas.pre_filtro.locais"),
    (lambda c: c.update(vagas=["linkedin"]), "vagas deve ser uma seção"),
])
def test_detecta_erros(cfg, alterar, trecho_do_erro):
    alterar(cfg)
    erros = validar_config(cfg)
    assert any(trecho_do_erro in e for e in erros), erros


def test_vagas_e_opcional(cfg):
    del cfg["vagas"]
    assert validar_config(cfg) == []


def test_vagas_desligada_aceita_fontes_vazias(cfg):
    cfg["vagas"].update(enabled=False, fontes=[])
    assert validar_config(cfg) == []


def test_perfil_vagas_usa_o_proprio_ou_o_de_oportunidades(cfg, monkeypatch):
    monkeypatch.setenv("PERFIL_OPORTUNIDADES", "Python, automação")
    monkeypatch.delenv("PERFIL_VAGAS", raising=False)
    assert perfil_vagas(cfg) == "Python, automação"
    monkeypatch.setenv("PERFIL_VAGAS", "  Analista de segurança júnior  ")
    assert perfil_vagas(cfg) == "Analista de segurança júnior"
