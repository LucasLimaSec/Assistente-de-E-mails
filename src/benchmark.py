"""--benchmark-ia: mede tempo, memória e acertos da IA com os e-mails fictícios de tests/fixtures."""

import email
import time
from datetime import date
from email import policy
from email.utils import parsedate_to_datetime
from pathlib import Path

import yaml

from src.config import perfil, perfil_vagas
from src.email_reader import Email, montar_email
from src.llm import criar_provedor
from src.linkedin import Vaga
from src.llm.base import Analise, Contexto, ErroIA

PASTA_AMOSTRAS = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
HOJE_AMOSTRAS = date(2026, 10, 30)   # data dos e-mails fictícios, para os prazos fazerem sentido
PERFIL_EXEMPLO = "Pentest web e de APIs, desenvolvimento seguro, Python, OWASP"
EMAILS_POR_DIA = 30                  # para estimar a duração da análise diária
PERFIL_EXEMPLO_VAGAS = ("Analista de segurança da informação ou cibersegurança, SOC, AppSec, pentest, red team, "
                        "engenheiro de software; júnior ou pleno; presencial, híbrido ou remoto")
VAGAS_POR_DIA = 30
META_VAGAS = 17                      # acertos mínimos (de 20) para a etapa 9.3


def carregar_amostras(pasta: Path = PASTA_AMOSTRAS) -> list[tuple[Email, dict]]:
    esperado = yaml.safe_load((pasta / "esperado.yaml").read_text(encoding="utf-8"))
    amostras = []
    for arquivo, gabarito in esperado.items():
        msg = email.message_from_bytes((pasta / arquivo).read_bytes(), policy=policy.default)
        recebido = parsedate_to_datetime(str(msg["Date"]))
        amostras.append((montar_email(msg, "amostra", arquivo, recebido, {}, 1500), gabarito))
    return amostras


def conferir(analise: Analise | None, gabarito: dict) -> dict[str, bool]:
    """Quais campos do gabarito a análise acertou."""
    if analise is None:
        return {campo: False for campo in gabarito}
    acertos = {}
    for campo, esperado in gabarito.items():
        if campo == "aderencia_min":
            acertos[campo] = analise.aderencia >= esperado
        elif campo == "aderencia_max":
            acertos[campo] = analise.aderencia <= esperado
        else:
            acertos[campo] = getattr(analise, campo) == esperado
    return acertos


def rodar(cfg: dict, nome_provedor: str | None = None) -> int:
    nome = nome_provedor or cfg["llm"]["provider"]
    provedor = criar_provedor(nome, cfg)
    ok, detalhe = provedor.disponivel()
    if not ok:
        print(f"[FALHA] IA ({nome}): {detalhe}")
        return 1

    amostras = carregar_amostras()
    contexto = Contexto(hoje=HOJE_AMOSTRAS, perfil=perfil(cfg) or PERFIL_EXEMPLO)
    tamanho = cfg["llm"]["lote_emails"]
    print(f"Benchmark: {len(amostras)} e-mails fictícios, provedor {nome}, lotes de {tamanho}")
    print(f"Perfil usado: {contexto.perfil}\n")

    analises: dict[str, Analise] = {}
    entrada = saida = 0
    tempo_total = 0.0
    falhas = 0
    for i in range(0, len(amostras), tamanho):
        lote = [e for e, _ in amostras[i:i + tamanho]]
        inicio = time.monotonic()
        try:
            resultado = provedor.analisar(lote, contexto)
        except ErroIA as e:
            duracao = time.monotonic() - inicio
            tempo_total += duracao
            falhas += 1
            print(f"  Lote {i // tamanho + 1}: FALHOU em {duracao:.1f} s ({e})")
            continue
        duracao = time.monotonic() - inicio
        tempo_total += duracao
        entrada += resultado.tokens_entrada
        saida += resultado.tokens_saida
        analises.update({a.message_id: a for a in resultado.analises})
        velocidade = f", {resultado.tokens_saida / duracao:.1f} tokens/s na saída" if resultado.tokens_saida else ""
        print(f"  Lote {i // tamanho + 1}: {len(resultado.analises)}/{len(lote)} e-mails em {duracao:.1f} s{velocidade}")

    memoria = getattr(provedor, "memoria_em_uso", lambda: None)()

    print("\nResultado por e-mail (✓ acertou o gabarito, ✗ errou):")
    totais: dict[str, list[int]] = {}
    for e, gabarito in amostras:
        a = analises.get(e.message_id)
        acertos = conferir(a, gabarito)
        for campo, certo in acertos.items():
            chave = "aderencia" if campo.startswith("aderencia") else campo
            totais.setdefault(chave, [0, 0])
            totais[chave][0] += certo
            totais[chave][1] += 1
        marca = "✓" if all(acertos.values()) else "✗"
        if a is None:
            print(f"  {marca} {e.assunto[:55]:<55} sem resposta válida")
            continue
        extra = f" aderência {a.aderencia}" if a.categoria == "oportunidade" else ""
        prazo = f" prazo {a.prazo}" if a.prazo else ""
        print(f"  {marca} {e.assunto[:55]:<55} {a.categoria}/{a.tipo}/{a.prioridade}{extra}{prazo}")
        print(f"      título: {a.titulo}")

    print("\nAcertos:", " · ".join(f"{campo} {c}/{t}" for campo, (c, t) in totais.items()))
    respondidos = len(analises)
    if tempo_total:
        # Tempo por e-mail enviado (inclui lotes que falharam): é o que a madrugada vai gastar.
        por_email = tempo_total / len(amostras)
        print(f"Tempo: {tempo_total:.0f} s no total, {por_email:.1f} s por e-mail "
              f"(~{por_email * EMAILS_POR_DIA / 60:.0f} min para {EMAILS_POR_DIA} e-mails por dia)")
    print(f"Tokens: {entrada} entrada / {saida} saída")
    if memoria:
        print(f"Memória do modelo carregado: {memoria / 1024 ** 3:.1f} GB")
    if falhas:
        print(f"Lotes com falha: {falhas}")

    _medir_rascunho(provedor, amostras, contexto)
    return 1 if falhas or respondidos < len(amostras) else 0


def _medir_rascunho(provedor, amostras: list[tuple[Email, dict]], contexto: Contexto) -> None:
    alvo = next((e for e, g in amostras if g.get("tipo") == "responder"), None)
    if alvo is None or provedor.nome == "regras":
        return
    print(f"\nRascunho sob demanda para: {alvo.assunto}")
    inicio = time.monotonic()
    try:
        texto, _, _ = provedor.rascunhar(alvo, contexto)
    except ErroIA as e:
        print(f"  FALHOU ({e})")
        return
    print(f"  Gerado em {time.monotonic() - inicio:.1f} s:\n")
    print("  " + texto.replace("\n", "\n  "))


# --- --benchmark-ia --vagas ---------------------------------------------------------------------

def carregar_vagas(pasta: Path = PASTA_AMOSTRAS) -> list[tuple[Vaga, tuple[int, int]]]:
    """As 20 vagas do gabarito, com título, empresa e local tirados do esperado_vagas.yaml."""
    gabarito = yaml.safe_load((pasta / "gabarito_vagas.yaml").read_text(encoding="utf-8"))
    todas = yaml.safe_load((pasta / "esperado_vagas.yaml").read_text(encoding="utf-8"))
    por_id = {v["id"]: v for lista in todas.values() for v in lista}
    return [(Vaga(i, por_id[i]["titulo"], por_id[i]["empresa"], por_id[i]["local"], por_id[i]["easy_apply"]),
             tuple(faixa)) for i, faixa in gabarito.items()]


def rodar_vagas(cfg: dict, nome_provedor: str | None = None) -> int:
    nome = nome_provedor or cfg["llm"]["provider"]
    provedor = criar_provedor(nome, cfg)
    ok, detalhe = provedor.disponivel()
    if not ok:
        print(f"[FALHA] IA ({nome}): {detalhe}")
        return 1

    amostras = carregar_vagas()
    texto_perfil = perfil_vagas(cfg) or PERFIL_EXEMPLO_VAGAS
    tamanho = (cfg.get("vagas") or {}).get("lote", 10)
    print(f"Benchmark de vagas: {len(amostras)} vagas reais, provedor {nome}, lotes de {tamanho}")
    print(f"Perfil usado: {texto_perfil}")
    if texto_perfil != PERFIL_EXEMPLO_VAGAS:
        print("(o gabarito foi feito para o perfil de exemplo; com outro perfil, algumas faixas podem não valer)")
    print()

    notas: list[int | None] = []
    entrada = saida = 0
    tempo_total = 0.0
    falhas = 0
    for i in range(0, len(amostras), tamanho):
        lote = [v for v, _ in amostras[i:i + tamanho]]
        inicio = time.monotonic()
        try:
            resultado = provedor.pontuar_vagas(lote, texto_perfil)
        except ErroIA as e:
            tempo_total += time.monotonic() - inicio
            falhas += 1
            notas += [None] * len(lote)
            print(f"  Lote {i // tamanho + 1}: FALHOU em {time.monotonic() - inicio:.1f} s ({e})")
            continue
        duracao = time.monotonic() - inicio
        tempo_total += duracao
        entrada += resultado.tokens_entrada
        saida += resultado.tokens_saida
        notas += resultado.notas
        validas = sum(n is not None for n in resultado.notas)
        print(f"  Lote {i // tamanho + 1}: {validas}/{len(lote)} vagas em {duracao:.1f} s")

    memoria = getattr(provedor, "memoria_em_uso", lambda: None)()

    print("\nResultado por vaga (✓ nota dentro da faixa do gabarito):")
    acertos = 0
    for (vaga, (minimo, maximo)), nota in zip(amostras, notas):
        certo = nota is not None and minimo <= nota <= maximo
        acertos += certo
        texto_nota = f"{nota:>2}" if nota is not None else " -"
        print(f"  {'✓' if certo else '✗'} {texto_nota} (esperado {minimo}–{maximo})  "
              f"{vaga.titulo[:50]} – {vaga.empresa[:25]}")

    print(f"\nAcertos: {acertos}/{len(amostras)} (meta: {META_VAGAS})")
    if tempo_total:
        por_vaga = tempo_total / len(amostras)
        print(f"Tempo: {tempo_total:.0f} s no total, {por_vaga:.1f} s por vaga "
              f"(~{por_vaga * VAGAS_POR_DIA / 60:.0f} min para {VAGAS_POR_DIA} vagas por dia, além dos e-mails)")
    print(f"Tokens: {entrada} entrada / {saida} saída")
    if memoria:
        print(f"Memória do modelo carregado: {memoria / 1024 ** 3:.1f} GB")
    if falhas:
        print(f"Lotes com falha: {falhas}")
    return 0 if acertos >= META_VAGAS and not falhas else 1
