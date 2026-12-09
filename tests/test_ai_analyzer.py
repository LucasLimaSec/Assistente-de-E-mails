from datetime import date, datetime, timedelta, timezone

from src.ai_analyzer import analisar
from src.llm.base import Analise, Contexto, ErroIA, Provedor, ResultadoLote
from tests.test_llm import novo_email

CONTEXTO = Contexto(hoje=date(2026, 10, 30))


def cfg(**llm):
    return {
        "_pasta": None,
        "filtros": {"vip": ["@banco.example.com"]},
        "oportunidades": {"fontes": ["@freela.example.com"]},
        "llm": {"provider": "falso", "fallback": "none", "lote_emails": 2, "rascunhos": "sob_demanda", **llm},
    }


class ProvedorFalso(Provedor):
    """Responde conforme um roteiro: 'ok', 'erro' ou 'metade' (só o primeiro e-mail de cada chamada)."""

    def __init__(self, nome="falso", roteiro=None, categoria="tarefa"):
        self.nome = nome
        self.roteiro = list(roteiro or [])
        self.categoria = categoria
        self.lotes = []

    def analisar(self, emails, contexto):
        self.lotes.append([e.uid for e in emails])
        passo = self.roteiro.pop(0) if self.roteiro else "ok"
        if passo == "erro":
            raise ErroIA("simulado")
        alvo = emails[:1] if passo == "metade" else emails
        return ResultadoLote([Analise(e.message_id, self.categoria, "responder", "baixa", e.assunto, provedor=self.nome)
                              for e in alvo], tokens_entrada=100, tokens_saida=10)

    def rascunhar(self, email, contexto):
        return f"Rascunho para {email.assunto}", 50, 20


def test_divide_em_lotes_e_soma_tokens():
    emails = [novo_email(i) for i in range(5)]
    principal = ProvedorFalso()
    resultado = analisar(emails, cfg(), CONTEXTO, principal=principal)
    assert principal.lotes == [["0", "1"], ["2", "3"], ["4"]]
    assert [a.message_id for a in resultado.analises] == [e.message_id for e in emails]
    assert (resultado.tokens_entrada, resultado.por_provedor) == (300, {"falso": 5})


def test_tenta_de_novo_e_depois_usa_reserva_e_regras():
    emails = [novo_email(1), novo_email(2)]
    principal = ProvedorFalso(roteiro=["erro", "metade"])     # 2ª tentativa só devolve o 1º e-mail
    reserva = ProvedorFalso(nome="reserva", roteiro=["erro", "erro"])
    resultado = analisar(emails, cfg(), CONTEXTO, principal=principal, reserva=reserva)
    assert principal.lotes == [["1", "2"], ["1", "2"]]
    assert reserva.lotes == [["2"], ["2"]]                    # a reserva também tenta duas vezes
    assert [a.provedor for a in resultado.analises] == ["falso", "regras"]
    assert len(resultado.erros) == 3


def test_prazo_esgotado_manda_o_resto_para_as_regras():
    emails = [novo_email(i) for i in range(4)]
    principal = ProvedorFalso()
    limite = datetime(2026, 10, 30, 7, 55, tzinfo=timezone.utc)
    horarios = iter([limite - timedelta(minutes=5), limite])   # 1º lote antes do prazo, 2º já depois
    resultado = analisar(emails, cfg(), CONTEXTO, principal=principal, prazo_limite=limite,
                         relogio=lambda tz: next(horarios))
    assert principal.lotes == [["0", "1"]]
    assert [a.provedor for a in resultado.analises] == ["falso", "falso", "regras", "regras"]
    assert "prazo" in resultado.erros[0]


def test_config_vale_mais_que_a_ia():
    emails = [
        novo_email(1, remetente="no-reply@banco.example.com"),     # vip
        novo_email(2, remetente="no-reply@freela.example.com"),    # fonte de oportunidades
        novo_email(3),                                              # pessoa comum
    ]
    resultado = analisar(emails, cfg(lote_emails=6), CONTEXTO, principal=ProvedorFalso(categoria="oportunidade"))
    vip, fonte, pessoa = resultado.analises
    assert (vip.categoria, vip.prioridade) == ("tarefa", "alta")
    assert fonte.categoria == "oportunidade"
    assert (pessoa.categoria, pessoa.tipo) == ("tarefa", "responder")


def test_informativo_de_site_de_projetos_continua_informativo():
    emails = [novo_email(1, remetente="noreply@freela.example.com")]
    resultado = analisar(emails, cfg(), CONTEXTO, principal=ProvedorFalso(categoria="informativo"))
    assert resultado.analises[0].categoria == "informativo"


def test_dominios_locais_nunca_vao_para_a_api():
    emails = [novo_email(1, remetente="chefe@empresa.example.com"), novo_email(2)]
    principal = ProvedorFalso(nome="claude")
    resultado = analisar(emails, cfg(local_only_domains=["empresa.example.com"]), CONTEXTO, principal=principal)
    assert principal.lotes == [["2"]]
    assert [a.provedor for a in resultado.analises] == ["regras", "claude"]


def test_rascunhos_em_lote():
    resultado = analisar([novo_email(1, assunto="Orçamento")], cfg(rascunhos="lote"), CONTEXTO,
                         principal=ProvedorFalso())
    assert resultado.analises[0].rascunho == "Rascunho para Orçamento"
    assert resultado.tokens_saida == 30


# --- notas de vagas -----------------------------------------------------------------------------

from src.ai_analyzer import pontuar_vagas  # noqa: E402
from src.linkedin import Vaga  # noqa: E402
from src.llm.base import NotasLote  # noqa: E402


class NotasFalsas(Provedor):
    """Roteiro: 'ok' (nota 7 para todas), 'erro' ou 'metade' (só a primeira vaga de cada chamada)."""

    def __init__(self, nome="falso", roteiro=None):
        self.nome, self.roteiro, self.lotes = nome, list(roteiro or []), []

    def analisar(self, emails, contexto):
        raise AssertionError

    def pontuar_vagas(self, vagas, perfil):
        self.lotes.append([v.linkedin_id for v in vagas])
        passo = self.roteiro.pop(0) if self.roteiro else "ok"
        if passo == "erro":
            raise ErroIA("simulado")
        notas = [7] + [None if passo == "metade" else 7] * (len(vagas) - 1)
        return NotasLote(notas, tokens_entrada=40, tokens_saida=8)


def vagas_(n):
    return [Vaga(str(i), f"Analista de segurança {i}", "Empresa", "Remoto", False) for i in range(1, n + 1)]


def cfg_vagas(**llm):
    c = cfg(**llm)
    c["vagas"] = {"lote": 2, "perfil_env": "PERFIL_TESTE_VAGAS"}
    return c


def test_vagas_em_lotes_com_tokens():
    principal = NotasFalsas()
    r = pontuar_vagas(vagas_(5), cfg_vagas(), principal=principal)
    assert principal.lotes == [["1", "2"], ["3", "4"], ["5"]]
    assert r.notas == [(7, "falso")] * 5
    assert (r.tokens_entrada, r.por_provedor) == (120, {"falso": 5})


def test_vagas_tentam_de_novo_depois_reserva_e_regras(monkeypatch):
    monkeypatch.setenv("PERFIL_TESTE_VAGAS", "analista seguranca")
    principal = NotasFalsas(roteiro=["erro", "metade"])
    reserva = NotasFalsas("reserva", roteiro=["erro", "erro"])
    r = pontuar_vagas(vagas_(2), cfg_vagas(), principal=principal, reserva=reserva)
    assert principal.lotes == [["1", "2"], ["1", "2"]] and reserva.lotes == [["2"], ["2"]]
    assert r.notas[0] == (7, "falso")
    assert r.notas[1] == (6, "regras")      # "analista" e "seguranca" no cargo
    assert r.por_provedor == {"falso": 1, "regras": 1} and len(r.erros) == 3


def test_vagas_depois_do_prazo_vao_pelas_regras():
    agora = datetime(2026, 12, 4, 7, 50, tzinfo=timezone(timedelta(hours=-3)))
    principal = NotasFalsas()
    r = pontuar_vagas(vagas_(3), cfg_vagas(), prazo_limite=agora, principal=principal, relogio=lambda tz: agora)
    assert principal.lotes == []
    assert all(n[1] == "regras" for n in r.notas)
    assert "3 vaga(s)" in r.erros[0]
