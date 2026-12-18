"""Adapter de entrada: linha de comando. Só traduz argumentos para a porta SearchJobs."""

import argparse
import os
import sys
import time
import traceback
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from busca_vagas.application.ports.inbound import Issue, SearchRequest
from busca_vagas.application.ports.sources import SourceError

DEFAULT_CONFIG = "config.json"

EXIT_OK = 0
EXIT_CONFIG_ERROR = 1
EXIT_PARTIAL = 2  # executou, mas houve falhas não fatais (fonte fora do ar, erro da IA...)
EXIT_UNEXPECTED = 3  # bug: exceção não tratada (o traceback vai para o stderr)


def _add_config(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(os.environ.get("BUSCA_VAGAS_CONFIG", DEFAULT_CONFIG)),
        help=f"arquivo de configuração (padrão: $BUSCA_VAGAS_CONFIG ou ./{DEFAULT_CONFIG})",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="busca-vagas", description="Busca e filtra vagas de emprego")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="busca, filtra e (opcionalmente) avalia vagas com IA")
    _add_config(run)
    run.add_argument("--refresh", action="store_true", help="ignora o cache e consulta as fontes")
    run.add_argument("--new-only", action="store_true", help="só vagas ainda não vistas")
    run.add_argument("--match", action="store_true", help="avalia as vagas filtradas com IA")
    run.add_argument("--model", help="sobrescreve o modelo de IA da configuração")
    run.add_argument(
        "--notify",
        action="store_true",
        help="aciona os notificadores de 'notifiers' (vagas novas, falhas e erros graves)",
    )
    sub.add_parser("schema", help="imprime o JSON Schema da configuração (config.schema.json)")

    skills = sub.add_parser(
        "skills",
        help="mapa de habilidades das vagas notificadas: prioridade de estudo e se você já domina",
        description="Lista as habilidades pedidas nas vagas notificadas (data/db/skills.json), da "
        "maior prioridade para a menor. '←' marca prioridade alta/média que você ainda não domina.",
    )
    _add_config(skills)
    skills.add_argument(
        "--reprocess", action="store_true", help="reavalia com IA as vagas já vistas que estão no cache"
    )
    skills.add_argument("--model", help="sobrescreve o modelo de IA da configuração (com --reprocess)")
    skills.add_argument("--know", action="append", default=[], metavar="NOME", help="marca que você domina")
    skills.add_argument(
        "--dont-know", action="append", default=[], metavar="NOME", help="marca que você ainda não domina"
    )
    skills.add_argument(
        "--reset", action="append", default=[], metavar="NOME", help="volta a usar a avaliação da IA"
    )
    skills.add_argument("--limit", type=int, default=40, help="quantas listar (padrão 40; 0 = todas)")
    skills.add_argument("--json", action="store_true", help="imprime a tabela em JSON")

    skills.add_argument(
        "--notion",
        action="store_true",
        help="sincroniza com a tabela de habilidades do Notion: traz o My Proficiency e manda a demanda",
    )
    skills.add_argument("--dry-run", action="store_true", help="com --notion: só mostra o que mudaria")

    discover = sub.add_parser(
        "discover",
        help="procura empresas com vagas do seu interesse no Greenhouse, Lever e Ashby",
        description="Percorre as listas públicas de empresas e guarda as que têm vaga do seu "
        "interesse; o `run` passa a consultá-las. Leva horas, mas continua de onde parou. Sai na "
        "hora se a última varredura completa for recente ou se outra estiver em andamento.",
    )
    _add_config(discover)
    discover.add_argument("--force", action="store_true", help="varre mesmo se a última for recente")
    discover.add_argument("--limit", type=int, metavar="N", help="só N empresas por plataforma (teste)")
    discover.add_argument("--list", action="store_true", help="só lista as empresas já encontradas")

    pipeline = sub.add_parser(
        "pipeline",
        help="mostra em que etapa está cada vaga nova (data/pipeline.json)",
        description="Etapas: 'descricao' (procurando a descrição), 'avaliar' (falta a IA) e "
        "'notificar' (falta entregar). As vagas concluídas saem daqui.",
    )
    _add_config(pipeline)

    gmail = sub.add_parser(
        "gmail",
        help="lista as vagas dos alertas do LinkedIn no seu Gmail (--login autoriza o acesso)",
        description="Mostra o que a fonte 'linkedin_email' lê dos alertas, sem filtrar nem gravar "
        "nada. O acesso é só de leitura e fica salvo em <data_dir>/gmail/.",
    )
    _add_config(gmail)
    gmail.add_argument("--login", action="store_true", help="autoriza (ou renova) o acesso no navegador")
    gmail.add_argument(
        "--status",
        action="store_true",
        help="diz se o acesso vale e até quando, sem ler e-mails (saída 2 = precisa do --login)",
    )
    gmail.add_argument(
        "--check",
        action="store_true",
        help="relê as amostras que falharam (data/gmail/falhas) e apaga as que já são reconhecidas",
    )
    gmail.add_argument(
        "--save-samples",
        action="store_true",
        help="salva os e-mails sem dados pessoais em data/gmail/amostras, para virarem fixtures",
    )
    gmail.add_argument("--days", type=int, default=3, help="alertas dos últimos N dias (padrão 3)")

    cv = sub.add_parser(
        "cv",
        help="gera um currículo adaptado para uma vaga (Markdown, HTML e PDF)",
        description="Adapta o currículo base (seção 'cv' da config) para uma vaga com IA, confere "
        "que nada foi inventado e grava .md, .html e .pdf em cv.output_dir.",
    )
    _add_config(cv)
    cv.add_argument("vaga", nargs="?", help="chave (fonte:empresa:id), URL ou id de uma vaga já buscada")
    cv.add_argument(
        "--file",
        type=Path,
        help="descrição da vaga num arquivo de texto (1ª linha = título; junto com `vaga`, o arquivo "
        "é só a descrição que faltava)",
    )
    cv.add_argument("--company", default="", help="nome da empresa (com --file)")
    cv.add_argument("--lang", help="idioma do currículo, ex.: pt, en (padrão: o idioma da vaga)")
    cv.add_argument("--model", help="sobrescreve o modelo de IA da configuração")
    cv.add_argument("--base", action="store_true", help="só renderiza o currículo base, sem IA")
    cv.add_argument("--no-pdf", action="store_true", help="grava só .md e .html")
    cv.add_argument(
        "--notion",
        action="store_true",
        help="anexa o PDF na coluna 'CV adaptado' da linha da vaga no Notion (notificador 'notion')",
    )
    cv.add_argument(
        "--attach",
        type=Path,
        metavar="ARQUIVO",
        help="em vez de gerar com IA, usa um .pdf pronto ou um .md já gerado (corrigido à mão), "
        "que é renderizado de novo; com --notion, anexa no Notion",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "schema":
        import json

        from busca_vagas.config.schema import json_schema

        print(json.dumps(json_schema(), indent=2, ensure_ascii=False))
        return EXIT_OK
    if args.command == "skills":
        return _skills(args)
    if args.command == "cv":
        return _cv(args)
    if args.command == "discover":
        return _discover(args)
    if args.command == "pipeline":
        return _pipeline(args)
    if args.command == "gmail":
        return _gmail(args)

    # com saída redirecionada (cron), mantém stdout e stderr na ordem certa no log
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(line_buffering=True)

    started = time.monotonic()
    print(f"=== {datetime.now():%Y-%m-%d %H:%M:%S} · busca-vagas run ===")
    code, summary = _run(args)
    print(f"=== fim · exit={code} · {summary} · {time.monotonic() - started:.1f}s ===\n")
    return code


def _run(args: argparse.Namespace) -> tuple[int, str]:
    # imports tardios: `--help` responde sem carregar pydantic/requests
    from busca_vagas.adapters.outbound.storage.lock import file_lock
    from busca_vagas.bootstrap import build_search
    from busca_vagas.config.loader import ConfigError, load_config

    config = None
    try:
        config = load_config(args.config)
        search = build_search(
            config, refresh=args.refresh, match=args.match, model=args.model, notify=args.notify
        )
        if args.notify and not config.notifiers:
            print("aviso: --notify sem nenhum item em 'notifiers' na configuração", file=sys.stderr)
        request = SearchRequest(new_only=args.new_only, match=args.match, notify=args.notify)
        if args.notify:  # duas execuções juntas avisariam as mesmas vagas duas vezes
            with file_lock(config.data_dir / "run.lock") as acquired:
                if not acquired:
                    return EXIT_OK, "outra execução em andamento, nada a fazer"
                report = search.run(request)
        else:
            report = search.run(request)
    except ConfigError as e:
        print(f"erro: {e}", file=sys.stderr)
        _alert(args, config, Issue("configuração", str(e)))
        return EXIT_CONFIG_ERROR, "erro de configuração"
    except Exception as e:
        traceback.print_exc()
        _alert(args, config, Issue(f"erro inesperado ({type(e).__name__})", f"{e} (detalhes no log)"))
        return EXIT_UNEXPECTED, "erro inesperado"

    code = EXIT_PARTIAL if report.errors else EXIT_OK
    return (
        code,
        f"{len(report.results)} selecionadas, {len(report.new_results)} novas, {len(report.errors)} avisos"
        + (f", {report.pending} na fila" if report.pending else "")
        + (f", {len(report.discarded)} descartadas pela área" if report.discarded else ""),
    )


def _discover(args: argparse.Namespace) -> int:
    from busca_vagas.adapters.outbound.storage.json_store import JsonStore
    from busca_vagas.adapters.outbound.storage.lock import file_lock
    from busca_vagas.application.use_cases.discover import COMPANIES_TABLE
    from busca_vagas.bootstrap import build_discover
    from busca_vagas.config.loader import ConfigError, load_config

    def log(message: str) -> None:
        print(f"{datetime.now():%Y-%m-%d %H:%M:%S} · {message}", flush=True)

    try:
        config = load_config(args.config)
        if args.list:
            rows = JsonStore(config.data_dir).items(COMPANIES_TABLE)
            for key, row in sorted(rows.items()):
                print(f"{key:<40} {row['jobs']:>3} vaga(s), ex.: {row['example']}")
            print(f"{len(rows)} empresas")
            return EXIT_OK
        with file_lock(config.data_dir / "discover.lock") as acquired:
            if not acquired:
                log("discover: já tem uma varredura em andamento")
                return EXIT_OK
            # montado já com a trava: o estado é lido depois que a outra varredura terminou
            report = build_discover(config, log).run(force=args.force, limit=args.limit)
    except ConfigError as e:
        print(f"erro: {e}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    except KeyboardInterrupt:
        log("discover: interrompido; a próxima execução continua de onde parou")
        return EXIT_PARTIAL

    if report.skipped:
        log(f"discover: última varredura completa em {report.finished_at[:16]}, nada a fazer")
        return EXIT_OK
    for error in report.errors:
        log(f"AVISO: {error}")
    status = "varredura completa" if report.complete else "incompleta, a próxima execução continua"
    log(
        f"discover: {status} · {report.checked} empresas consultadas, {len(report.new)} novas, "
        f"{report.total_companies} em acompanhamento"
    )
    return EXIT_PARTIAL if report.errors else EXIT_OK


def _pipeline(args: argparse.Namespace) -> int:
    from busca_vagas.bootstrap import build_pipeline
    from busca_vagas.config.loader import ConfigError, load_config

    try:
        items = build_pipeline(load_config(args.config)).items()
    except ConfigError as e:
        print(f"erro: {e}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    for item in sorted(items, key=lambda i: i.stage):
        p = item.result.posting
        print(f"{item.stage:<10} {item.queued_at[:16]}  [{item.result.score:>3}] {p.title} ({p.company})")
        if item.error:
            print(f"{'':<10} última falha: {item.error}")
    print(f"{len(items)} vagas no pipeline")
    return EXIT_OK


def _gmail(args: argparse.Namespace) -> int:
    import webbrowser

    from busca_vagas.adapters.outbound.sources.linkedin_email import save_sample
    from busca_vagas.bootstrap import build_gmail, build_linkedin_email, gmail_login
    from busca_vagas.config.loader import ConfigError, load_config

    def open_url(url: str) -> None:
        print(f"Autorize no navegador. Se ele não abrir, copie este endereço:\n\n{url}\n", flush=True)
        webbrowser.open(url)

    try:
        config = load_config(args.config)
        if args.login:
            print(f"acesso autorizado, salvo em {gmail_login(config, open_url)}\n")
        if args.status:
            return _gmail_status(build_gmail(config))
        source = build_linkedin_email(config, args.days)
        if args.check:
            return _check_samples(source.failures_dir)
        if args.save_samples:
            for message in source.messages():
                print(save_sample(source.samples_dir, message))
            return EXIT_OK
        problem = None
        try:
            postings = source.fetch()
        except SourceError as e:
            if not e.postings:
                raise
            postings, problem = e.postings, e
    except ConfigError as e:
        print(f"erro: {e}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    except SourceError as e:
        print(f"erro: {e}", file=sys.stderr)
        return EXIT_PARTIAL
    for p in postings:
        print(f"{p.title}  ({p.company} / {p.location})\n      {p.url}")
    print(f"\n{len(postings)} vagas nos alertas dos últimos {args.days} dias (antes do filtro)")
    if problem:
        print(f"AVISO: {problem}", file=sys.stderr)
        return EXIT_PARTIAL
    return EXIT_OK


def _gmail_status(client) -> int:
    from busca_vagas.adapters.outbound.gmail import GmailError

    try:
        expires_at = client.check_access()
    except GmailError as e:
        print(f"sem acesso: {e}", file=sys.stderr)
        return EXIT_PARTIAL
    if expires_at is None:
        print("acesso válido, sem prazo para vencer")
    else:
        left = expires_at - datetime.now()
        print(f"acesso válido até {expires_at:%d/%m/%Y %H:%M} (faltam {left.days}d {left.seconds // 3600}h)")
    return EXIT_OK


def _check_samples(folder: Path) -> int:
    from busca_vagas.adapters.outbound.sources.linkedin_email import read_email

    failing = 0
    for path in sorted(folder.glob("*.html")):
        reading = read_email(path.read_text(encoding="utf-8"))
        if reading.postings and not reading.missing:
            path.unlink()
            print(f"ok, apagada: {path.name} ({len(reading.postings)} vagas)")
            continue
        failing += 1
        print(f"FALHA: {path} ({len(reading.postings)} vagas lidas, {len(reading.missing)} não reconhecidas)")
    if not failing:
        print("nenhuma amostra com falha")
        return EXIT_OK
    print(
        "\nPara corrigir: peça ao agente de código para ajustar `read_email` em\n"
        "src/busca_vagas/adapters/outbound/sources/linkedin_email.py até estas amostras serem lidas,\n"
        "copiando uma delas para tests/fixtures/linkedin/. Depois rode `busca-vagas gmail --check`.\n"
        "As vagas dos últimos `since_days` dias são lidas de novo sozinhas no próximo `run`."
    )
    return EXIT_PARTIAL


def _skills(args: argparse.Namespace) -> int:
    import json

    from busca_vagas.bootstrap import build_catalog, build_reprocess
    from busca_vagas.config.loader import ConfigError, load_config

    try:
        config = load_config(args.config)
        if args.reprocess:
            catalog, postings, missing, rules, matcher = build_reprocess(config, args.model)
            print(f"reavaliando {len(postings)} vagas com IA (pode levar alguns minutos)...", file=sys.stderr)
            done, failed = catalog.reprocess(postings, rules, matcher)
            print(f"{len(done)} reavaliadas, {len(failed)} falhas", file=sys.stderr)
            for f in failed:
                print(f"  falha: {f}", file=sys.stderr)
            if missing:
                print(f"{len(missing)} vagas vistas já saíram do cache e ficaram de fora", file=sys.stderr)
        else:
            catalog = build_catalog(config)
            catalog.rebuild()  # sem IA: aplica mudanças da config (aliases, limiares)
    except ConfigError as e:
        print(f"erro: {e}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    marks = [(n, True) for n in args.know] + [(n, False) for n in args.dont_know]
    marks += [(n, None) for n in args.reset]
    for name, known in marks:
        try:
            row = catalog.set_known(name, known)
            print(f"{row['name']}: {_known_label(row)}", file=sys.stderr)
        except KeyError:
            print(f"erro: habilidade '{name}' não encontrada (veja `busca-vagas skills`)", file=sys.stderr)
            return EXIT_CONFIG_ERROR

    if args.dry_run and not args.notion:
        print("erro: --dry-run só vale com --notion", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    if args.notion:
        return _sync_skills(catalog, config, args.dry_run, args.model)

    rows = catalog.skills()
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return EXIT_OK
    if not rows:
        print("nenhuma habilidade ainda: elas vêm das vagas notificadas com --match --notify")
        print("(para as vagas já vistas: busca-vagas skills --reprocess)")
        return EXIT_OK
    shown = rows[: args.limit] if args.limit > 0 else rows
    print(f"{'prioridade':<10} {'nota':>4}  {'domina':<12} {'vagas':>5} {'obrig/desej':>11}  habilidade")
    for r in shown:
        flag = " ←" if r["priority"] != "baixa" and r.get("known") is False else ""
        print(
            f"{r['priority']:<10} {r['priority_score']:>4}  {_known_label(r):<12} {len(r['postings']):>5} "
            f"{r['required_in']:>5}/{r['optional_in']:<5}  {r['name']}{flag}"
        )
    total = len(catalog.postings())
    more = f" (mostrando {len(shown)}; --limit 0 lista todas)" if len(shown) < len(rows) else ""
    print(f"\n{len(rows)} habilidades em {total} vagas{more} · ← = prioridade alta/média que você não domina")
    return EXIT_OK


def _sync_skills(catalog, config, dry_run: bool, model: str | None) -> int:
    from busca_vagas.application.ports.skills import SkillsBoardError
    from busca_vagas.bootstrap import build_skill_classifier, build_skills_board, skills_min_postings
    from busca_vagas.config.loader import ConfigError

    try:
        result = catalog.sync(
            build_skills_board(config),
            skills_min_postings(config),
            classifier=build_skill_classifier(config, model),
            dry_run=dry_run,
        )
    except ConfigError as e:
        print(f"erro: {e}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    except SkillsBoardError as e:
        print(f"erro ao sincronizar com o Notion: {e}", file=sys.stderr)
        return EXIT_PARTIAL
    if dry_run:
        print("simulação: nada foi gravado")
    for name, known in result.marks.items():
        print(f"do Notion: {name} = {'domina' if known else 'não domina'}")
    for name, labels in result.classified.items():
        print(f"classificada pela IA: {name} = {labels.category or '?'} · {labels.area or '?'}")
    print(f"criadas no Notion ({len(result.created)}): {', '.join(result.created) or '-'}")
    print(f"atualizadas no Notion ({len(result.updated)}): {', '.join(result.updated) or '-'}")
    if result.classify_error:
        print(f"AVISO: categorias das habilidades: {result.classify_error}", file=sys.stderr)
        return EXIT_PARTIAL
    return EXIT_OK


def _cv(args: argparse.Namespace) -> int:
    from busca_vagas.bootstrap import build_tailor, find_posting
    from busca_vagas.config.loader import ConfigError, load_config
    from busca_vagas.domain.models import Posting

    try:
        config = load_config(args.config)
        if args.notion and args.no_pdf:
            print("erro: --notion envia o PDF; não use --no-pdf", file=sys.stderr)
            return EXIT_CONFIG_ERROR
        tailor = build_tailor(config, model=args.model, pdf=not args.no_pdf, notion=args.notion)
        if args.base:
            langs = [args.lang] if args.lang else list(config.cv.base)
            for lang in langs:
                for path in tailor.render_base(lang):
                    print(path)
            return EXIT_OK
        if args.file and not args.vaga:
            lines = args.file.read_text(encoding="utf-8").strip().splitlines()
            if not lines:
                print(f"erro: {args.file} está vazio", file=sys.stderr)
                return EXIT_CONFIG_ERROR
            posting = Posting(
                source="arquivo",
                company=args.company,
                title=lines[0].strip(),
                url="",
                description="\n".join(lines[1:]),
            )
        elif args.vaga:
            posting = find_posting(config, args.vaga)
            if posting is None:
                print(
                    f"erro: vaga '{args.vaga}' não encontrada no cache nem no Notion (use "
                    "a chave ou URL que o `run` mostra, ou --file com a descrição)",
                    file=sys.stderr,
                )
                return EXIT_CONFIG_ERROR
            if args.file:
                posting = replace(posting, description=args.file.read_text(encoding="utf-8").strip())
            if not posting.description and not args.attach:
                print(
                    "erro: esta vaga veio sem descrição. Copie o texto da vaga para um arquivo e use: "
                    f"busca-vagas cv {args.vaga} --file ARQUIVO",
                    file=sys.stderr,
                )
                return EXIT_CONFIG_ERROR
        else:
            print("erro: informe a vaga (chave, URL ou id), --file ou --base", file=sys.stderr)
            return EXIT_CONFIG_ERROR
        if args.attach:
            files = tailor.render_file(args.attach) if args.attach.suffix.lower() == ".md" else [args.attach]
            for path in files:
                print(path)
            return _publish(tailor, posting, files) if args.notion else EXIT_OK
        print(f"adaptando o currículo para: {posting.title} ({posting.company or '?'})", file=sys.stderr)
        output = tailor.tailor(posting, args.lang)
    except (ConfigError, ValueError, OSError) as e:
        print(f"erro: {e}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    result = output.resume
    if result.error and not result.markdown:
        print(f"erro da IA: {result.error}", file=sys.stderr)
        return EXIT_PARTIAL
    if result.notes:
        print(result.notes)
    print(f"\nidioma: {output.lang} · tentativas: {result.attempts}")
    for path in output.files:
        print(path)
    if result.problems:
        print("\nATENÇÃO: a conferência achou diferenças em relação ao currículo base:", file=sys.stderr)
        for problem in result.problems:
            print(f"  - {problem}", file=sys.stderr)
        print("Revise e corrija o .md antes de usar (ou rode de novo).", file=sys.stderr)
        if args.notion:
            md = next((f for f in output.files if f.suffix == ".md"), None)
            print(
                "Não anexei no Notion. Depois de corrigir: "
                f"busca-vagas cv {args.vaga} --notion --attach {md}",
                file=sys.stderr,
            )
        return EXIT_PARTIAL
    print("conferência ok: nenhum fato fora do currículo base. Revise antes de enviar.")
    return _publish(tailor, posting, output.files) if args.notion else EXIT_OK


def _publish(tailor, posting, files: list[Path]) -> int:
    from busca_vagas.application.ports.resume import PublishError

    try:
        where = tailor.publish(posting, files)
    except PublishError as e:
        print(f"erro ao anexar no Notion: {e}", file=sys.stderr)
        return EXIT_PARTIAL
    print(f"anexado no Notion: {where}" if where else "anexado no Notion")
    return EXIT_OK


def _known_label(row: dict) -> str:
    known = {True: "sim", False: "não", None: "?"}[row.get("known")]
    source = {"ia": " (ia)", "voce": " (você)"}.get(row.get("known_source") or "", "")
    return known + source


def _alert(args: argparse.Namespace, config, issue: Issue) -> None:
    """Com --notify, tenta avisar o erro grave. Nunca deixa o alerta derrubar a saída."""
    if not args.notify:
        return
    from busca_vagas.bootstrap import build_failure_alert

    try:
        alerter = build_failure_alert(config, args.config)
        if alerter is None:
            print("aviso: nenhum notificador disponível para avisar o erro", file=sys.stderr)
        elif alerter.alert(issue):
            print("erro avisado pelos notificadores", file=sys.stderr)
    except Exception as e:  # o alerta é best-effort
        print(f"aviso: falha ao avisar o erro: {type(e).__name__}: {e}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
