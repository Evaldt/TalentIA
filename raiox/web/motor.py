"""Motor da interface: processa URLs novas (uma ou várias), um lead existente ou o
lote da aba urls com o MESMO pipeline do terminal (raiox.pipeline, T5):
normalização (T1) -> coleta (T2) -> extração com o Claude (T4) -> percepção (T6)
-> regras (T3) -> status final e gravação.

URLs novas:
- são normalizadas contra os leads existentes e as que estão em andamento
  (DUPLICADO se repetir) e recebem ids novos, reservados até a gravação;
- vão para a aba lead (com as fórmulas, listas e cores da planilha estendidas
  até a nova linha) e para a aba urls, para o --lote e o --recalcular as incluírem;
- as abas fit_portfolio e percepcao são mescladas por id (as linhas dos outros
  leads ficam).
Nada derruba o processamento (erro vira status_motivo). Planilha indisponível:
grava saida/raiox.csv, mesclando pelo id.
"""
from __future__ import annotations

import asyncio
import csv
import importlib
import json
import re
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from raiox import cache, config, normalizar, pipeline, planilha
from raiox.modelos import Resultado

ETAPAS = [
    ("normalizando", "Normalização", "T1"),
    ("coletando", "Coleta do site e fontes", "T2"),
    ("extraindo", "Extração com Claude", "T4"),
    ("percepcao", "Percepção (C11)", "T6"),
    ("pontuando", "Regras, risco e squad", "T3"),
    ("gravando", "Gravação", "T5"),
]
MODULOS = {"regras": "T3", "extrator": "T4", "percepcao": "T6", "prompts": "T4", "pipeline": "T5"}
MAX_URLS_POR_ENVIO = 50
TIMEOUT_PERCEPCAO = 90        # aba percepcao (retrato com o Claude) depois do processamento
CSV_SAIDA = config.DIR_SAIDA / "raiox.csv"
TASKS_JSON = config.RAIZ / "tasks" / "tasks.json"

_trava_gravacao = threading.Lock()
_trava_ids = threading.Lock()
_em_andamento: dict[int, str] = {}  # id reservado -> url_bruta, até ser gravado


# ---------------------------------------------------------------------------
# Módulos das tasks (só para mostrar na interface o que está ativo)
# ---------------------------------------------------------------------------

def carregar_modulos() -> dict[str, dict[str, Any]]:
    """{nome: {"task", "ok", "modulo", "erro"}} para regras, extrator, percepcao..."""
    saida = {}
    for nome, task in MODULOS.items():
        info: dict[str, Any] = {"task": task, "ok": False, "modulo": None, "erro": ""}
        caminho = config.RAIZ / "raiox" / f"{nome}.py"
        if not caminho.exists():
            info["erro"] = "arquivo ainda não existe"
        else:
            try:
                info["modulo"] = importlib.import_module(f"raiox.{nome}")
                info["ok"] = True
            except Exception as e:  # noqa: BLE001
                info["erro"] = f"erro ao importar: {type(e).__name__}: {e}"
        saida[nome] = info
    return saida


def contexto(**kw) -> pipeline.Contexto:
    """Pesos, fatores e categorias da planilha (padrões se não der para ler)."""
    try:
        return pipeline.carregar_contexto(**kw)
    except Exception:  # noqa: BLE001
        return pipeline.Contexto(**kw)


# ---------------------------------------------------------------------------
# Entradas: URLs novas, lead existente, lote
# ---------------------------------------------------------------------------

def _parece_endereco(pedaco: str) -> bool:
    return "." in pedaco or "/" in pedaco or pedaco.startswith("@")


def separar_urls(texto: Any) -> list[str]:
    """Texto colado ou lista -> entradas não vazias, na ordem.

    Uma por linha (ou separadas por vírgula ou ponto e vírgula). Uma linha com
    espaços só é quebrada se todos os pedaços parecerem endereços ("a.com b.com");
    senão ela é uma entrada só ("nao eh url" vira uma INVALIDA, não três).
    Repetidas ficam: a normalização marca DUPLICADO. A interface usa a mesma regra."""
    if isinstance(texto, (list, tuple)):
        linhas = [str(x) for x in texto]
    else:
        linhas = re.split(r"[\r\n,;]+", str(texto or ""))
    saida: list[str] = []
    for linha in linhas:
        pedacos = linha.split()
        if len(pedacos) > 1 and all(_parece_endereco(p) for p in pedacos):
            saida.extend(pedacos)
        elif pedacos:
            saida.append(" ".join(pedacos))
    return saida


def _entradas_existentes() -> dict[int, str]:
    """{id: url_bruta} de tudo o que já tem id: aba lead, aba urls e saida/raiox.csv.
    Sem planilha: dados/urls.csv e o CSV de saída."""
    base: dict[int, str] = {}
    try:
        base.update({i: str(u or "") for i, u in planilha.ler_urls()})
    except planilha.PlanilhaIndisponivel:
        base.update(dict(normalizar.ler_csv(config.URLS_CSV)))
    try:
        for i, linha in planilha.ler_lead().items():
            if linha.get("url_bruta"):
                base[i] = str(linha["url_bruta"])
            else:
                base.setdefault(i, "")
    except planilha.PlanilhaIndisponivel:
        pass
    if CSV_SAIDA.exists():
        try:
            with open(CSV_SAIDA, encoding="utf-8-sig", newline="") as f:
                for linha in csv.DictReader(f):
                    if str(linha.get("id", "")).isdigit():
                        base.setdefault(int(linha["id"]), linha.get("url_bruta") or "")
        except (OSError, csv.Error):
            pass
    return base


def normalizar_novas(urls: list[str]) -> list[Resultado]:
    """Normaliza as URLs novas contra as existentes e as em andamento (e entre si),
    reservando ids seguidos. Libere com liberar_ids() depois de gravar."""
    with _trava_ids:
        entradas = _entradas_existentes()
        entradas.update(_em_andamento)
        primeiro = max(entradas, default=0) + 1
        novas = [(primeiro + k, u) for k, u in enumerate(urls)]
        _em_andamento.update(dict(novas))
    todos = normalizar.normalizar_lote(sorted(entradas.items()) + novas)
    ids = {i for i, _ in novas}
    return [r for r in todos if r.id in ids]


def normalizar_nova(url_bruta: str) -> Resultado:
    return normalizar_novas([url_bruta])[0]


def liberar_ids(ids) -> None:
    with _trava_ids:
        for i in ids:
            _em_andamento.pop(i, None)


def liberar_id(id_: int) -> None:
    liberar_ids([id_])


def normalizar_existente(id_: int) -> Resultado:
    entradas = _entradas_existentes()
    if id_ not in entradas:
        raise KeyError(f"id {id_} não está na aba lead nem na aba urls")
    for r in normalizar.normalizar_lote(sorted(entradas.items())):
        if r.id == id_:
            return r
    raise KeyError(f"id {id_} não normalizou")


def entradas_lote() -> list[tuple[int, str]]:
    try:
        return planilha.ler_urls()
    except planilha.PlanilhaIndisponivel:
        return normalizar.ler_csv(config.URLS_CSV)


# ---------------------------------------------------------------------------
# Gravação
# ---------------------------------------------------------------------------

def linha_zona(r: Resultado) -> dict:
    """Só as colunas da zona do código (nunca revisão manual nem fórmulas)."""
    ln = r.para_linha()
    return {c: ln.get(c, "") for c in config.ZONA_CODIGO if c not in planilha.COLUNAS_PROIBIDAS}


async def abas_auxiliares(resultados: list[Resultado], ctx: pipeline.Contexto,
                          log: list[str] | None = None, *, lote: bool = False
                          ) -> list[tuple[str, list[str], list[list]]]:
    """fit_portfolio e, se a T6 responder a tempo, percepcao. Fora do lote, um lead
    que saiu da fila leva a aba percepcao sem linhas para ele (a mescla apaga a antiga)."""
    abas = [("fit_portfolio", pipeline.COLUNAS_FIT, pipeline.linhas_fit(resultados))]
    try:
        perc = await asyncio.wait_for(pipeline.linhas_percepcao(resultados, ctx), TIMEOUT_PERCEPCAO)
        if perc is not None:
            abas.append(("percepcao", perc[0], perc[1]))
        elif not lote:
            colunas = list(getattr(pipeline._modulo_percepcao(), "COLUNAS_PERCEPCAO", []) or [])
            if colunas:
                abas.append(("percepcao", colunas, []))
    except (asyncio.TimeoutError, TimeoutError):
        if log is not None:
            log.append(f"percepcao: retrato passou de {TIMEOUT_PERCEPCAO} s; aba percepcao não atualizada")
    except Exception as e:  # noqa: BLE001
        if log is not None:
            log.append(f"percepcao: {type(e).__name__}: {e}")
    return abas


def gravar(resultados: list[Resultado], destino: str, *, lote: bool = False,
           novas_urls: list[tuple[int, str]] | None = None,
           abas: list[tuple[str, list[str], list[list]]] | None = None) -> str:
    """destino 'planilha' (cai para CSV se falhar) ou 'csv'. -> onde gravou.

    lote=True substitui as abas auxiliares inteiras (como o --lote do terminal);
    senão elas são mescladas pelos ids gravados."""
    linhas = [linha_zona(r) for r in resultados]
    ids = {r.id for r in resultados}
    with _trava_gravacao:
        if destino == "planilha":
            try:
                planilha.gravar_lead(linhas, novas_urls=novas_urls)
                nomes = ["lead"] + (["urls"] if novas_urls else [])
                for nome, cab, linhas_aba in abas or []:
                    if lote:
                        planilha.gravar_aba(nome, cab, linhas_aba)
                    else:
                        planilha.mesclar_aba(nome, cab, linhas_aba, ids)
                    nomes.append(nome)
                return f"planilha {config.PLANILHA.name} (abas {', '.join(nomes)})"
            except planilha.PlanilhaIndisponivel as e:
                return f"{_gravar_csv(linhas)} — planilha indisponível: {e}"
        return _gravar_csv(linhas)


def _gravar_csv(linhas: list[dict]) -> str:
    """Atualiza saida/raiox.csv mesclando pelo id."""
    CSV_SAIDA.parent.mkdir(parents=True, exist_ok=True)
    existentes: dict[str, dict] = {}
    if CSV_SAIDA.exists():
        with open(CSV_SAIDA, encoding="utf-8-sig", newline="") as f:
            existentes = {l["id"]: l for l in csv.DictReader(f) if l.get("id")}
    for l in linhas:
        existentes[str(l["id"])] = l
    tmp = CSV_SAIDA.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=config.ZONA_CODIGO, extrasaction="ignore")
        w.writeheader()
        for k in sorted(existentes, key=lambda x: int(x)):
            w.writerow(existentes[k])
    tmp.replace(CSV_SAIDA)
    nome = CSV_SAIDA.relative_to(config.RAIZ) if CSV_SAIDA.is_relative_to(config.RAIZ) else CSV_SAIDA
    return f"CSV ({nome})"


# ---------------------------------------------------------------------------
# O que mostrar de cada lead
# ---------------------------------------------------------------------------

def _curto(texto: Any, n: int = 140) -> str:
    t = str(texto or "").strip()
    return t if len(t) <= n else t[: n - 1] + "…"


def etapas_do_lead(r: Resultado, diag: dict) -> dict[str, tuple[str, str]]:
    """{etapa: (estado, detalhe)} depois do processamento, a partir do diagnóstico do pipeline."""
    st = r.status or ""
    if st in pipeline.STATUS_SEM_PROCESSAMENTO:
        motivo = f"duplicado do id {r.duplicado_de}" if st == "DUPLICADO" else "URL inválida"
        return {k: ("pulado", motivo) for k in ("coletando", "extraindo", "percepcao", "pontuando")}
    out: dict[str, tuple[str, str]] = {}
    sc = diag.get("status_coleta")
    cache_txt = " (cache)" if diag.get("do_cache") else ""
    if sc == "REDE_SOCIAL":
        out["coletando"] = ("pulado", "perfil de rede social: sem site para coletar")
    elif sc == "OK":
        out["coletando"] = ("ok", f"site coletado{cache_txt} · {diag.get('n_paginas', 0)} página(s)")
    elif sc == "BLOQUEADO":
        out["coletando"] = ("aviso", f"site bloqueou o robô{cache_txt}; seguiu com as fontes externas")
    elif sc == "FORA_DO_AR":
        out["coletando"] = ("erro", _curto(diag.get("motivo_coleta") or "site fora do ar"))
    else:
        out["coletando"] = ("erro", _curto(diag.get("erro") or r.status_motivo or "coleta não concluída"))

    parou = sc in (None, "FORA_DO_AR")
    if diag.get("extraiu"):
        n = len(diag.get("descartes") or [])
        out["extraindo"] = ("ok", "sinais extraídos" + (f" · {n} trecho(s) descartado(s) pela trava" if n else ""))
    elif diag.get("etapa_timeout") == "extraindo":
        out["extraindo"] = ("aviso", f"passou de {config.TIMEOUT_EXTRACAO} s; avaliado sem a extração")
    elif diag.get("motivo_llm"):
        out["extraindo"] = ("aviso", _curto(diag["motivo_llm"]))
    else:
        out["extraindo"] = ("pulado", "site fora do ar" if parou else "nenhuma página para ler")

    if parou:
        out["percepcao"] = ("pulado", "site fora do ar")
        out["pontuando"] = ("pulado", "fora da fila")
        return out
    c11, susp = diag.get("c11"), diag.get("suspeitos") or []
    if diag.get("motivo_c11"):
        out["percepcao"] = ("aviso", _curto(diag["motivo_c11"]))
    else:
        txt = f"C11 = {c11}" if c11 is not None else "C11 vazio (menos de 20 avaliações)"
        out["percepcao"] = ("ok", txt + (f" · {len(susp)} sinal(is) suspeito(s)" if susp else ""))
    if st in config.STATUS_NA_FILA:
        pot = f" · potencial {r.score_potencial:.2f}".replace(".", ",") if r.score_potencial is not None else ""
        out["pontuando"] = ("ok", f"squad {r.squad_sugerido or '-'}{pot}")
    else:
        out["pontuando"] = ("aviso", f"{st}: fora da fila")
    return out


def cartao(r: Resultado, ctx: pipeline.Contexto, segundos: float | None = None) -> dict:
    """Tudo o que a interface mostra de um lead processado."""
    diag = dict(ctx.diagnostico.get(r.id) or {})
    sc = ctx.sinais.get(r.id)
    if sc is None and r.dominio and r.status not in pipeline.STATUS_SEM_PROCESSAMENTO:
        em_cache = cache.ler(r.dominio)
        sc = em_cache[0] if em_cache else None
    return {"linha": r.para_linha(), "notas": {c: n.model_dump() for c, n in r.notas.items()},
            "fit": r.fit, "score_fila": pipeline.score_fila(r, ctx.fatores),
            "sinais": sc.model_dump(mode="json") if sc is not None else None,
            "n_paginas": diag.get("n_paginas", 0), "cache": bool(diag.get("do_cache")),
            "descartes": diag.get("descartes") or [], "diagnostico": diag, "segundos": segundos}


def _resumo_item(r: Resultado) -> dict:
    return {"status": r.status or "", "dominio": r.dominio or r.url_bruta, "squad": r.squad_sugerido,
            "potencial": r.score_potencial, "risco": r.nivel_risco_auto, "cobertura": r.cobertura,
            "duplicado_de": r.duplicado_de, "motivo": _curto(r.status_motivo, 220)}


# ---------------------------------------------------------------------------
# Trabalhos em segundo plano (a interface acompanha por polling)
# ---------------------------------------------------------------------------

@dataclass
class Trabalho:
    tipo: str                    # url | urls | lead | lote
    descricao: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    estado: str = "na_fila"      # na_fila | rodando | concluido | erro
    inicio: float = field(default_factory=time.time)
    fim: float | None = None
    etapas: dict[str, dict] = field(default_factory=dict)
    itens: dict[int, dict] = field(default_factory=dict)      # id -> resumo e etapa atual
    cartoes: dict[int, dict] = field(default_factory=dict)    # id -> cartão completo (urls/lead)
    resultado: dict | None = None
    destino: str = ""
    erro: str = ""
    log: list[str] = field(default_factory=list)

    def __post_init__(self):
        for chave, nome, task in ETAPAS:
            self.etapas[chave] = {"nome": nome, "task": task, "estado": "aguardando", "detalhe": ""}

    def etapa(self, chave: str, estado: str, detalhe: str = "") -> None:
        self.etapas[chave].update(estado=estado, detalhe=detalhe)
        self.log.append(f"{chave}: {estado} {detalhe}".strip())

    def json(self) -> dict:
        itens = sorted(self.itens.values(), key=lambda x: x["id"])
        prontos = sum(1 for i in itens if i["etapa"] == "pronto")
        return {"id": self.id, "tipo": self.tipo, "descricao": self.descricao, "estado": self.estado,
                "inicio": self.inicio, "fim": self.fim,
                "segundos": round((self.fim or time.time()) - self.inicio, 1),
                "etapas": [{"chave": k, **v} for k, v in self.etapas.items()],
                "itens": itens, "prontos": prontos, "total": len(itens),
                "resultado": self.resultado, "destino": self.destino, "erro": self.erro,
                "log": self.log[-200:]}


# pipeline -> etapas da interface (o pipeline avisa coletando, extraindo, pontuando, concluído)
_ANTES = {"coletando": [], "extraindo": ["coletando"], "pontuando": ["coletando", "extraindo"],
          "concluído": ["coletando", "extraindo", "percepcao", "pontuando"]}
_AGORA = {"coletando": ["coletando"], "extraindo": ["extraindo"], "pontuando": ["percepcao", "pontuando"],
          "concluído": []}


class Gerenciador:
    def __init__(self):
        self._trabalhos: dict[str, Trabalho] = {}
        self._trava = threading.Lock()
        self._lote_ativo: str | None = None

    def listar(self) -> list[dict]:
        with self._trava:
            ts = sorted(self._trabalhos.values(), key=lambda t: -t.inicio)
        campos = ("id", "tipo", "descricao", "estado", "inicio", "fim", "segundos", "destino", "erro",
                  "prontos", "total")
        return [{k: v for k, v in t.json().items() if k in campos} for t in ts[:30]]

    def obter(self, id_: str) -> dict | None:
        t = self._trabalhos.get(id_)
        return t.json() if t else None

    def cartao(self, id_trabalho: str, id_lead: int) -> dict | None:
        t = self._trabalhos.get(id_trabalho)
        return t.cartoes.get(id_lead) if t else None

    def _iniciar(self, t: Trabalho, alvo) -> str:
        with self._trava:
            self._trabalhos[t.id] = t
        threading.Thread(target=self._rodar, args=(t, alvo), daemon=True, name=f"raiox-{t.id}").start()
        return t.id

    def _rodar(self, t: Trabalho, alvo) -> None:
        t.estado = "rodando"
        try:
            asyncio.run(alvo(t))
            t.estado = "concluido"
        except Exception as e:  # noqa: BLE001
            t.estado, t.erro = "erro", f"{type(e).__name__}: {e}"
            t.log.append(traceback.format_exc())
        finally:
            t.fim = time.time()
            if self._lote_ativo == t.id:
                self._lote_ativo = None

    # -- URLs novas e leads existentes ---------------------------------------
    def processar_urls(self, urls: list[str], destino: str, forcar: bool) -> str:
        """Uma ou várias URLs novas: ids novos, aba lead e aba urls."""
        urls = separar_urls(urls)
        if not urls:
            raise ValueError("Informe ao menos uma URL")
        if len(urls) > MAX_URLS_POR_ENVIO:
            raise ValueError(f"No máximo {MAX_URLS_POR_ENVIO} URLs por envio (vieram {len(urls)})")
        tipo = "url" if len(urls) == 1 else "urls"
        t = Trabalho(tipo, urls[0] if len(urls) == 1 else f"{len(urls)} URLs novas")
        return self._iniciar(t, lambda t: self._novas(t, urls, destino, forcar))

    def processar_url(self, url: str, destino: str, forcar: bool) -> str:
        return self.processar_urls([url], destino, forcar)

    def reprocessar(self, id_: int, destino: str, forcar: bool) -> str:
        t = Trabalho("lead", f"lead {id_}")

        async def alvo(t: Trabalho) -> None:
            t.etapa("normalizando", "rodando")
            r = await asyncio.to_thread(normalizar_existente, id_)
            await self._processar(t, [r], destino, forcar, novas_urls=None)
        return self._iniciar(t, alvo)

    async def _novas(self, t: Trabalho, urls: list[str], destino: str, forcar: bool) -> None:
        t.etapa("normalizando", "rodando", f"{len(urls)} URL(s)")
        rs = await asyncio.to_thread(normalizar_novas, urls)
        try:
            novas = [(r.id, r.url_bruta) for r in rs] if destino == "planilha" else None
            await self._processar(t, rs, destino, forcar, novas_urls=novas)
        finally:
            liberar_ids([r.id for r in rs])

    async def _processar(self, t: Trabalho, rs: list[Resultado], destino: str, forcar: bool,
                         novas_urls: list[tuple[int, str]] | None) -> None:
        um_so = len(rs) == 1
        dup = sum(r.status == "DUPLICADO" for r in rs)
        inv = sum(r.status == "INVALIDA" for r in rs)
        det = (f"id {rs[0].id} · {rs[0].dominio or '-'} · {rs[0].status or 'para coletar'}" if um_so else
               f"ids {rs[0].id}–{rs[-1].id}" + (f" · {dup} duplicada(s)" if dup else "")
               + (f" · {inv} inválida(s)" if inv else ""))
        t.etapa("normalizando", "ok", det)
        if um_so:
            t.descricao = f"{rs[0].dominio or rs[0].url_bruta} (id {rs[0].id})"
        for r in rs:
            t.itens[r.id] = {"id": r.id, "entrada": r.url_bruta, "etapa": "aguardando", "segundos": None,
                             **_resumo_item(r)}

        def progresso(r: Resultado, etapa: str) -> None:
            item = t.itens.get(r.id)
            if item is not None and item["etapa"] != "pronto":
                item["etapa"] = etapa
            if um_so:
                for k in _ANTES.get(etapa, []):
                    if t.etapas[k]["estado"] in ("aguardando", "rodando"):
                        t.etapas[k]["estado"] = "ok"
                for k in _AGORA.get(etapa, []):
                    t.etapas[k]["estado"] = "rodando"

        ctx = await asyncio.to_thread(contexto, forcar=forcar, progresso=progresso)
        if not um_so:
            for k in ("coletando", "extraindo", "percepcao", "pontuando"):
                t.etapas[k]["estado"] = "rodando"
        semaforo = asyncio.Semaphore(config.CONCORRENCIA)

        async def um(r: Resultado) -> Resultado:
            async with semaforo:
                inicio = time.monotonic()
                novo = await pipeline.processar(r, ctx)     # limites por etapa; nunca levanta
                seg = round(time.monotonic() - inicio, 1)
            t.itens[r.id].update(etapa="pronto", segundos=seg, **_resumo_item(novo))
            t.cartoes[r.id] = cartao(novo, ctx, seg)
            return novo

        resultados = list(await asyncio.gather(*(um(r) for r in rs)))

        if um_so:
            for k, (estado, detalhe) in etapas_do_lead(resultados[0],
                                                       ctx.diagnostico.get(resultados[0].id, {})).items():
                t.etapa(k, estado, detalhe)
        else:
            por_status: dict[str, int] = {}
            for r in resultados:
                por_status[r.status or "-"] = por_status.get(r.status or "-", 0) + 1
            resumo = " · ".join(f"{n} {s}" for s, n in sorted(por_status.items(), key=lambda x: -x[1]))
            for k in ("coletando", "extraindo", "percepcao", "pontuando"):
                t.etapa(k, "ok", resumo if k == "pontuando" else "")

        t.etapa("gravando", "rodando")
        abas = await abas_auxiliares(resultados, ctx, t.log) if destino == "planilha" else []
        t.destino = await asyncio.to_thread(gravar, resultados, destino, novas_urls=novas_urls, abas=abas)
        t.etapa("gravando", "ok", t.destino)
        if um_so:
            t.resultado = {**t.cartoes[resultados[0].id], "destino": t.destino}
        else:
            t.resultado = {"total": len(resultados), "por_status": por_status}

    # -- lote ----------------------------------------------------------------
    def lote(self, destino: str, forcar: bool) -> str:
        if self._lote_ativo:
            return self._lote_ativo
        t = Trabalho("lote", "lote da aba urls")
        self._lote_ativo = t.id
        return self._iniciar(t, lambda t: self._lote(t, destino, forcar))

    async def _lote(self, t: Trabalho, destino: str, forcar: bool) -> None:
        t.etapa("normalizando", "rodando")
        resultados = normalizar.normalizar_lote(await asyncio.to_thread(entradas_lote))
        t.etapa("normalizando", "ok", f"{len(resultados)} URLs")
        for r in resultados:
            t.itens[r.id] = {"id": r.id, "entrada": r.url_bruta, "etapa": "aguardando", "segundos": None,
                             **_resumo_item(r)}

        def progresso(r: Resultado, etapa: str) -> None:
            if r.id in t.itens and t.itens[r.id]["etapa"] != "pronto":
                t.itens[r.id]["etapa"] = etapa

        ctx = await asyncio.to_thread(contexto, forcar=forcar, progresso=progresso)
        for k in ("coletando", "extraindo", "percepcao", "pontuando"):
            t.etapas[k]["estado"] = "rodando"
        resultados = await pipeline.processar_lote(resultados, ctx)
        for r in resultados:
            t.itens[r.id].update(etapa="pronto", **_resumo_item(r))
        for k in ("coletando", "extraindo", "percepcao", "pontuando"):
            t.etapa(k, "ok")
        t.etapa("gravando", "rodando")
        abas = await abas_auxiliares(resultados, ctx, t.log, lote=True) if destino == "planilha" else []
        t.destino = await asyncio.to_thread(gravar, resultados, destino, lote=True, abas=abas)
        t.etapa("gravando", "ok", t.destino)
        t.resultado = {"total": len(resultados)}


# ---------------------------------------------------------------------------
# Estado do projeto (tasks e leads) para a interface
# ---------------------------------------------------------------------------

def estado_tasks() -> dict:
    try:
        dados = json.loads(TASKS_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"projeto": "", "tasks": [], "marcos": {}, "divisao": []}
    tasks = []
    for t in dados.get("tasks", []):
        arquivos = [{"caminho": a, "existe": (config.RAIZ / a).exists()} for a in t.get("arquivos", [])]
        feitos = sum(a["existe"] for a in arquivos)
        situacao = ("concluida" if feitos == len(arquivos) else "parcial" if feitos else "pendente")
        tasks.append({"id": t.get("id"), "titulo": t.get("titulo"), "responsavel": t.get("responsavel"),
                      "depende_de": t.get("depende_de", []), "prazo": t.get("prazo"),
                      "aceite": t.get("aceite", []), "arquivos": arquivos, "situacao": situacao,
                      "prompt": t.get("prompt", "")})
    return {"projeto": dados.get("projeto", ""), "tasks": tasks, "marcos": dados.get("marcos", {}),
            "divisao": dados.get("divisao", [])}


def _json_ok(v: Any) -> Any:
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


def ler_leads() -> dict:
    """Linhas da aba lead (ou do CSV de saída, se a planilha não abrir)."""
    try:
        leads = planilha.ler_lead()
        origem = f"planilha ({config.PLANILHA.name})"
        linhas = [{k: _json_ok(v) for k, v in l.items()} for _, l in sorted(leads.items())]
    except planilha.PlanilhaIndisponivel as e:
        origem = f"CSV — planilha indisponível: {e}"
        linhas = []
        if CSV_SAIDA.exists():
            with open(CSV_SAIDA, encoding="utf-8-sig", newline="") as f:
                linhas = [{k: (v if v != "" else None) for k, v in l.items()} for l in csv.DictReader(f)]
    return {"origem": origem, "linhas": linhas}


def detalhe_lead(id_: int) -> dict | None:
    linha = next((l for l in ler_leads()["linhas"] if str(l.get("id")) == str(id_)), None)
    if linha is None:
        return None
    sinais = None
    if linha.get("dominio"):
        c = cache.ler(str(linha["dominio"]))
        if c:
            sinais = c[0].model_dump(mode="json")
    return {"linha": linha, "sinais": sinais}
