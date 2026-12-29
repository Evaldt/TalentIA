"""Fontes externas do raio-x (sem LLM).

Cada função captura a própria exceção e devolve (valor, motivo): valor None e
um motivo legível quando falha, motivo "" quando dá certo. Nenhuma levanta.

- cnpj_brasilapi: situação, abertura, porte, capital e CNAE na BrasilAPI
- idade_dominio:  data de registro via RDAP (registro.br para .br, rdap.org para o resto)
- tranco:         posição no ranking Tranco (dados/tranco.csv, carregado uma vez)
- idade_site:     primeiro snapshot na Wayback Machine (API CDX)
- procon:         domínio na lista "Evite esses sites" do Procon-SP (dados/procon.csv)
- reputacao:      selo do Reclame Aqui (período principal) e até 10 títulos de
                  reclamações recentes (Avaliacao fonte="reclame_aqui", para a T6),
                  na página pública da empresa. Uma tentativa só; se o site bloquear
                  acesso automatizado, não insiste nem tenta de novo na mesma execução. O Consumidor.gov.br não tem consulta
                  pública estável por domínio: fica sem dado (registrado nos limites).

consultar_fontes() roda as independentes em paralelo (asyncio.gather) e grava
cada resultado em SinaisCodigo assim que chega; enriquecer_cnpj() roda depois
que a coleta acha o CNPJ no site.
"""
from __future__ import annotations

import asyncio
import html
import re
import threading
import unicodedata
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
import tldextract
from bs4 import BeautifulSoup

from raiox import config
from raiox.modelos import Avaliacao, DadosCNPJ, Reputacao, SinaisCodigo

TIMEOUT_FONTE = 8.0
TIMEOUT_REPUTACAO = 6.0
FONTES_INDEPENDENTES = ("tranco", "procon", "idade_dominio", "idade_site", "reputacao")

_TLD = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)
_HEADERS = {"User-Agent": config.USER_AGENT, "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8"}
_lock_arquivos = threading.Lock()


# ---------------------------------------------------------------------------
# Utilitários
# ---------------------------------------------------------------------------

def dominio_registrado(dominio: str) -> str:
    """loja.goodvibres.com.br -> goodvibres.com.br."""
    ext = _TLD(dominio)
    return f"{ext.domain}.{ext.suffix}".lower() if ext.domain and ext.suffix else dominio.lower()


def _erro(e: BaseException) -> str:
    if isinstance(e, httpx.TimeoutException):
        return "timeout"
    return (str(e).strip() or type(e).__name__)[:120]


def _anos_desde(data: datetime) -> float:
    if data.tzinfo is None:
        data = data.replace(tzinfo=timezone.utc)
    return round(max(0.0, (datetime.now(timezone.utc) - data).days / 365.25), 1)


def _float(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


@asynccontextmanager
async def _cliente(cliente: httpx.AsyncClient | None):
    """Usa o cliente da coleta; sem ele, abre um próprio (uso avulso)."""
    if cliente is not None:
        yield cliente
        return
    async with httpx.AsyncClient(headers=_HEADERS, follow_redirects=True, timeout=TIMEOUT_FONTE) as c:
        yield c


# ---------------------------------------------------------------------------
# Fontes
# ---------------------------------------------------------------------------

async def cnpj_brasilapi(cnpj: str, cliente: httpx.AsyncClient | None = None) -> tuple[DadosCNPJ | None, str]:
    digitos = re.sub(r"[^0-9A-Z]", "", str(cnpj).upper())
    try:
        async with _cliente(cliente) as c:
            r = await c.get(f"https://brasilapi.com.br/api/cnpj/v1/{digitos}", timeout=TIMEOUT_FONTE)
        if r.status_code == 404:
            return None, f"BrasilAPI: CNPJ {digitos} não encontrado"
        if r.status_code != 200:
            return None, f"BrasilAPI respondeu HTTP {r.status_code}"
        d = r.json()
        cnae = d.get("cnae_fiscal")
        return DadosCNPJ(
            cnpj=digitos,
            situacao=d.get("descricao_situacao_cadastral") or None,
            data_abertura=d.get("data_inicio_atividade") or None,
            porte=d.get("porte") or d.get("descricao_porte") or None,
            capital_social=_float(d.get("capital_social")),
            cnae=str(cnae) if cnae else None,
            cnae_descricao=d.get("cnae_fiscal_descricao") or None,
        ), ""
    except Exception as e:  # noqa: BLE001
        return None, f"BrasilAPI falhou: {_erro(e)}"


_rdap_br_bloqueado = False


async def idade_dominio(dominio: str, cliente: httpx.AsyncClient | None = None) -> tuple[float | None, str]:
    global _rdap_br_bloqueado
    d = dominio_registrado(dominio)
    if _rdap_br_bloqueado and d.endswith(".br"):
        return None, "RDAP registro.br: não consultado (negou acesso antes nesta execução)"
    url = f"https://rdap.registro.br/domain/{d}" if d.endswith(".br") else f"https://rdap.org/domain/{d}"
    try:
        async with _cliente(cliente) as c:
            r = await c.get(url, timeout=TIMEOUT_FONTE,
                            headers={"Accept": "application/rdap+json, application/json"})
        if r.status_code == 404:
            return None, f"RDAP: domínio {d} não encontrado (não registrado)"
        if r.status_code in (403, 429) and d.endswith(".br"):
            # registro.br nega por IP quando passa do limite de consultas
            # (cabeçalho Nicbr-Permission-Denied): não insiste nesta execução
            _rdap_br_bloqueado = True
            return None, f"RDAP registro.br negou a consulta (HTTP {r.status_code}, limite por IP); sem nova tentativa"
        if r.status_code != 200:
            return None, f"RDAP respondeu HTTP {r.status_code}"
        for evento in r.json().get("events") or []:
            if evento.get("eventAction") == "registration" and evento.get("eventDate"):
                data = datetime.fromisoformat(str(evento["eventDate"]).replace("Z", "+00:00"))
                return _anos_desde(data), ""
        return None, "RDAP: resposta sem data de registro"
    except Exception as e:  # noqa: BLE001
        return None, f"RDAP falhou: {_erro(e)}"


_tranco: dict[str, bytes] = {}   # caminho -> conteúdo ("\nposicao,dominio\n...")


def _carregar_tranco(caminho: Path) -> bytes | None:
    with _lock_arquivos:
        chave = str(caminho)
        if chave not in _tranco:
            if not caminho.exists():
                return None
            dados = caminho.read_bytes().replace(b"\r\n", b"\n").lower()
            _tranco[chave] = b"\n" + dados + (b"" if dados.endswith(b"\n") else b"\n")
        return _tranco[chave]


def posicao_tranco(conteudo: bytes, dominio: str) -> int | None:
    """Procura a linha 'posicao,dominio' exata no conteúdo carregado."""
    try:
        alvo = b"," + dominio.lower().encode("idna") + b"\n"
    except UnicodeError:
        return None
    i = conteudo.find(alvo)
    if i < 0:
        return None
    inicio = conteudo.rfind(b"\n", 0, i) + 1
    try:
        return int(conteudo[inicio:i])
    except ValueError:
        return None


async def tranco(dominio: str) -> tuple[int | None, str]:
    def buscar():
        conteudo = _carregar_tranco(Path(config.TRANCO_CSV))
        if conteudo is None:
            return None, "tranco: dados/tranco.csv ausente (passo manual)"
        for d in dict.fromkeys([dominio.lower(), dominio_registrado(dominio)]):
            pos = posicao_tranco(conteudo, d)
            if pos:
                return pos, ""
        return None, "tranco: fora do top 1 milhão"
    try:
        return await asyncio.to_thread(buscar)
    except Exception as e:  # noqa: BLE001
        return None, f"tranco falhou: {_erro(e)}"


async def idade_site(dominio: str, cliente: httpx.AsyncClient | None = None) -> tuple[float | None, str]:
    params = {"url": dominio, "output": "json", "limit": "1", "fl": "timestamp"}
    try:
        async with _cliente(cliente) as c:
            r = await c.get("https://web.archive.org/cdx/search/cdx", params=params, timeout=TIMEOUT_FONTE)
        if r.status_code != 200:
            return None, f"Wayback respondeu HTTP {r.status_code}"
        linhas = r.json() if r.text.strip() else []
        if len(linhas) < 2 or not linhas[1]:
            return None, "Wayback: nenhum snapshot do site"
        data = datetime.strptime(str(linhas[1][0])[:8], "%Y%m%d").replace(tzinfo=timezone.utc)
        return _anos_desde(data), ""
    except Exception as e:  # noqa: BLE001
        return None, f"Wayback falhou: {_erro(e)}"


_procon: dict[str, set[str]] = {}


def _limpar_dominio(linha: str) -> str:
    d = re.sub(r"^https?://", "", linha.strip().lower()).split("/")[0]
    return d[4:] if d.startswith("www.") else d


def _carregar_procon(caminho: Path) -> set[str] | None:
    with _lock_arquivos:
        chave = str(caminho)
        if chave not in _procon:
            if not caminho.exists():
                return None
            linhas = caminho.read_text(encoding="utf-8-sig").splitlines()
            _procon[chave] = {d for d in map(_limpar_dominio, linhas)
                              if d and not d.startswith("#") and d != "dominio"}
        return _procon[chave]


async def procon(dominio: str) -> tuple[bool | None, str]:
    try:
        lista = _carregar_procon(Path(config.PROCON_CSV))
        if lista is None:
            return None, "procon: dados/procon.csv ausente (passo manual)"
        d = dominio.lower()
        return (d in lista or dominio_registrado(d) in lista), ""
    except Exception as e:  # noqa: BLE001
        return None, f"procon falhou: {_erro(e)}"


SELOS_RA = {"RA1000": "RA1000", "GREAT": "Ótimo", "GOOD": "Bom", "REGULAR": "Regular",
            "BAD": "Ruim", "NOT_RECOMMENDED": "Não recomendada", "NO_INDEX": "Sem índice"}
# A página traz o histórico de vários períodos ("status" aparece várias vezes, com
# selos diferentes); o que vale é o do período principal, em "currentReputation".
_RE_SELO_ATUAL = re.compile(r'"currentReputation"\s*:\s*\{[^{}]*?"status"\s*:\s*"(' + "|".join(SELOS_RA) + r')"')
_RE_SELO_PRINCIPAL = re.compile(r'"main"\s*:\s*true[^{}]*?"status"\s*:\s*"(' + "|".join(SELOS_RA) + r')"')
MAX_RECLAMACOES = 10
_ra_bloqueado = False  # vira True no primeiro 401/403/429: não tenta de novo nesta execução


def slug(nome: str) -> str:
    """'Magazine Luiza' -> 'magazine-luiza'."""
    s = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def ler_pagina_ra(pagina: str, url: str) -> tuple[str | None, bool, list[Avaliacao]]:
    """Página pública da empresa no Reclame Aqui -> (selo, sem_reclamacoes, reclamações recentes).

    O JSON embutido vem com aspas escapadas (&#34;), por isso o html.unescape."""
    texto = html.unescape(pagina)
    m = _RE_SELO_ATUAL.search(texto) or _RE_SELO_PRINCIPAL.search(texto)
    selo = SELOS_RA[m.group(1)] if m else None
    sem_reclamacoes = bool(re.search(r"n[ãa]o (possui|recebeu|tem) reclama", texto, re.I))

    reclamacoes: list[Avaliacao] = []
    empresa = urlsplit(url).path.rstrip("/").split("/")[-1]   # /empresa/kabum/ -> kabum
    if empresa:
        vistos = set()
        for a in BeautifulSoup(pagina, "lxml").select(f'a[href^="/{empresa}/"]'):
            titulo = " ".join(a.get_text(" ").split())
            link = urljoin(url, a["href"])
            if len(titulo) < 15 or titulo.lower().startswith("ler reclama") or link in vistos:
                continue
            vistos.add(link)
            reclamacoes.append(Avaliacao(fonte="reclame_aqui", url=link, texto=titulo[:300]))
            if len(reclamacoes) >= MAX_RECLAMACOES:
                break
    return selo, sem_reclamacoes, reclamacoes


async def reputacao_detalhada(dominio: str, nome: str | None = None, cliente: httpx.AsyncClient | None = None
                              ) -> tuple[Reputacao, list[Avaliacao], str]:
    """Selo do Reclame Aqui e reclamações recentes (para a T6). Uma tentativa só.
    Sempre devolve Reputacao (consultado=False se falhou)."""
    global _ra_bloqueado
    rep = Reputacao()
    if _ra_bloqueado:
        return rep, [], "Reclame Aqui: não consultado (bloqueou acesso automatizado nesta execução)"
    s = slug(nome or _TLD(dominio).domain or dominio)
    if not s:
        return rep, [], "Reclame Aqui: sem nome para buscar"
    url = f"https://www.reclameaqui.com.br/empresa/{s}/"
    try:
        async with _cliente(cliente) as c:
            r = await c.get(url, timeout=TIMEOUT_REPUTACAO)
        if r.status_code in (401, 403, 429):
            _ra_bloqueado = True
            return rep, [], f"Reclame Aqui bloqueou o acesso automatizado (HTTP {r.status_code}); sem nova tentativa"
        if r.status_code == 404:
            return rep, [], f"Reclame Aqui: empresa '{s}' não encontrada"
        if r.status_code != 200:
            return rep, [], f"Reclame Aqui respondeu HTTP {r.status_code}"
        selo, sem_reclamacoes, reclamacoes = ler_pagina_ra(r.text, str(r.url))
    except Exception as e:  # noqa: BLE001
        return rep, [], f"Reclame Aqui falhou: {_erro(e)}"
    rep.consultado = True
    rep.ra_url = str(r.url)
    rep.ra_selo = selo
    rep.ra_sem_reclamacoes = sem_reclamacoes
    # Consumidor.gov.br não tem consulta pública estável por domínio (a busca é um
    # formulário com sessão): cgov_* fica vazio (limite documentado no topo).
    return rep, reclamacoes, "" if selo else "Reclame Aqui: página sem selo identificável"


async def reputacao(dominio: str, nome: str | None = None,
                    cliente: httpx.AsyncClient | None = None) -> tuple[Reputacao, str]:
    """Só a Reputacao (sem as reclamações); ver reputacao_detalhada."""
    rep, _, motivo = await reputacao_detalhada(dominio, nome, cliente)
    return rep, motivo


# ---------------------------------------------------------------------------
# Orquestração
# ---------------------------------------------------------------------------

async def consultar_fontes(sinais: SinaisCodigo, cliente: httpx.AsyncClient | None = None,
                           nome: str | None = None, apenas=FONTES_INDEPENDENTES) -> None:
    """Roda as fontes em paralelo e grava cada resultado em `sinais` assim que chega
    (se o tempo total da coleta estourar, o que já chegou fica). Falhas viram motivos."""
    d = sinais.dominio
    plano = {
        "tranco": (lambda: tranco(d), "tranco_rank"),
        "procon": (lambda: procon(d), "procon_lista"),
        "idade_dominio": (lambda: idade_dominio(d, cliente), "idade_dominio_anos"),
        "idade_site": (lambda: idade_site(d, cliente), "idade_site_anos"),
        "reputacao": (lambda: _reputacao_com_reclamacoes(sinais, nome, cliente), "reputacao"),
    }

    async def rodar(fonte: str) -> None:
        fabrica, campo = plano[fonte]
        try:
            valor, motivo = await fabrica()
        except Exception as e:  # noqa: BLE001  (as fontes já não levantam; última defesa)
            valor, motivo = None, f"{fonte} falhou: {_erro(e)}"
        if valor is not None:
            setattr(sinais, campo, valor)
        if motivo:
            sinais.motivos.append(motivo)

    await asyncio.gather(*(rodar(f) for f in apenas if f in plano))


async def _reputacao_com_reclamacoes(sinais: SinaisCodigo, nome, cliente) -> tuple[Reputacao, str]:
    """Grava as reclamações recentes em sinais.avaliacoes e devolve (Reputacao, motivo)."""
    rep, reclamacoes, motivo = await reputacao_detalhada(sinais.dominio, nome, cliente)
    sinais.avaliacoes += [a for a in reclamacoes if a not in sinais.avaliacoes]
    return rep, motivo


async def enriquecer_cnpj(sinais: SinaisCodigo, cnpj: str, cliente: httpx.AsyncClient | None = None) -> None:
    """Guarda o CNPJ achado no site e completa com a BrasilAPI (se responder)."""
    digitos = re.sub(r"[^0-9A-Z]", "", cnpj.upper())
    if sinais.cnpj is None:
        sinais.cnpj = DadosCNPJ(cnpj=digitos)
    dados, motivo = await cnpj_brasilapi(digitos, cliente)
    if dados is not None:
        sinais.cnpj = dados
    if motivo:
        sinais.motivos.append(motivo)
