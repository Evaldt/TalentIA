"""Raio-X 360 pela linha de comando (T5).

    python -m raiox "https://loja.com.br"     # um lead: cartão no terminal + linha na aba lead
    python -m raiox --lote                    # aba urls inteira, em paralelo; grava lead numa chamada
    python -m raiox --recalcular              # reaplica normalização e regras a partir do cache.csv
    --sem-planilha                            # grava só saida/raiox.csv (combina com os outros)
    --csv dados/urls.csv                      # lê as URLs de um CSV id,url_bruta (plano B)
    --forcar                                  # ignora os caches (coleta e extração)

Planilha indisponível em qualquer ponto: grava saida/raiox.csv e avisa em amarelo.
Só as colunas de config.ZONA_CODIGO são gravadas.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import sys
import time
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from raiox import config, normalizar, pipeline, planilha
from raiox.modelos import CRITERIOS, NOMES_COLUNA_CRITERIO, Resultado

console = Console()


# ---------------------------------------------------------------------------
# Gravação
# ---------------------------------------------------------------------------

def caminho_csv() -> Path:
    return Path(config.DIR_SAIDA) / "raiox.csv"


def linha_zona(r: Resultado) -> dict:
    """Só as colunas da zona do código (nunca revisão manual nem fórmulas)."""
    ln = r.para_linha()
    return {c: ln.get(c, "") for c in config.ZONA_CODIGO if c not in planilha.COLUNAS_PROIBIDAS}


def gravar_csv(resultados: list[Resultado], caminho: Path | None = None) -> Path:
    """Grava (mesclando pelo id com o que já houver) saida/raiox.csv com as colunas da zona do código."""
    caminho = caminho or caminho_csv()
    caminho.parent.mkdir(parents=True, exist_ok=True)
    linhas: dict[int, dict] = {}
    if caminho.exists():
        try:
            with open(caminho, encoding="utf-8-sig", newline="") as f:
                for ln in csv.DictReader(f):
                    try:
                        linhas[int(ln["id"])] = ln
                    except (KeyError, TypeError, ValueError):
                        continue
        except (OSError, csv.Error):
            linhas = {}
    for r in resultados:
        linhas[r.id] = linha_zona(r)
    with open(caminho, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=config.ZONA_CODIGO, extrasaction="ignore")
        w.writeheader()
        for i in sorted(linhas):
            w.writerow({c: linhas[i].get(c, "") for c in config.ZONA_CODIGO})
    return caminho


def _gravar_csv_aux(nome: str, cabecalho: list[str], linhas: list[list]) -> Path:
    caminho = Path(config.DIR_SAIDA) / f"{nome}.csv"
    caminho.parent.mkdir(parents=True, exist_ok=True)
    with open(caminho, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cabecalho)
        w.writerows(linhas)
    return caminho


def _aviso(msg: str) -> None:
    console.print(f"[yellow]{msg}[/yellow]")


def gravar(resultados: list[Resultado], sem_planilha: bool,
           abas: list[tuple[str, list[str], list[list]]] | None = None,
           novas_urls: list[tuple[int, str]] | None = None) -> str:
    """Grava a aba lead numa única chamada (e as abas extras). Plano B: saida/raiox.csv.
    `novas_urls` [(id, url_bruta)] entram também na aba urls (URL avulsa)."""
    abas = abas or []
    if not sem_planilha:
        try:
            planilha.gravar_lead([linha_zona(r) for r in resultados], novas_urls=novas_urls)
            for nome, cab, linhas in abas:
                planilha.gravar_aba(nome, cab, linhas)
            return f"planilha {config.PLANILHA} (aba lead{''.join(', ' + a[0] for a in abas)})"
        except planilha.PlanilhaIndisponivel as e:
            _aviso(f"Planilha indisponível ({e}). Gravando em {caminho_csv()} (nada se perdeu).")
    destino = gravar_csv(resultados)
    for nome, cab, linhas in abas:
        _gravar_csv_aux(nome, cab, linhas)
    return str(destino)


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------

def _num(x: Any) -> float | None:
    try:
        return None if x in (None, "") else float(str(x).replace(",", "."))
    except ValueError:
        return None


def resultado_da_linha(i: int, d: dict) -> Resultado:
    """Linha já existente (aba lead ou CSV) -> Resultado mínimo para a fila e a normalização."""
    def t(c):
        v = d.get(c)
        return None if v in (None, "") else str(v)
    return Resultado(id=int(i), url_bruta=t("url_bruta") or "", dominio=t("dominio"), status=t("status"),
                     score_potencial=_num(d.get("score_potencial")), cobertura=_num(d.get("cobertura")),
                     nivel_risco_auto=t("nivel_risco_auto"))


def ler_existentes(sem_planilha: bool) -> tuple[dict[int, dict], bool]:
    """-> (linhas já existentes por id, planilha disponível).

    Com --sem-planilha a planilha ainda é lida (só leitura) para os ids e os
    domínios não colidirem; as linhas de saida/raiox.csv completam/substituem."""
    linhas: dict[int, dict] = {}
    planilha_ok = False
    try:
        linhas = planilha.ler_lead()
        planilha_ok = True
    except planilha.PlanilhaIndisponivel as e:
        if not sem_planilha:
            _aviso(f"Planilha indisponível ({e}); usando {caminho_csv()} como base.")
    if (sem_planilha or not planilha_ok) and caminho_csv().exists():
        with open(caminho_csv(), encoding="utf-8-sig", newline="") as f:
            for ln in csv.DictReader(f):
                try:
                    linhas[int(ln["id"])] = ln
                except (KeyError, TypeError, ValueError):
                    continue
    return linhas, planilha_ok and not sem_planilha


def ler_entradas(arquivo_csv: str | None) -> list[tuple[int, str]]:
    if arquivo_csv:
        return normalizar.ler_csv(arquivo_csv)
    try:
        return planilha.ler_urls()
    except planilha.PlanilhaIndisponivel as e:
        _aviso(f"Planilha indisponível ({e}); lendo as URLs de {config.URLS_CSV}.")
        return normalizar.ler_csv(config.URLS_CSV)


def contexto(sem_planilha: bool, **kw) -> pipeline.Contexto:
    """Pesos, fatores e categorias da planilha (padrões se não der para ler)."""
    try:
        return pipeline.carregar_contexto(**kw)
    except Exception as e:  # noqa: BLE001
        _aviso(f"Não li pesos/fatores/categorias da planilha ({e}); usando os padrões.")
        return pipeline.Contexto(**kw)


# ---------------------------------------------------------------------------
# Saída no terminal
# ---------------------------------------------------------------------------

COR_STATUS = {"OK": "green", "OK_PARCIAL": "yellow", "REDE_SOCIAL": "cyan", "DUPLICADO": "magenta",
              "FORA_DO_AR": "red", "BLOQUEADO": "red", "INVALIDA": "red"}


def _fmt(x: Any, casas: int = 2) -> str:
    if x is None or x == "":
        return "-"
    if isinstance(x, float):
        return f"{x:.{casas}f}".replace(".", ",")
    return str(x)


def cartao(r: Resultado, posicao: int | None = None, total_fila: int | None = None) -> None:
    cor = COR_STATUS.get(r.status or "", "white")
    cab = Table.grid(padding=(0, 2))
    cab.add_column(style="bold")
    cab.add_column()
    cab.add_row("Status", f"[{cor}]{r.status or '-'}[/{cor}]  {r.status_motivo}")
    if r.duplicado_de:
        cab.add_row("Duplicado de", f"id {r.duplicado_de}")
    cab.add_row("URL", f"{r.url_limpa or r.url_bruta}  (domínio {r.dominio or '-'}, {r.tipo_url or '-'})")
    cab.add_row("Segmento", f"{r.segmento or '-'} · {r.fisico_ou_digital or '-'}")
    cab.add_row("Plataforma", r.plataforma or "-")
    cab.add_row("CNPJ", r.cnpj or "-")
    console.print(Panel(cab, title=f"Raio-X 360 · id {r.id}", border_style=cor))

    if r.notas:
        t = Table(title="Critérios", show_lines=False)
        t.add_column("Critério")
        t.add_column("Nota", justify="center")
        t.add_column("Evidência", overflow="fold")
        for c in CRITERIOS:
            n = r.notas.get(c)
            valor = "[dim]vazio[/dim]" if n is None or n.valor is None else str(n.valor)
            t.add_row(NOMES_COLUNA_CRITERIO[c], valor, n.evidencia if n else "")
        console.print(t)

    g = Table.grid(padding=(0, 2))
    g.add_column(style="bold")
    g.add_column(overflow="fold")
    g.add_row("Scores", f"potencial {_fmt(r.score_potencial)} · enterprise {_fmt(r.score_enterprise)} · "
                        f"growth {_fmt(r.score_growth)} · digital {_fmt(r.score_digital)}")
    g.add_row("Cobertura", _fmt(r.cobertura))
    g.add_row("Risco", r.nivel_risco_auto or "-")
    for a in r.alertas_risco:
        g.add_row("", f"[yellow]{a}[/yellow]")
    g.add_row("Squad sugerido", f"[bold]{r.squad_sugerido or '-'}[/bold]"
                                f"  (secundário {r.squad_secundario or '-'}, confiança {r.confianca_roteamento or '-'})")
    if r.squads_elegiveis:
        g.add_row("Elegíveis", ", ".join(r.squads_elegiveis))
    if r.justificativa_squad:
        g.add_row("Justificativa", r.justificativa_squad)
    for p in r.pontos_atencao:
        g.add_row("Atenção", p)
    for i, p in enumerate([x for x in r.produtos_fit.split(" · ") if x][:3], start=1):
        g.add_row(f"Produto {i}", p)
    if posicao is not None:
        g.add_row("Fila", f"posição {posicao} de {total_fila} (estimativa; a planilha calcula a oficial)")
    elif r.status:
        g.add_row("Fila", "fora da fila" if r.status not in config.STATUS_NA_FILA else "sem score")
    descartes = [e for e in r.evidencias if e.startswith("descartado: ")]
    for d in descartes:
        g.add_row("Trava", f"[dim]{d}[/dim]")
    console.print(g)


def resumo(resultados: list[Resultado], fatores: dict, segundos: float) -> None:
    from collections import Counter
    pos = pipeline.posicao_fila(resultados, fatores)
    t = Table(title=f"Raio-X 360 · {len(resultados)} leads em {segundos:.1f} s")
    for c in ("id", "domínio", "status", "C", "cob.", "potencial", "risco", "squad", "fila", "motivo"):
        t.add_column(c, overflow="fold")
    for r in sorted(resultados, key=lambda x: x.id):
        n = sum(1 for c in CRITERIOS if r.notas.get(c) and r.notas[c].valor is not None)
        cor = COR_STATUS.get(r.status or "", "white")
        t.add_row(str(r.id), r.dominio or "-", f"[{cor}]{r.status or '-'}[/{cor}]", str(n), _fmt(r.cobertura),
                  _fmt(r.score_potencial), r.nivel_risco_auto or "-", r.squad_sugerido or "-",
                  str(pos.get(r.id, "")), (r.status_motivo or "")[:80])
    console.print(t)
    console.print(dict(Counter(r.status or "(sem status)" for r in resultados)))
    console.print(dict(Counter(r.squad_sugerido for r in resultados if r.squad_sugerido)))


def _progresso(r: Resultado, etapa: str) -> None:
    console.print(f"[dim]{r.id:>4}[/dim] {(r.dominio or r.url_bruta)[:40]:<40} {etapa}", highlight=False)


# ---------------------------------------------------------------------------
# Comandos
# ---------------------------------------------------------------------------

async def cmd_url(url: str, sem_planilha: bool, forcar: bool) -> int:
    ctx = contexto(sem_planilha, forcar=forcar, progresso=_progresso)
    existentes, planilha_ok = ler_existentes(sem_planilha)
    novo_id = (max(existentes) if existentes else 0) + 1
    if planilha_ok:
        try:
            novo_id = max(novo_id, planilha.proximo_id(),
                          max((i for i, _ in planilha.ler_urls()), default=0) + 1)
        except planilha.PlanilhaIndisponivel:
            pass

    entradas = [(i, str(d.get("url_bruta") or "")) for i, d in existentes.items()] + [(novo_id, url)]
    r = next(x for x in normalizar.normalizar_lote(entradas) if x.id == novo_id)
    inicio = time.monotonic()
    r = (await pipeline.processar_lote([r], ctx))[0]
    segundos = time.monotonic() - inicio

    outros = [resultado_da_linha(i, d) for i, d in existentes.items() if i != novo_id]
    pos = pipeline.posicao_fila(outros + [r], ctx.fatores)
    cartao(r, pos.get(r.id), len(pos))
    destino = gravar([r], sem_planilha or not planilha_ok, novas_urls=[(r.id, r.url_bruta)])
    console.print(f"[green]Linha id {r.id} gravada em {destino}[/green] ({segundos:.1f} s)")
    return 0


async def cmd_lote(sem_planilha: bool, arquivo_csv: str | None, forcar: bool) -> int:
    inicio = time.monotonic()
    ctx = contexto(sem_planilha, forcar=forcar, progresso=_progresso)
    resultados = normalizar.normalizar_lote(ler_entradas(arquivo_csv))
    console.print(f"{len(resultados)} URLs normalizadas; processando até {config.CONCORRENCIA} "
                  f"em paralelo (limite de {config.TIMEOUT_URL} s na coleta e {config.TIMEOUT_EXTRACAO} s na extração por URL)...")
    resultados = await pipeline.processar_lote(resultados, ctx)
    abas = [("fit_portfolio", pipeline.COLUNAS_FIT, pipeline.linhas_fit(resultados))]
    perc = await pipeline.linhas_percepcao(resultados, ctx)
    if perc is not None:
        abas.append(("percepcao", perc[0], perc[1]))
    segundos = time.monotonic() - inicio
    resumo(resultados, ctx.fatores, segundos)
    destino = gravar(resultados, sem_planilha, abas)
    console.print(f"[green]{len(resultados)} linhas gravadas em {destino}[/green] "
                  f"(tempo total {time.monotonic() - inicio:.1f} s)")
    return 0


async def cmd_recalcular(sem_planilha: bool, arquivo_csv: str | None) -> int:
    inicio = time.monotonic()
    ctx = contexto(sem_planilha, offline=True)
    resultados = await pipeline.processar_lote(normalizar.normalizar_lote(ler_entradas(arquivo_csv)), ctx)
    # sem cache = nunca coletado: não sobrescreve a linha (exceto DUPLICADO/INVALIDA, que não dependem da coleta)
    gravaveis = [r for r in resultados if r.id not in ctx.sem_cache]
    if ctx.sem_cache:
        _aviso(f"{len(ctx.sem_cache)} lead(s) sem coleta no cache.csv ficaram de fora: "
               f"ids {sorted(ctx.sem_cache)[:20]}{'...' if len(ctx.sem_cache) > 20 else ''}")
    abas = [("fit_portfolio", pipeline.COLUNAS_FIT, pipeline.linhas_fit(gravaveis))]
    resumo(gravaveis, ctx.fatores, time.monotonic() - inicio)
    destino = gravar(gravaveis, sem_planilha, abas)
    console.print(f"[green]{len(gravaveis)} linhas recalculadas e gravadas em {destino}[/green] "
                  f"(tempo total {time.monotonic() - inicio:.1f} s, sem rede nem Claude)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m raiox", description="Raio-X 360 de leads (Appmax)")
    ap.add_argument("url", nargs="?", help="URL, domínio, @handle ou e-mail de um lead")
    ap.add_argument("--lote", action="store_true", help="processa a aba urls inteira")
    ap.add_argument("--recalcular", action="store_true", help="reaplica as regras a partir do cache.csv")
    ap.add_argument("--sem-planilha", action="store_true", help="grava só saida/raiox.csv")
    ap.add_argument("--csv", help="lê as URLs de um CSV id,url_bruta em vez da aba urls")
    ap.add_argument("--forcar", action="store_true", help="ignora o cache da coleta e da extração")
    args = ap.parse_args(argv)

    modos = sum([bool(args.url), args.lote, args.recalcular])
    if modos != 1:
        ap.error("informe uma URL, --lote ou --recalcular (um de cada vez)")
    if args.url:
        return asyncio.run(cmd_url(args.url, args.sem_planilha, args.forcar))
    if args.lote:
        return asyncio.run(cmd_lote(args.sem_planilha, args.csv, args.forcar))
    return asyncio.run(cmd_recalcular(args.sem_planilha, args.csv))


if __name__ == "__main__":
    sys.exit(main())
