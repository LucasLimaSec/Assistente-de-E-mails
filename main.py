"""Assistente de E-mails: orquestra o fluxo diário."""

import argparse
import logging
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from src.ai_analyzer import analisar, montar_contexto
from src import kanban, storage
from src.config import caminho_banco, carregar_config, validar_config
from src.email_reader import Coleta, coletar
from src.janela import inicio_janela
from src.verificacao import verificar_tudo

DIAS_ABREV = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]


def carregar_valido(caminho_config: str) -> dict | None:
    try:
        cfg = carregar_config(caminho_config)
    except (OSError, ValueError) as e:
        print(f"[FALHA] Config: não foi possível ler {caminho_config} ({e})")
        return None
    erros = validar_config(cfg)
    if erros:
        print("[FALHA] Config: " + "; ".join(erros))
        return None
    return cfg


def checar(caminho_config: str) -> int:
    try:
        cfg = carregar_config(caminho_config)
    except (OSError, ValueError) as e:
        print(f"[FALHA] Config: não foi possível ler {caminho_config} ({e})")
        return 1

    resultados = verificar_tudo(cfg)
    for r in resultados:
        print(f"[{' OK ' if r.ok else 'FALHA'}] {r.nome}: {r.detalhe}")
    falhas = sum(not r.ok for r in resultados)
    print(f"\n{len(resultados) - falhas} ok, {falhas} com falha.")
    return 1 if falhas else 0


def formatar_data(quando: datetime) -> str:
    return f"{DIAS_ABREV[quando.weekday()]} {quando:%d/%m %H:%M}"


def coletar_janela(cfg: dict, horas: int | None) -> tuple[Coleta, datetime]:
    agora = datetime.now(ZoneInfo(cfg["geral"]["fuso_horario"]))
    inicio = agora - timedelta(hours=horas) if horas else inicio_janela(agora, cfg)
    total_horas = (agora - inicio).total_seconds() / 3600
    print(f"Janela: {formatar_data(inicio)} → {formatar_data(agora)} ({total_horas:.0f} h)\n")
    return coletar(cfg, inicio, agora), agora


def listar_emails(caminho_config: str, horas: int | None, mostrar_descartados: bool,
                  corpo_completo: bool = False) -> int:
    cfg = carregar_valido(caminho_config)
    if cfg is None:
        return 1
    coleta, agora = coletar_janela(cfg, horas)
    fuso = agora.tzinfo

    print(f"{len(coleta.emails)} e-mail(s) relevante(s):")
    for e in coleta.emails:
        marca = "⭐" if e.vip else "•"
        remetente = f"{e.remetente_nome} <{e.remetente}>" if e.remetente_nome else e.remetente
        print(f"\n{marca} [{e.conta}] {formatar_data(e.data.astimezone(fuso))}  {remetente}")
        print(f"  Assunto: {e.assunto}")
        if corpo_completo:
            # Exatamente o texto que a IA recebe (já limpo, mascarado e truncado).
            print("  " + e.corpo.replace("\n", "\n  "))
            continue
        resumo = " ".join(e.corpo.split())
        print(f"  {resumo[:160]}{'…' if len(resumo) > 160 else ''}")

    if coleta.descartados:
        motivos = {}
        for d in coleta.descartados:
            motivos[d.motivo] = motivos.get(d.motivo, 0) + 1
        contagem = ", ".join(f"{motivo}: {n}" for motivo, n in sorted(motivos.items(), key=lambda m: -m[1]))
        print(f"\nDescartados: {len(coleta.descartados)} ({contagem})")
        if mostrar_descartados:
            for d in sorted(coleta.descartados, key=lambda d: d.data):
                print(f"  - [{d.motivo}] {formatar_data(d.data.astimezone(fuso))}  {d.remetente}  {d.assunto}")
        else:
            print("  Use --descartados para ver a lista.")

    if coleta.alertas_vagas:
        total = sum(len(a.vagas) for a in coleta.alertas_vagas)
        print(f"\nAlertas de vagas: {len(coleta.alertas_vagas)} ({total} vagas). Use --vagas para ver a lista.")

    for erro in coleta.erros:
        print(f"\n[FALHA] {erro}")
    return 1 if coleta.erros else 0


def listar_vagas(caminho_config: str, horas: int | None) -> int:
    """Vagas dos alertas da janela, com o resultado do pré-filtro (somente leitura, não grava nada)."""
    from src.vagas import motivo_filtro

    cfg = carregar_valido(caminho_config)
    if cfg is None:
        return 1
    if not (cfg.get("vagas") or {}).get("enabled"):
        print("vagas.enabled está desligado no config.yaml.")
        return 1
    coleta, agora = coletar_janela(cfg, horas)
    fuso = agora.tzinfo

    vistas, filtradas = {}, 0
    for alerta in coleta.alertas_vagas:
        for vaga in alerta.vagas:
            vistas.setdefault(vaga.linkedin_id, (alerta, vaga))
    total = sum(len(a.vagas) for a in coleta.alertas_vagas)
    print(f"{len(coleta.alertas_vagas)} alerta(s) de vagas, {total} vaga(s), {len(vistas)} sem repetição:")
    for alerta in coleta.alertas_vagas:
        print(f"  - [{alerta.conta}] {formatar_data(alerta.data.astimezone(fuso))}  {alerta.assunto}")

    for alerta, vaga in vistas.values():
        motivo = motivo_filtro(vaga, cfg)
        filtradas += bool(motivo)
        marca = "✗" if motivo else ("⚡" if vaga.easy_apply else "•")
        print(f"\n{marca} {vaga.titulo} – {vaga.empresa or '?'} · {vaga.local or '?'}")
        print(f"  {vaga.link}" + (f"  [filtrada: {motivo}]" if motivo else ""))
    print(f"\n{len(vistas) - filtradas} passam pelo pré-filtro, {filtradas} filtrada(s). ⚡ = Candidatura simplificada")

    for erro in coleta.erros:
        print(f"\n[FALHA] {erro}")
    return 1 if coleta.erros else 0


PRIORIDADE_MARCA = {"alta": "🔴", "media": "🟡", "baixa": "🟢"}


def analisar_emails(caminho_config: str, horas: int | None, provedor: str | None) -> int:
    """Coleta e analisa os e-mails reais, só mostrando o resultado (não grava nada)."""
    cfg = carregar_valido(caminho_config)
    if cfg is None:
        return 1
    if provedor:
        cfg["llm"]["provider"] = provedor
    coleta, agora = coletar_janela(cfg, horas)
    for erro in coleta.erros:
        print(f"[FALHA] {erro}")
    if not coleta.emails:
        print("Nenhum e-mail relevante para analisar.")
        return 1 if coleta.erros else 0

    print(f"Analisando {len(coleta.emails)} e-mail(s) com {cfg['llm']['provider']} "
          f"(lotes de {cfg['llm']['lote_emails']}, reserva: {cfg['llm'].get('fallback', 'none')})...\n")
    resultado = analisar(coleta.emails, cfg, montar_contexto(cfg, agora.date()))
    por_id = {a.message_id: a for a in resultado.analises}
    emails = {e.message_id: e for e in coleta.emails}

    tarefas = [a for a in resultado.analises if a.categoria == "tarefa"]
    tarefas.sort(key=lambda a: ["alta", "media", "baixa"].index(a.prioridade))
    print(f"\n📋 TAREFAS ({len(tarefas)})")
    for a in tarefas:
        prazo = f" (prazo {a.prazo})" if a.prazo else ""
        print(f"{PRIORIDADE_MARCA[a.prioridade]} {a.tipo.capitalize()}: {a.titulo}{prazo}  [{a.provedor}]")
        if a.rascunho:
            print("    Rascunho: " + a.rascunho.replace("\n", "\n    "))

    oportunidades = sorted((a for a in resultado.analises if a.categoria == "oportunidade"),
                           key=lambda a: -a.aderencia)
    maximo = (cfg.get("oportunidades") or {}).get("max_no_relatorio", 5)
    print(f"\n💼 OPORTUNIDADES ({len(oportunidades)})")
    for a in oportunidades[:maximo]:
        print(f"• {a.aderencia:>2}/10 {a.titulo}  [{a.provedor}]")
    if len(oportunidades) > maximo:
        print(f"  +{len(oportunidades) - maximo} oportunidade(s)")

    informativos = [a for a in resultado.analises if a.categoria == "informativo"]
    print(f"\nℹ️ INFORMATIVOS ({len(informativos)})")
    for a in informativos:
        print(f"• {emails[a.message_id].assunto}")

    sem_analise = [e for e in coleta.emails if e.message_id not in por_id]
    print(f"\nTempo: {resultado.segundos / 60:.1f} min · tokens {resultado.tokens_entrada} entrada / "
          f"{resultado.tokens_saida} saída · por provedor: {resultado.por_provedor}")
    for erro in resultado.erros:
        print(f"[AVISO] {erro}")
    for e in sem_analise:
        print(f"[FALHA] sem análise: {e.assunto}")
    return 1 if sem_analise else 0


MARCA_TIPO = {"responder": "Responder", "realizar": "Realizar"}


def imprimir_quadro(colunas: dict[str, list[kanban.Tarefa]]) -> None:
    """Quadro completo no terminal (o formato do Telegram, com limite por coluna, vem na Fase 5)."""
    for coluna, titulo in (("a_fazer", "📋 A FAZER"), ("em_andamento", "🔄 EM ANDAMENTO"),
                           ("aguardando", "⏳ AGUARDANDO"), ("feito", "✅ FEITO DESDE O ÚLTIMO RELATÓRIO")):
        tarefas = colunas[coluna]
        print(f"\n{titulo} ({len(tarefas)})")
        for t in tarefas:
            marca = "⚠️" if t.atrasada else PRIORIDADE_MARCA[t.prioridade]
            extras = []
            if t.prazo:
                extras.append(f"prazo {t.prazo}{' VENCIDO' if t.prazo_vencido else ''}")
            if t.atrasada:
                extras.append(f"há {t.dias_parada} dias úteis")
            if t.conta:
                extras.append(t.conta)
            detalhe = f"  ({', '.join(extras)})" if extras else ""
            print(f"{marca} #{t.id} {MARCA_TIPO[t.tipo]}: {t.titulo}{detalhe}")


def abrir_banco(cfg: dict):
    return storage.conectar(caminho_banco(cfg))


def agora_local(cfg: dict) -> datetime:
    return datetime.now(ZoneInfo(cfg["geral"]["fuso_horario"]))


def mostrar_quadro(caminho_config: str) -> int:
    cfg = carregar_valido(caminho_config)
    if cfg is None:
        return 1
    agora = agora_local(cfg)
    conn = abrir_banco(cfg)
    try:
        imprimir_quadro(kanban.quadro(conn, agora, cfg, inicio_janela(agora, cfg)))
    finally:
        conn.close()
    return 0


def mover_tarefa(caminho_config: str, numero: str, coluna: str) -> int:
    cfg = carregar_valido(caminho_config)
    if cfg is None:
        return 1
    conn = abrir_banco(cfg)
    try:
        movida = kanban.mover(conn, int(numero), coluna, agora_local(cfg), motivo="comando")
        destino = kanban.NOMES_COLUNAS[kanban.coluna_valida(coluna)]
        print(f"#{numero} movida para {destino}." if movida else f"#{numero} já estava em {destino}.")
        return 0
    except (kanban.ErroQuadro, ValueError) as e:
        print(f"[FALHA] {e}")
        return 1
    finally:
        conn.close()


def atualizar(caminho_config: str, horas: int | None, provedor: str | None) -> int:
    """Coleta, analisa e grava no quadro; depois mostra o quadro (ainda sem enviar ao Telegram)."""
    from src.fluxo import atualizar_quadro

    cfg = carregar_valido(caminho_config)
    if cfg is None:
        return 1
    if provedor:
        cfg["llm"]["provider"] = provedor
    agora = agora_local(cfg)
    inicio = agora - timedelta(hours=horas) if horas else inicio_janela(agora, cfg)
    print(f"Janela: {formatar_data(inicio)} → {formatar_data(agora)} "
          f"({(agora - inicio).total_seconds() / 3600:.0f} h)")
    conn = abrir_banco(cfg)
    try:
        r = atualizar_quadro(cfg, conn, inicio, agora)
        print(f"\n{len(r.coleta.emails)} e-mail(s) relevante(s): {r.ja_vistos} já processado(s), "
              f"{r.anexados} anexado(s) a tarefas abertas sem IA, {r.para_ia} analisado(s); "
              f"{len(r.coleta.enviados)} enviado(s) por você.")
        if r.analise:
            print(f"IA: {r.analise.segundos / 60:.1f} min, tokens {r.analise.tokens_entrada} entrada / "
                  f"{r.analise.tokens_saida} saída, por provedor {r.analise.por_provedor}")
        s = r.resumo
        print(f"Quadro: {len(s.criadas)} criada(s), {len(s.atualizadas)} atualizada(s), "
              f"{len(s.reabertas)} reaberta(s), {len(s.concluidas)} concluída(s) por resposta enviada.")
        v = r.vagas
        if v.alertas or r.coleta.alertas_vagas:
            print(f"Vagas: {v.alertas} alerta(s) novo(s), {v.novas} vaga(s) nova(s), {v.filtradas} filtrada(s), "
                  f"{v.repetidas} repetida(s).")
        if r.notas_vagas:
            n = r.notas_vagas
            print(f"Notas das vagas: {len(n.notas)} em {n.segundos / 60:.1f} min, tokens {n.tokens_entrada} entrada / "
                  f"{n.tokens_saida} saída, por provedor {n.por_provedor}")

        # Sem retrato do dia aqui: ele marca "relatório enviado" e só o --relatorio grava.
        imprimir_quadro(kanban.quadro(conn, agora, cfg, inicio_janela(agora, cfg)))

        oportunidades = kanban.oportunidades(conn, inicio)
        print(f"\n💼 OPORTUNIDADES NA JANELA ({len(oportunidades)})")
        for titulo, aderencia in oportunidades:
            print(f"• {aderencia:>2}/10 {titulo}")
        for erro in r.erros:
            print(f"[AVISO] {erro}")
        return 1 if r.coleta.erros else 0
    finally:
        conn.close()


def relatorio(caminho_config: str, horas: int | None, provedor: str | None, dry_run: bool) -> int:
    """Fluxo diário completo: coleta, análise, quadro e envio do relatório ao Telegram."""
    from src import rotinas
    from src.telegram_bot import ErroTelegram

    cfg = carregar_valido(caminho_config)
    if cfg is None:
        return 1
    if provedor:
        cfg["llm"]["provider"] = provedor
    agora = agora_local(cfg)
    inicio = agora - timedelta(hours=horas) if horas else inicio_janela(agora, cfg)
    print(f"Janela: {formatar_data(inicio)} → {formatar_data(agora)}"
          f"{' (dry-run: nada é gravado nem enviado)' if dry_run else ''}")
    try:
        r = rotinas.relatorio_diario(cfg, agora, horas=horas, dry_run=dry_run)
    except ErroTelegram as e:
        print(f"[FALHA] Telegram: {e}")
        return 1
    if dry_run:
        print("\n" + r.texto)
    else:
        print(f"Relatório enviado ao Telegram ({r.mensagens} mensagem(ns)).")
    return 0


def resumo_semanal(caminho_config: str, dry_run: bool) -> int:
    from src import rotinas
    from src.telegram_bot import ErroTelegram

    cfg = carregar_valido(caminho_config)
    if cfg is None:
        return 1
    try:
        texto = rotinas.resumo_semanal(cfg, agora_local(cfg), dry_run=dry_run)
    except ErroTelegram as e:
        print(f"[FALHA] Telegram: {e}")
        return 1
    print(texto if dry_run else "Resumo semanal enviado ao Telegram.")
    return 0


def iniciar_bot(caminho_config: str) -> int:
    from src.telegram_bot import ErroTelegram, rodar_bot

    cfg = carregar_valido(caminho_config)
    if cfg is None:
        return 1
    print("Bot no ar: responde só ao TELEGRAM_CHAT_ID. Ctrl+C para parar.")
    try:
        rodar_bot(cfg)
    except ErroTelegram as e:
        print(f"[FALHA] Telegram: {e}")
        return 1
    return 0


def iniciar_servico(caminho_config: str) -> int:
    """Modo permanente do container: bot + análise, relatório e resumo nos horários do config."""
    from src.agendador import rodar_servico
    from src.logs import configurar_arquivo
    from src.telegram_bot import ErroTelegram

    cfg = carregar_valido(caminho_config)
    if cfg is None:
        return 1
    configurar_arquivo(cfg["_pasta"] / "logs")
    try:
        rodar_servico(cfg)
    except ErroTelegram as e:
        logging.getLogger("assistente").error("Telegram: %s", e)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Assistente de E-mails")
    parser.add_argument("--check", action="store_true", help="valida config, chaves e conexões e cria o banco")
    parser.add_argument("--emails", action="store_true",
                        help="lista os e-mails da janela do relatório, já filtrados (somente leitura)")
    parser.add_argument("--vagas", action="store_true",
                        help="lista as vagas dos alertas da janela e o pré-filtro (somente leitura); "
                             "com --benchmark-ia, mede a nota das vagas")
    parser.add_argument("--analisar", action="store_true",
                        help="coleta e analisa os e-mails com a IA, só mostrando o resultado (não grava nada)")
    parser.add_argument("--benchmark-ia", action="store_true",
                        help="mede tempo, memória e acertos da IA com os e-mails fictícios")
    parser.add_argument("--atualizar-quadro", action="store_true",
                        help="coleta, analisa e GRAVA no quadro (não reanalisa e-mails já processados)")
    parser.add_argument("--relatorio", action="store_true",
                        help="fluxo diário completo: coleta, análise, quadro e envio ao Telegram")
    parser.add_argument("--dry-run", action="store_true",
                        help="com --relatorio ou --resumo-semanal: mostra no terminal sem enviar nem gravar nada")
    parser.add_argument("--resumo-semanal", action="store_true", help="envia o resumo da semana ao Telegram")
    parser.add_argument("--bot", action="store_true",
                        help="só o bot respondendo aos comandos, sem os horários (para testes)")
    parser.add_argument("--servico", action="store_true",
                        help="modo do container: bot + análise, relatório e resumo nos horários do config")
    parser.add_argument("--quadro", action="store_true", help="mostra o quadro atual")
    parser.add_argument("--mover", nargs=2, metavar=("N", "COLUNA"),
                        help="move a tarefa N para a coluna (a_fazer, em_andamento, aguardando, feito)")
    parser.add_argument("--provedor", choices=["regras", "ollama", "claude"],
                        help="com --analisar, --atualizar-quadro ou --benchmark-ia: usa este provedor")
    parser.add_argument("--horas", type=int,
                        help="com --emails, --vagas, --analisar, --atualizar-quadro ou --relatorio: últimas N horas em vez da janela")
    parser.add_argument("--descartados", action="store_true",
                        help="com --emails: lista também os descartados e o motivo")
    parser.add_argument("--corpo", action="store_true",
                        help="com --emails: mostra o corpo inteiro, exatamente como a IA recebe")
    parser.add_argument("--config", default="config.yaml", help="caminho do config.yaml")
    args = parser.parse_args(argv)

    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")
    # O httpx registra a URL de cada chamada, e a URL do Telegram contém o token do bot.
    for barulhento in ("httpx", "httpcore"):
        logging.getLogger(barulhento).setLevel(logging.WARNING)
    if args.check:
        return checar(args.config)
    if args.emails:
        return listar_emails(args.config, args.horas, args.descartados, args.corpo)
    if args.vagas and not args.benchmark_ia:
        return listar_vagas(args.config, args.horas)
    if args.analisar:
        return analisar_emails(args.config, args.horas, args.provedor)
    if args.servico:
        return iniciar_servico(args.config)
    if args.bot:
        return iniciar_bot(args.config)
    if args.resumo_semanal:
        return resumo_semanal(args.config, args.dry_run)
    if args.relatorio or args.dry_run:
        return relatorio(args.config, args.horas, args.provedor, args.dry_run)
    if args.atualizar_quadro:
        return atualizar(args.config, args.horas, args.provedor)
    if args.quadro:
        return mostrar_quadro(args.config)
    if args.mover:
        return mover_tarefa(args.config, *args.mover)
    if args.benchmark_ia:
        from src.benchmark import rodar, rodar_vagas
        cfg = carregar_valido(args.config)
        if cfg is None:
            return 1
        return rodar_vagas(cfg, args.provedor) if args.vagas else rodar(cfg, args.provedor)

    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
