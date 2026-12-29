"""Pipeline de um lead (T5): coleta -> extração -> percepção -> regras -> status.

API pública:
    ctx = carregar_contexto()                       # pesos, fatores e categorias (planilha ou padrões)
    r = await processar(resultado, ctx)             # um lead já normalizado (T1)
    rs = await processar_lote(resultados, ctx)      # em paralelo, com timeout por URL
    pos = posicao_fila(resultados, fatores)         # {id: posição} só para o terminal

Regras:
- DUPLICADO e INVALIDA voltam como estão.
- FORA_DO_AR para na coleta. BLOQUEADO segue só com as fontes externas.
- Nada derruba o lote: erro vira texto em status_motivo.
- Linha fora da fila (status fora de config.STATUS_NA_FILA) não recebe squad.
- Modo offline (--recalcular): só cache.csv e o cache da extração
  (saida/cache_llm.csv); sem rede e sem Claude.
"""
from __future__ import annotations

import asyncio
import csv
import importlib
import json
import os
import re
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from raiox import cache, coleta, config, extrator, regras
from raiox.modelos import CRITERIOS, Pagina, Resultado, SinaisCodigo, SinaisLLM

ETAPAS = ("coletando", "extraindo", "pontuando", "concluído")
GRACA_COLETA = 3.0          # segundos extras para a coleta devolver o parcial após o timeout
MIN_NOTAS_BLOQUEADO = 3     # critérios com nota para um site bloqueado entrar na fila
STATUS_SEM_PROCESSAMENTO = {"DUPLICADO", "INVALIDA"}


# ---------------------------------------------------------------------------
# Contexto (lido uma vez da planilha)
# ---------------------------------------------------------------------------

@dataclass
class Contexto:
    pesos: dict | None = None                   # None -> regras_config.PESOS_PADRAO
    fatores: dict = field(default_factory=lambda: dict(config.FATORES_RISCO_PADRAO))
    categorias: list | None = None              # None -> padrões de prompts/regras_config
    offline: bool = False                       # --recalcular: só caches, sem rede nem Claude
    forcar: bool = False                        # ignora os caches (coleta e extração)
    progresso: Callable[[Resultado, str], None] | None = None
    cliente_llm: Any = None                     # AsyncAnthropic injetável (testes)
    sinais: dict[int, SinaisCodigo] = field(default_factory=dict)  # id -> sinais (para a aba percepcao)
    sem_cache: set[int] = field(default_factory=set)               # ids sem coleta em cache (offline)
    diagnostico: dict[int, dict] = field(default_factory=dict)     # id -> o que cada etapa fez (interface)


def completar_pesos(pesos: dict | None) -> dict | None:
    """Critério sem linha na aba criterios_pesos (ex.: C11) recebe o peso padrão
    de regras_config, em vez de entrar com peso zero nos scores."""
    if not pesos:
        return pesos
    from raiox import regras_config as rc
    completos = dict(pesos)
    for c, p in rc.PESOS_PADRAO.items():
        if c not in completos:
            completos[c] = dict(p) if isinstance(p, dict) else p
    return completos


def carregar_contexto(**kw) -> Contexto:
    """Lê pesos, fatores e categorias da planilha; o que falhar fica no padrão."""
    from raiox import planilha
    fatores = planilha.ler_fatores_risco() or dict(config.FATORES_RISCO_PADRAO)
    return Contexto(pesos=completar_pesos(planilha.ler_pesos()), fatores=fatores,
                    categorias=planilha.ler_categorias_risco(), **kw)


# ---------------------------------------------------------------------------
# Cache da extração (para o --recalcular sem Claude)
# ---------------------------------------------------------------------------

COLUNAS_CACHE_LLM = ["dominio", "data", "sinais_json", "descartes_json"]
_lock_llm = threading.RLock()


def arquivo_cache_llm() -> Path:
    return Path(config.DIR_SAIDA) / "cache_llm.csv"


def _ler_cache_llm_tudo() -> dict[str, dict[str, str]]:
    caminho = arquivo_cache_llm()
    if not caminho.exists():
        return {}
    with open(caminho, encoding="utf-8", newline="") as f:
        return {l["dominio"]: l for l in csv.DictReader(f) if l.get("dominio")}


def sinais_de_json(texto: str) -> SinaisLLM:
    """SinaisLLM do JSON, aceitando segmento_prova nula (a trava da T4 pode zerá-la)."""
    dados = json.loads(texto)
    sem_prova = dados.get("segmento_prova") is None
    if sem_prova:
        dados["segmento_prova"] = {"trecho": "", "url": ""}
    sl = SinaisLLM.model_validate(dados)
    if sem_prova:
        sl.segmento_prova = None  # mesmo comportamento da trava (atribuição sem validação)
    return sl


def ler_cache_llm(dominio: str) -> tuple[SinaisLLM, list[str]] | None:
    with _lock_llm:
        try:
            linha = _ler_cache_llm_tudo().get(dominio.strip().lower())
        except (OSError, csv.Error, UnicodeDecodeError):
            return None
    if not linha:
        return None
    try:
        return sinais_de_json(linha["sinais_json"]), json.loads(linha["descartes_json"] or "[]")
    except (ValueError, TypeError):
        return None


def gravar_cache_llm(dominio: str, sl: SinaisLLM, descartes: list[str]) -> None:
    linha = {"dominio": dominio.strip().lower(),
             "data": datetime.now().isoformat(timespec="seconds"),
             "sinais_json": sl.model_dump_json(warnings=False),
             "descartes_json": json.dumps(descartes, ensure_ascii=False)}
    with _lock_llm:
        try:
            tudo = _ler_cache_llm_tudo()
        except (OSError, csv.Error, UnicodeDecodeError):
            tudo = {}
        tudo[linha["dominio"]] = linha
        destino = arquivo_cache_llm()
        destino.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".cache_llm-", suffix=".csv", dir=destino.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=COLUNAS_CACHE_LLM)
                w.writeheader()
                for d in sorted(tudo):
                    w.writerow({c: tudo[d].get(c, "") for c in COLUNAS_CACHE_LLM})
            os.replace(tmp, destino)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


# ---------------------------------------------------------------------------
# Percepção (T6, opcional)
# ---------------------------------------------------------------------------

def _modulo_percepcao():
    """raiox.percepcao, ou None se não existir ou não importar."""
    try:
        return importlib.import_module("raiox.percepcao")
    except Exception:  # noqa: BLE001
        return None


def _percepcao(sc: SinaisCodigo) -> tuple[int | None, str, list[str], str]:
    """-> (C11, evidência do C11, alertas suspeitos, motivo da falha). Nunca levanta."""
    mod = _modulo_percepcao()
    if mod is None:
        return None, "", [], ""
    nota, evidencia, alertas, motivo = None, "", [], ""
    try:
        try:
            nota, detalhes = mod.c11(sc.avaliacoes, reputacao=sc.reputacao)
        except TypeError:
            nota, detalhes = mod.c11(sc.avaliacoes)
        evidencia = (detalhes or {}).get("evidencia", "") if isinstance(detalhes, dict) else ""
        nota = None if nota is None else int(nota)
    except Exception as e:  # noqa: BLE001
        nota, motivo = None, f"C11 falhou: {type(e).__name__}: {str(e)[:100]}"
    try:
        try:
            alertas = list(mod.sinais_suspeitos(sc.avaliacoes, sc.reputacao))
        except TypeError:
            alertas = list(mod.sinais_suspeitos(sc.avaliacoes))
    except Exception as e:  # noqa: BLE001
        alertas = []
        motivo = "; ".join(x for x in (motivo, f"sinais suspeitos falharam: {type(e).__name__}") if x)
    return nota, evidencia, alertas, motivo


# ---------------------------------------------------------------------------
# Estado de um lead (para o timeout devolver o parcial)
# ---------------------------------------------------------------------------

@dataclass
class _Estado:
    resultado: Resultado
    etapa: str = ""
    sc: SinaisCodigo | None = None
    paginas: list[Pagina] = field(default_factory=list)
    status_coleta: str | None = None
    motivo_coleta: str = ""
    do_cache: bool = False
    sl: SinaisLLM | None = None
    descartes: list[str] = field(default_factory=list)
    motivo_llm: str = ""
    t_coleta: asyncio.Future | None = None
    timeout: bool = False
    erro: str = ""
    parar: bool = False                         # FORA_DO_AR, sem cache no offline, sem processamento


def _avisar(ctx: Contexto, est: _Estado, etapa: str) -> None:
    est.etapa = etapa
    if ctx.progresso is not None:
        try:
            ctx.progresso(est.resultado, etapa)
        except Exception:  # noqa: BLE001
            pass


async def _executar(est: _Estado, ctx: Contexto) -> None:
    """Coleta e extração. Grava tudo em `est` à medida que avança."""
    r = est.resultado
    if r.status in STATUS_SEM_PROCESSAMENTO:
        est.parar = True
        return

    if r.status == "REDE_SOCIAL":
        # Perfil social: sem domínio para coletar; as regras tratam o caso.
        est.sc = SinaisCodigo(dominio=r.dominio or "")
        est.status_coleta = "REDE_SOCIAL"
        return

    dominio = (r.dominio or "").strip().lower()
    _avisar(ctx, est, "coletando")
    em_cache = None if ctx.forcar else cache.ler(dominio)
    if em_cache is not None:
        est.do_cache = True
        sc, paginas, status, motivo = em_cache
    elif ctx.offline:
        ctx.sem_cache.add(r.id)
        est.parar = True
        return
    else:
        est.t_coleta = asyncio.ensure_future(
            coleta.coletar(dominio, r.url_limpa or f"https://{dominio}", forcar=ctx.forcar))
        # coletar grava o cache.csv; o shield deixa o timeout esperar o parcial (GRACA_COLETA)
        sc, paginas, status, motivo = await asyncio.wait_for(asyncio.shield(est.t_coleta),
                                                             config.TIMEOUT_URL)
    est.sc, est.paginas, est.status_coleta, est.motivo_coleta = sc, paginas, status, motivo or ""
    ctx.sinais[r.id] = sc

    if status == "FORA_DO_AR":
        est.parar = True
        return

    if not paginas:
        return
    _avisar(ctx, est, "extraindo")
    if ctx.offline or (est.do_cache and not ctx.forcar):
        guardado = ler_cache_llm(dominio)
        if guardado is not None:
            est.sl, est.descartes = guardado
            return
        if ctx.offline:
            est.motivo_llm = "Extração não refeita (--recalcular sem Claude e sem extração em cache)"
            return
    sl, descartes, motivo = await asyncio.wait_for(
        extrator.extrair(dominio, paginas, sc.plataforma, ctx.categorias, cliente=ctx.cliente_llm),
        config.TIMEOUT_EXTRACAO)
    est.sl, est.descartes, est.motivo_llm = sl, list(descartes or []), motivo or ""
    if sl is not None:
        try:
            gravar_cache_llm(dominio, sl, est.descartes)
        except Exception:  # noqa: BLE001  (cache é conveniência; não derruba)
            pass


def _fontes_externas(sc: SinaisCodigo) -> list[str]:
    nomes = []
    if sc.cnpj is not None and sc.cnpj.situacao:
        nomes.append("BrasilAPI")
    if sc.idade_dominio_anos is not None:
        nomes.append("RDAP")
    if sc.tranco_rank is not None:
        nomes.append("Tranco")
    if sc.idade_site_anos is not None:
        nomes.append("Wayback Machine")
    if sc.reputacao.consultado:
        nomes.append("Reclame Aqui")
    return nomes


def _lista_br(itens: list[str]) -> str:
    return itens[0] if len(itens) == 1 else ", ".join(itens[:-1]) + " e " + itens[-1]


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{round(x * 100)}%"


def _juntar(*partes: str) -> str:
    return "; ".join(p.strip() for p in partes if p and p.strip())


def _limpar_squad(r: Resultado) -> None:
    r.squad_sugerido = r.squad_secundario = r.confianca_roteamento = None
    r.squads_elegiveis = []
    r.justificativa_squad = ""
    r.fit, r.fit_motivos, r.produtos_fit = {}, {}, ""
    r.pontos_atencao = []


def _finalizar(est: _Estado, ctx: Contexto) -> Resultado:
    """Percepção, regras e status final a partir do que `est` tiver."""
    r = est.resultado.model_copy(deep=True)
    etapa_parada = est.etapa or "coleta"      # antes de virar "pontuando"
    diag = ctx.diagnostico.setdefault(r.id, {})
    diag.update(status_coleta=est.status_coleta, motivo_coleta=est.motivo_coleta, do_cache=est.do_cache,
                n_paginas=len(est.paginas), extraiu=est.sl is not None, motivo_llm=est.motivo_llm,
                descartes=list(est.descartes), timeout=est.timeout,
                etapa_timeout=etapa_parada if est.timeout else None, erro=est.erro)
    if r.status in STATUS_SEM_PROCESSAMENTO:
        return r
    if r.id in ctx.sem_cache:
        r.status_motivo = _juntar(r.status_motivo, "Sem coleta no cache.csv (rode sem --recalcular)")
        return r

    if est.sc is None:  # nada coletado (timeout ou erro antes da coleta devolver)
        r.status = "FORA_DO_AR"
        r.status_motivo = (f"Tempo total de {config.TIMEOUT_URL} s esgotado sem resposta da coleta"
                           if est.timeout else f"Coleta não concluída: {est.erro or 'erro desconhecido'}")
        _limpar_squad(r)
        return r

    sc = est.sc
    if est.status_coleta == "FORA_DO_AR":
        r.status, r.status_motivo = "FORA_DO_AR", est.motivo_coleta or "Site fora do ar"
        r.plataforma = sc.plataforma
        _limpar_squad(r)
        return r

    _avisar(ctx, est, "pontuando")
    rede_social = r.status == "REDE_SOCIAL"
    bloqueou = est.status_coleta == "BLOQUEADO"
    r.status = "REDE_SOCIAL" if rede_social else ("OK_PARCIAL" if bloqueou else "OK")

    c11, ev_c11, suspeitos, motivo_c11 = _percepcao(sc)
    diag.update(c11=c11, c11_evidencia=ev_c11, suspeitos=list(suspeitos), motivo_c11=motivo_c11)
    r = regras.avaliar(r, sc, est.sl, c11, ctx.pesos, ctx.categorias)
    if c11 is not None and ev_c11 and "C11" in r.notas:
        r.notas["C11"].evidencia = ev_c11
        r.evidencias = [ev_c11 if e.startswith("C11:") else e for e in r.evidencias]
    if suspeitos:
        r.alertas_risco += [a for a in suspeitos if a not in r.alertas_risco]
        if r.nivel_risco_auto in (None, "OK"):
            r.nivel_risco_auto = "ATENCAO"
    r.evidencias += [f"descartado: {d}" for d in est.descartes]

    n_notas = sum(1 for c in CRITERIOS if r.notas.get(c) and r.notas[c].valor is not None)
    cob = r.cobertura
    cob_txt = f"cobertura {_pct(cob)} ({n_notas} de {len(CRITERIOS)} critérios)"
    estourou = est.timeout or "esgotado" in est.motivo_coleta
    extra = _juntar(est.motivo_llm, motivo_c11, est.erro)
    limite = config.TIMEOUT_EXTRACAO if etapa_parada == "extraindo" else config.TIMEOUT_URL
    timeout_txt = (f"Tempo de {limite} s esgotado na etapa {etapa_parada}; "
                   f"avaliado com os dados parciais") if est.timeout else ""

    if rede_social:
        r.status_motivo = _juntar(r.status_motivo, "perfil não coletado automaticamente", timeout_txt,
                                  extra, cob_txt)
    elif bloqueou:
        m = re.search(r"\b(40[13]|429|5\d\d)\b", est.motivo_coleta)
        quem = f"Site bloqueou o robô ({m.group(1)})" if m else "Site bloqueou o robô"
        fontes = _fontes_externas(sc)
        so = (f"avaliado só com {_lista_br(fontes)}" if fontes
              else "nenhuma fonte externa respondeu")
        if n_notas >= MIN_NOTAS_BLOQUEADO:
            r.status = "OK_PARCIAL"
            r.status_motivo = _juntar(f"{quem}; {so}", timeout_txt, cob_txt)
        else:
            r.status = "BLOQUEADO"
            r.status_motivo = _juntar(f"{quem}; {so}; só {n_notas} critério(s) com nota "
                                      f"(mínimo {MIN_NOTAS_BLOQUEADO})", timeout_txt)
    elif estourou:
        r.status = "OK_PARCIAL"
        r.status_motivo = _juntar(timeout_txt, est.motivo_coleta, extra, cob_txt)
    elif cob is None or cob < config.COBERTURA_MINIMA:
        r.status = "OK_PARCIAL"
        r.status_motivo = _juntar(f"{cob_txt[0].upper()}{cob_txt[1:]} abaixo de "
                                  f"{round(config.COBERTURA_MINIMA * 100)}%", est.motivo_coleta, extra)
    else:
        r.status = "OK"
        r.status_motivo = _juntar(est.motivo_coleta, extra, cob_txt)

    if r.status not in config.STATUS_NA_FILA:
        _limpar_squad(r)
    _avisar(ctx, est, "concluído")
    return r


def _falha(est: _Estado, e: BaseException) -> Resultado:
    r = est.resultado.model_copy(deep=True)
    r.status_motivo = _juntar(r.status_motivo, f"Erro inesperado no pipeline: {type(e).__name__}: "
                                               f"{str(e)[:150]}")
    _limpar_squad(r)
    return r


# ---------------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------------

async def processar(resultado: Resultado, contexto: Contexto | None = None) -> Resultado:
    """Processa um lead já normalizado, com os mesmos limites do lote. Nunca levanta."""
    return await _processar_com_limite(resultado, contexto or Contexto())


def limite_total() -> float:
    """Teto de um lead: coleta (TIMEOUT_URL) + extração (TIMEOUT_EXTRACAO) + a graça da coleta.
    Cada etapa tem o próprio limite em _executar; este é só a rede de segurança."""
    return config.TIMEOUT_URL + config.TIMEOUT_EXTRACAO + GRACA_COLETA


async def _processar_com_limite(resultado: Resultado, ctx: Contexto) -> Resultado:
    est = _Estado(resultado=resultado)
    try:
        await asyncio.wait_for(_executar(est, ctx), limite_total())
    except (asyncio.TimeoutError, TimeoutError):
        est.timeout = True
        if est.sc is None and est.t_coleta is not None:
            # a coleta tem o próprio limite e devolve o parcial; espera um pouco por ele
            try:
                sc, paginas, status, motivo = await asyncio.wait_for(asyncio.shield(est.t_coleta),
                                                                     GRACA_COLETA)
                est.sc, est.paginas, est.status_coleta, est.motivo_coleta = sc, paginas, status, motivo or ""
                ctx.sinais[resultado.id] = sc
            except BaseException:  # noqa: BLE001
                est.t_coleta.cancel()
    except Exception as e:  # noqa: BLE001
        est.erro = f"{type(e).__name__}: {str(e)[:150]}"
    try:
        return _finalizar(est, ctx)
    except Exception as e:  # noqa: BLE001
        return _falha(est, e)


async def processar_lote(resultados: list[Resultado], contexto: Contexto | None = None) -> list[Resultado]:
    """Processa todos em paralelo (até config.CONCORRENCIA), com config.TIMEOUT_URL na coleta e
    config.TIMEOUT_EXTRACAO na extração, por URL.
    Timeout -> OK_PARCIAL com o que já tem. Nada derruba o lote. Mantém a ordem."""
    ctx = contexto or Contexto()
    semaforo = asyncio.Semaphore(config.CONCORRENCIA)

    async def um(r: Resultado) -> Resultado:
        if r.status in STATUS_SEM_PROCESSAMENTO:
            return r.model_copy(deep=True)
        async with semaforo:
            try:
                return await _processar_com_limite(r, ctx)
            except BaseException as e:  # noqa: BLE001  (inclui cancelamentos internos)
                if isinstance(e, (KeyboardInterrupt, SystemExit)):
                    raise
                return _falha(_Estado(resultado=r), e)

    return list(await asyncio.gather(*(um(r) for r in resultados)))


def score_fila(r: Resultado, fatores: dict | None = None) -> float | None:
    """score_potencial x fator(nivel_risco_auto), só para status na fila (mesma conta da planilha)."""
    if r.status not in config.STATUS_NA_FILA or r.score_potencial is None:
        return None
    fatores = fatores or config.FATORES_RISCO_PADRAO
    return float(r.score_potencial) * float(fatores.get(r.nivel_risco_auto or "", 1.0))


def posicao_fila(resultados: list[Resultado], fatores: dict | None = None) -> dict[int, int]:
    """{id: posição}. 1 = maior score_fila; empate: maior cobertura, depois menor id."""
    na_fila = [(score_fila(r, fatores), r) for r in resultados]
    na_fila = [(s, r) for s, r in na_fila if s is not None]
    na_fila.sort(key=lambda x: (-x[0], -(x[1].cobertura or 0.0), x[1].id))
    return {r.id: i for i, (_, r) in enumerate(na_fila, start=1)}


# ---------------------------------------------------------------------------
# Abas auxiliares
# ---------------------------------------------------------------------------

COLUNAS_FIT = ["id", "dominio", "produto", "score_fit", "sinais_que_pesaram"]


def linhas_fit(resultados: list[Resultado]) -> list[list]:
    """Aba fit_portfolio: uma linha por lead (na fila) e produto."""
    linhas = []
    for r in sorted(resultados, key=lambda x: x.id):
        if r.status not in config.STATUS_NA_FILA:
            continue
        for produto, pontos in r.fit.items():
            linhas.append([r.id, r.dominio or "", produto, pontos, r.fit_motivos.get(produto, "")])
    return linhas


async def linhas_percepcao(resultados: list[Resultado], ctx: Contexto,
                           usar_llm: bool | None = None) -> tuple[list[str], list[list]] | None:
    """Aba percepcao (T6) para os leads na fila com sinais coletados; None se a T6 não existir."""
    mod = _modulo_percepcao()
    if mod is None or not hasattr(mod, "retrato"):
        return None
    colunas = list(getattr(mod, "COLUNAS_PERCEPCAO", []))
    semaforo = asyncio.Semaphore(config.CONCORRENCIA)

    async def um(r: Resultado):
        sc = ctx.sinais.get(r.id)
        if sc is None:
            return None
        async with semaforo:
            try:
                return await mod.retrato(r.id, r.dominio or "", sc.avaliacoes,
                                         reputacao=sc.reputacao, usar_llm=usar_llm)
            except Exception:  # noqa: BLE001
                return None

    alvos = [r for r in sorted(resultados, key=lambda x: x.id) if r.status in config.STATUS_NA_FILA]
    dicts = [d for d in await asyncio.gather(*(um(r) for r in alvos)) if isinstance(d, dict)]
    if not dicts:
        return None
    if not colunas:
        colunas = list(dicts[0].keys())
    return colunas, [[d.get(c, "") for c in colunas] for d in dicts]
