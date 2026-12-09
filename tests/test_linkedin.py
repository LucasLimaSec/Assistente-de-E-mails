from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest
import yaml

from src.email_reader import LIMITE_BYTES
from src.linkedin import extrair_vagas, extrair_vagas_html

FIXTURES = Path(__file__).parent / "fixtures"
ESPERADO = yaml.safe_load((FIXTURES / "esperado_vagas.yaml").read_text(encoding="utf-8"))


def ler(nome):
    return BytesParser(policy=policy.default).parsebytes((FIXTURES / nome).read_bytes())


@pytest.mark.parametrize("arquivo", sorted(ESPERADO))
def test_extrai_todas_as_vagas_do_gabarito(arquivo):
    vagas = extrair_vagas(ler(arquivo))
    obtido = [{"id": v.linkedin_id, "titulo": v.titulo, "empresa": v.empresa, "local": v.local,
               "easy_apply": v.easy_apply} for v in vagas]
    assert obtido == ESPERADO[arquivo]


def test_gabarito_cobre_as_variacoes():
    vagas = [v for lista in ESPERADO.values() for v in lista]
    assert any(len(lista) == 1 for lista in ESPERADO.values())
    assert any(len(lista) >= 10 for lista in ESPERADO.values())
    assert any(v["easy_apply"] for v in vagas) and not all(v["easy_apply"] for v in vagas)
    assert any("Remoto" in v["local"] for v in vagas) and any("Presencial" in v["local"] for v in vagas)


@pytest.mark.parametrize("arquivo", sorted(ESPERADO))
def test_fixture_cabe_no_limite_de_leitura(arquivo):
    assert (FIXTURES / arquivo).stat().st_size < LIMITE_BYTES


def test_link_limpo_sem_rastreio():
    vaga = extrair_vagas(ler("linkedin_05.eml"))[0]
    assert vaga.link == "https://www.linkedin.com/jobs/view/4498285224/"


def test_sem_repetir_vaga_dentro_do_alerta():
    ids = [v.linkedin_id for v in extrair_vagas(ler("linkedin_10.eml"))]
    assert len(ids) == len(set(ids)) == 5


def test_html_sem_vagas_devolve_lista_vazia():
    assert extrair_vagas_html("<html><body><p>Novidades do LinkedIn</p>"
                              "<a href='https://www.linkedin.com/feed/'>Feed</a></body></html>") == []


def test_ignora_link_de_vaga_sem_titulo_e_estilo():
    html = """
    <style>.x { color: red }</style>
    <a href="https://www.linkedin.com/comm/jobs/view/111/?trk=a"><img alt="Logo"></a>
    <a href="https://www.linkedin.com/comm/jobs/view/111/?trk=b">
      <a href="https://www.linkedin.com/comm/jobs/view/111/?trk=c">Analista &amp; Pentester</a>
      <p>Empresa · Remoto</p><span>Easy Apply</span>
    </a>
    <a href="https://www.linkedin.com/comm/jobs/view/222/">Empresa B · São Paulo, SP</a>
    """
    vagas = extrair_vagas_html(html)
    assert [(v.linkedin_id, v.titulo, v.empresa, v.local, v.easy_apply) for v in vagas] == [
        ("111", "Analista & Pentester", "Empresa", "Remoto", True)]
