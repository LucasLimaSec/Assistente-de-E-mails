import email
from datetime import datetime, timedelta, timezone
from email import policy
from pathlib import Path

import pytest

from src import email_reader
from src.email_reader import (Coleta, coletar, coletar_conta, corresponde, ler_internaldate, limpar_corpo,
                              recortar_aviso,
                              mascarar_numeros, motivo_descarte)

FIXTURES = Path(__file__).parent / "fixtures"
BRT = timezone(timedelta(hours=-3))
INICIO = datetime(2026, 10, 30, 0, 0, tzinfo=BRT)
FIM = datetime(2026, 10, 30, 23, 0, tzinfo=BRT)
PROPRIO = "voce@example.org"
CONTA = {"nome": "pessoal", "tipo": "imap", "servidor": "imap.example.org", "porta": 993,
         "endereco_env": "EMAIL_TESTE", "senha_env": "SENHA_TESTE"}

# uid -> (INTERNALDATE, arquivo)
CAIXA = {
    "11": ("30-Oct-2026 09:12:00 -0300", "pessoal_orcamento.eml"),
    "12": ("30-Oct-2026 06:00:00 -0300", "newsletter.eml"),
    "13": ("30-Oct-2026 10:30:00 -0300", "freelancer.eml"),
    "14": ("30-Oct-2026 07:45:00 -0300", "sistema_noreply.eml"),
    "15": ("30-Oct-2026 11:00:00 -0300", "resposta_automatica.eml"),
    "16": ("30-Oct-2026 14:00:00 -0300", "html_somente.eml"),
    # Mesmo dia do SINCE, mas antes do início da janela: deve ser ignorado.
    "10": ("29-Oct-2026 23:30:00 -0300", "pessoal_orcamento.eml"),
}
ENVIADOS = {
    "71": ("30-Oct-2026 15:00:00 -0300", "enviado_resposta.eml"),
    "70": ("29-Oct-2026 18:00:00 -0300", "enviado_resposta.eml"),   # antes da janela
}
PASTA_ENVIADOS = '"[Gmail]/E-mails enviados"'


class FakeIMAP:
    """Imita as respostas do imaplib para SEARCH e FETCH."""

    def __init__(self, gmail=True, promocoes=(), com_enviados=True):
        self.capabilities = ("IMAP4REV1", "X-GM-EXT-1") if gmail else ("IMAP4REV1",)
        self.promocoes = list(promocoes)
        self.com_enviados = com_enviados
        self.comandos = []
        self.readonly = None
        self.abertas = []
        self.caixa = CAIXA
        self.saiu = False

    def list(self):
        linhas = [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasChildren \\Noselect) "/" "[Gmail]"']
        if self.com_enviados:
            linhas.append(b'(\\HasNoChildren \\Sent) "/" ' + PASTA_ENVIADOS.encode())
        return "OK", linhas

    def login(self, usuario, senha):
        return "OK", [b"logado"]

    def select(self, caixa, readonly=False):
        self.readonly = readonly
        self.abertas.append((caixa, readonly))
        self.caixa = ENVIADOS if caixa == PASTA_ENVIADOS else CAIXA
        return "OK", [str(len(self.caixa)).encode()]

    def uid(self, comando, *args):
        self.comandos.append((comando, args))
        if comando == "SEARCH":
            uids = self.promocoes if args[0] == "X-GM-RAW" else list(self.caixa)
            return "OK", [" ".join(uids).encode()]
        uids, partes = args
        dados = []
        for uid in uids.split(","):
            interno, arquivo = self.caixa[uid]
            bruto = (FIXTURES / arquivo).read_bytes()
            if "HEADER" in partes:
                conteudo = bruto.split(b"\n\n", 1)[0] + b"\n\n"
                meta = f'{uid} (UID {uid} INTERNALDATE "{interno}" BODY[HEADER] {{{len(conteudo)}}}'
            else:
                conteudo = bruto
                meta = f"{uid} (UID {uid} BODY[]<0> {{{len(conteudo)}}}"
            dados += [(meta.encode(), conteudo), b")"]
        return "OK", dados

    def logout(self):
        self.saiu = True


def rodar(filtros=None, **kwargs_imap):
    imap = FakeIMAP(**kwargs_imap)
    cfg = {"filtros": filtros or {}, "privacidade": {"max_caracteres_corpo": 1500}}
    coleta = Coleta()
    coletar_conta(CONTA, PROPRIO, "senha", INICIO, FIM, cfg, coleta, conectar=lambda *a, **k: imap)
    return coleta, imap


def por_assunto(coleta):
    return {e.assunto: e for e in coleta.emails}


def motivos(coleta):
    return {d.assunto: d.motivo for d in coleta.descartados}


def test_somente_leitura():
    _, imap = rodar()
    assert imap.abertas == [("INBOX", True), (PASTA_ENVIADOS, True)]
    fetches = [args[1] for comando, args in imap.comandos if comando == "FETCH"]
    assert fetches and all("PEEK" in partes for partes in fetches)
    assert imap.saiu


def test_filtra_newsletter_automaticos_e_janela():
    coleta, _ = rodar()
    assert set(por_assunto(coleta)) == {"Re: Aprovar orçamento do projeto", "Reunião de amanhã"}
    assert motivos(coleta) == {
        "Black Friday antecipada: 50% OFF": "newsletter",
        "Nova proposta para o seu perfil: Site institucional": "automático",
        "Seu extrato está disponível": "automático",
        "Ausente: Proposta comercial": "automático",
    }
    # A mensagem das 23:30 do dia anterior fica fora da janela e nem é contada.
    assert len(coleta.emails) + len(coleta.descartados) == 6


def test_categoria_promocoes_do_gmail():
    coleta, _ = rodar(promocoes=["12"])
    assert motivos(coleta)["Black Friday antecipada: 50% OFF"] == "promoção"


def test_sem_gmail_nao_busca_categorias():
    _, imap = rodar(gmail=False)
    assert not any(args and args[0] == "X-GM-RAW" for _, args in imap.comandos)


def test_incluir_sempre_e_vip_passam_pelos_filtros():
    coleta, _ = rodar({"incluir_sempre": ["@freela.example.com"], "vip": ["@empresa.example.com"]})
    emails = por_assunto(coleta)
    assert "Nova proposta para o seu perfil: Site institucional" in emails
    assert emails["Reunião de amanhã"].vip
    assert not emails["Re: Aprovar orçamento do projeto"].vip


def test_excluir_vence_vip():
    coleta, _ = rodar({"excluir_remetentes": ["carlos@empresa.example.com"], "vip": ["@empresa.example.com"]})
    assert motivos(coleta)["Reunião de amanhã"] == "excluído"


def test_corpo_limpo_e_mascarado():
    coleta, _ = rodar()
    e = por_assunto(coleta)["Re: Aprovar orçamento do projeto"]
    assert e.remetente == "maria.souza@example.com"
    assert e.remetente_nome == "Maria Souza"
    assert e.conversa == "<original-1@example.org>"
    assert "aprovação do orçamento até segunda, 02/11/2026" in e.corpo
    assert "R$ 4.500,00" in e.corpo
    for sensivel in ("123.456.789-09", "12345678-9", "0001-90", "98765-4321"):
        assert sensivel not in e.corpo
    assert "[número]" in e.corpo
    assert "Gerente de Projetos" not in e.corpo        # assinatura
    assert "me manda o orçamento" not in e.corpo       # histórico citado


def test_html_vira_texto_sem_citacao():
    coleta, _ = rodar()
    corpo = por_assunto(coleta)["Reunião de amanhã"].corpo
    assert "podemos mover a reunião para as 15h?" in corpo
    assert "Confirma até hoje & me avisa." in corpo
    for lixo in ("alert", "color", "Mensagem antiga", "aninhada", "Em ter."):
        assert lixo not in corpo


def test_enviado_por_voce_e_spam():
    msg = email.message_from_string("From: voce@example.org\nSubject: x\n\ncorpo", policy=policy.default)
    assert motivo_descarte(msg, "voce@example.org", PROPRIO, {}, False) == "enviado por você"
    msg = email.message_from_string("From: a@example.com\nX-Spam-Flag: YES\n\ncorpo", policy=policy.default)
    assert motivo_descarte(msg, "a@example.com", PROPRIO, {}, False) == "spam"


@pytest.mark.parametrize("remetente, automatico", [
    ("no-reply@example.com", True),
    ("noreply-pt@freela.example.com", True),
    ("jobalerts-noreply@rede.example.com", True),
    ("do_not_reply@banco.example.com", True),
    ("notificacoes@freela.example.com", True),
    ("maria.souza@example.com", False),
    ("norberto@example.com", False),
])
def test_remetentes_automaticos(remetente, automatico):
    msg = email.message_from_string(f"From: {remetente}\nSubject: x\n\ncorpo", policy=policy.default)
    esperado = "automático" if automatico else None
    assert motivo_descarte(msg, remetente, PROPRIO, {}, False) == esperado
    # incluir_sempre passa por cima
    assert motivo_descarte(msg, remetente, PROPRIO, {"incluir_sempre": [remetente]}, False) is None


@pytest.mark.parametrize("endereco, padroes, esperado", [
    ("x@mail.freela.example.com", ["@freela.example.com"], True),
    ("x@freela.example.com", ["@FREELA.example.com"], True),
    ("x@notfreela.example.com", ["@freela.example.com"], False),
    ("maria@example.com", ["maria@example.com"], True),
    ("maria2@example.com", ["maria@example.com"], False),
])
def test_corresponde(endereco, padroes, esperado):
    assert corresponde(endereco, padroes) is esperado


def test_frase_comecando_com_em_nao_corta_o_texto():
    texto = "Em anexo segue o contrato.\nEle escreveu: confere tudo antes."
    assert limpar_corpo(texto, 1500) == texto


def test_trunca_no_limite():
    corpo = limpar_corpo("palavra " * 100, 50)
    assert corpo.endswith("…") and len(corpo) <= 51


def test_mascara_preserva_datas_horas_e_valores():
    texto = "Dia 31/10/2026 às 10:30, valor R$ 1.234,56, pedido 4521."
    assert mascarar_numeros(texto) == texto


@pytest.mark.parametrize("texto", ["02-Nov-2026 08:05:09 -0300", " 2-Nov-2026 08:05:09 -0300"])
def test_ler_internaldate(texto):
    # O IMAP pode mandar o dia com espaço à esquerda em vez de zero.
    assert ler_internaldate(texto) == datetime(2026, 11, 2, 8, 5, 9, tzinfo=BRT)


def test_coletar_reporta_erros_sem_parar(monkeypatch):
    monkeypatch.delenv("EMAIL_TESTE", raising=False)
    cfg = {"contas": [CONTA, {"nome": "trabalho", "tipo": "outlook_oauth"}],
           "filtros": {}, "privacidade": {"max_caracteres_corpo": 1500}}
    coleta = coletar(cfg, INICIO, FIM)
    assert len(coleta.erros) == 2
    assert "EMAIL_TESTE" in coleta.erros[0]
    assert "ainda não implementado" in coleta.erros[1]


def test_falha_de_conexao_vira_erro(monkeypatch):
    monkeypatch.setenv("EMAIL_TESTE", PROPRIO)
    monkeypatch.setenv("SENHA_TESTE", "x")

    def recusar(*a, **k):
        raise OSError("conexão recusada")

    monkeypatch.setattr(email_reader.imaplib, "IMAP4_SSL", recusar)
    cfg = {"contas": [CONTA], "filtros": {}, "privacidade": {"max_caracteres_corpo": 1500}}
    coleta = coletar(cfg, INICIO, FIM)
    assert coleta.erros == ["[pessoal] conexão recusada"]


AVISO_99FREELAS = """Olá, Fulano de Tal, há um novo projeto que pode ser do seu interesse. Veja os detalhes.

Visualizar no navegador
|
Cancelar inscrição

Olá, Fulano de Tal.

Há um novo projeto que pode ser do seu interesse:

Pentest em loja virtual

Segurança & TI
| Especialista
| Orçamento: Aberto

Preciso de um teste de invasão na minha loja...
Leia mais.

Habilidades desejadas: Python e OWASP

  * Este é um email automático. Para enviar uma proposta ou pergunta, clique no botão abaixo.

Enviar Proposta

99Freelas, 2014 - 2026
"""


def test_recorta_aviso_do_99freelas_sem_nome_nem_rodape():
    corpo = limpar_corpo(recortar_aviso(AVISO_99FREELAS, "no-reply@99freelas.com.br"), 1500)
    assert corpo.startswith("Pentest em loja virtual")
    assert "Habilidades desejadas: Python e OWASP" in corpo
    for ruido in ("Fulano", "Cancelar inscrição", "Leia mais", "Enviar Proposta", "automático", "2014"):
        assert ruido not in corpo


def test_recorte_nao_afeta_outros_remetentes_nem_formato_desconhecido():
    assert recortar_aviso(AVISO_99FREELAS, "maria@example.com") == AVISO_99FREELAS
    assert recortar_aviso("Texto em outro formato", "no-reply@99freelas.com.br") == "Texto em outro formato"


def test_le_enviados_da_janela_para_concluir_tarefas():
    coleta, _ = rodar()
    assert len(coleta.enviados) == 1
    s = coleta.enviados[0]
    assert (s.message_id, s.conversa, s.responde_a) == ("<resposta-3@example.org>", "<original-1@example.org>",
                                                        "<resposta-2@example.com>")
    # Mesma conversa do e-mail da Maria recebido.
    assert por_assunto(coleta)["Re: Aprovar orçamento do projeto"].conversa == s.conversa


def test_sem_pasta_de_enviados_segue_normal():
    coleta, imap = rodar(com_enviados=False)
    assert coleta.enviados == [] and not coleta.erros and len(coleta.emails) == 2
    assert imap.abertas == [("INBOX", True)]


# --- alertas de vagas ---------------------------------------------------------------------------

CFG_VAGAS = {"enabled": True, "fontes": ["jobalerts-noreply@linkedin.com"]}


def rodar_com_vagas(monkeypatch, arquivos, vagas_cfg=CFG_VAGAS):
    for i, arquivo in enumerate(arquivos):
        monkeypatch.setitem(CAIXA, f"3{i}", (f"30-Oct-2026 0{8 + i}:00:00 -0300", arquivo))
    imap = FakeIMAP()
    cfg = {"filtros": {}, "privacidade": {"max_caracteres_corpo": 1500}, "vagas": vagas_cfg}
    coleta = Coleta()
    coletar_conta(CONTA, PROPRIO, "senha", INICIO, FIM, cfg, coleta, conectar=lambda *a, **k: imap)
    return coleta, imap


def test_alerta_de_vagas_vai_para_a_lista_de_vagas(monkeypatch):
    coleta, imap = rodar_com_vagas(monkeypatch, ["linkedin_06.eml", "linkedin_05.eml"])
    assert [len(a.vagas) for a in coleta.alertas_vagas] == [6, 1]
    alerta = coleta.alertas_vagas[0]
    assert alerta.remetente == "jobalerts-noreply@linkedin.com"
    assert alerta.message_id == "<alerta-vagas-6@linkedin.example>"
    assert alerta.data == datetime(2026, 10, 30, 8, 0, tzinfo=BRT)
    # Não vira e-mail comum (não passa pela análise) nem é descartado como newsletter.
    assert not any(e.remetente == alerta.remetente for e in coleta.emails)
    assert not any(d.remetente == alerta.remetente for d in coleta.descartados)
    assert coleta.erros == []
    fetches = [args[1] for comando, args in imap.comandos if comando == "FETCH"]
    assert f"(BODY.PEEK[]<0.{email_reader.LIMITE_BYTES_VAGAS}>)" in fetches


def test_vagas_desligadas_mantem_linkedin_descartado(monkeypatch):
    coleta, _ = rodar_com_vagas(monkeypatch, ["linkedin_06.eml"], {"enabled": False, "fontes": CFG_VAGAS["fontes"]})
    assert coleta.alertas_vagas == []
    assert "automático" in {d.motivo for d in coleta.descartados if d.remetente == "jobalerts-noreply@linkedin.com"}


def test_alerta_sem_vaga_reconhecida_vira_aviso(monkeypatch):
    coleta, _ = rodar_com_vagas(monkeypatch, ["linkedin_formato_novo.eml"])
    assert coleta.alertas_vagas == []
    assert len(coleta.erros) == 1 and "formato mudou" in coleta.erros[0]
