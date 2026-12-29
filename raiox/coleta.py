"""Coleta do site e das fontes externas de um domínio (sem LLM).

Entrega principal:
    sinais, paginas, status, motivo = await coletar(dominio, url_limpa)

- status em {"OK", "FORA_DO_AR", "BLOQUEADO"} (OK_PARCIAL é decidido no pipeline).
- Tempo total limitado a config.TIMEOUT_URL: se estourar, devolve o que já tem e
  explica no motivo.
- O resultado (inclusive falhas) vai para o cache.csv; forcar=True ignora o cache.
- Nunca levanta exceção: qualquer erro vira texto no motivo.

Uso avulso:  python -m raiox.coleta kabum.com.br https://www.sallve.com.br [--forcar]
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import re
import ssl
import statistics
import sys
import time
import zlib
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlsplit

import httpx
import tldextract
from bs4 import BeautifulSoup

from raiox import cache, config, fontes
from raiox.modelos import Avaliacao, DadosCNPJ, Pagina, SinaisCodigo

PLATAFORMA_DESCONHECIDA = "própria ou não identificada"

# Assinaturas procuradas no HTML da home e nos cabeçalhos HTTP (sem diferenciar
# maiúsculas). Vence a plataforma com mais ocorrências; com menos de 2
# ocorrências no total, fica "própria ou não identificada" (evita falso
# positivo por uma menção solta, ex.: "parceiro VTEX" no rodapé).
ASSINATURAS_PLATAFORMA = {
    "VTEX": ["vteximg.com.br", "vtexassets.com", "vtex"],
    "Shopify": ["cdn.shopify.com", "Shopify.theme", "myshopify.com", "x-shopify"],
    "Nuvemshop": ["nuvemshop", "tiendanube", "mitiendanube"],
    "Tray": ["tray.com.br", "traycorp"],
    "Loja Integrada": ["lojaintegrada"],
    "WooCommerce": ["woocommerce", "wp-content/plugins/woocommerce"],
    "Magento": ["Magento", "mage/cookies", "static/version"],
    "Wix": ["wixstatic.com", "wix.com"],
    "Salesforce Commerce": ["demandware"],
    "Hotmart": ["hotmart"],
    "Kiwify": ["kiwify"],
    "Eduzz": ["eduzz"],
}

HEADERS = {
    "User-Agent": config.USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}
MAX_BYTES_HTML = 3_000_000
MAX_BYTES_SITEMAP = 3_000_000
MAX_SITEMAPS = 6          # índice + filhos visitados por domínio
MIN_PRECOS_TICKET = 5

_TLD = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)


def _registrado(host: str) -> str:
    return fontes.dominio_registrado(host or "")


def _sem_www(host: str) -> str:
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


# ---------------------------------------------------------------------------
# CNPJ
# ---------------------------------------------------------------------------

# Numérico (formato clássico) ou alfanumérico (novos CNPJs, desde jul/2026):
# 12 posições com letras/dígitos + 2 dígitos verificadores.
RE_CNPJ = re.compile(r"(?<![0-9A-Z])([0-9A-Z]{2}\.?[0-9A-Z]{3}\.?[0-9A-Z]{3}/?[0-9A-Z]{4}-?\d{2})(?![0-9A-Z])")
RE_CNPJ_FORMATADO = re.compile(r"[0-9A-Z]{2}\.[0-9A-Z]{3}\.[0-9A-Z]{3}/[0-9A-Z]{4}-\d{2}")


def cnpj_valido(cnpj: str) -> bool:
    """Confere os dois dígitos verificadores (módulo 11; letra vale ASCII - 48)."""
    c = re.sub(r"[.\-/\s]", "", cnpj.upper())
    if not re.fullmatch(r"[0-9A-Z]{12}\d{2}", c) or len(set(c)) == 1:
        return False
    valores = [ord(ch) - 48 for ch in c]
    for n in (12, 13):
        soma = sum(v * (((n - 1 - i) % 8) + 2) for i, v in enumerate(valores[:n]))
        resto = soma % 11
        if valores[n] != (0 if resto < 2 else 11 - resto):
            return False
    return True


def extrair_cnpjs(texto: str) -> list[str]:
    """CNPJs válidos no texto, sem pontuação. Aceita o formato pontuado
    (00.000.000/0000-00) ou os 14 caracteres logo depois da palavra CNPJ."""
    achados: list[str] = []
    for m in RE_CNPJ.finditer(texto):
        bruto = m.group(1)
        perto_da_palavra = "cnpj" in texto[max(0, m.start() - 40):m.start()].lower()
        if not (RE_CNPJ_FORMATADO.fullmatch(bruto) or perto_da_palavra):
            continue
        if cnpj_valido(bruto):
            limpo = re.sub(r"[.\-/]", "", bruto)
            if limpo not in achados:
                achados.append(limpo)
    return achados


# ---------------------------------------------------------------------------
# Preços
# ---------------------------------------------------------------------------

# Formato brasileiro (R$ 1.299,90) ou americano, que algumas lojas usam (R$1,299.90).
# O (?!\d) impede cortar um número no meio: sem ele, "R$9,100.30" virava R$ 9,10.
RE_PRECO = re.compile(r"R\$\s?(?:(?P<br>(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2})"
                      r"|(?P<us>(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}))(?!\d)")


def _valor_preco(m: re.Match) -> float:
    if m.group("br"):
        return float(m.group("br").replace(".", "").replace(",", "."))
    return float(m.group("us").replace(",", ""))
JANELA_PRECO = 30  # caracteres olhados antes do "R$"
# Os termos têm de estar IMEDIATAMENTE antes do "R$" (âncora $): um "frete
# grátis" solto no meio do texto não pode descartar o preço do produto seguinte.
RE_PARCELA = re.compile(r"\d\s*x\s*(?:de\s*)?$")                       # 10x de R$ / 12 x R$
RE_NAO_PRECO = re.compile(
    r"(?:frete(?:\s+(?:fixo|por|a partir de|de)){0,2}\s*:?"     # frete R$ / frete: R$ / frete fixo de R$
    r"|acima\s+de|a\s+partir\s+de|economize|desconto\s+de|cashback(?:\s+de)?"
    r"|ganhe)\s*$")


def extrair_precos(texto: str) -> list[float]:
    """Preços em reais, ignorando parcelas ("10x de R$ 29,90", "12x R$ 10,00"),
    frete e valores de desconto ou de corte ("acima de R$ 199,00").

    A janela olhada antes de cada preço termina no preço anterior: o "10x de"
    de um produto não vaza para o preço à vista do produto seguinte."""
    precos = []
    fim_anterior = 0
    for m in RE_PRECO.finditer(texto):
        antes = texto[max(fim_anterior, m.start() - JANELA_PRECO):m.start()].lower().rstrip()
        fim_anterior = m.end()
        if RE_PARCELA.search(antes) or RE_NAO_PRECO.search(antes):
            continue
        valor = _valor_preco(m)
        if valor > 0:
            precos.append(valor)
    return precos


def ticket_mediano(precos: list[float]) -> float | None:
    """Mediana dos preços, só com 5 preços ou mais."""
    return round(statistics.median(precos), 2) if len(precos) >= MIN_PRECOS_TICKET else None


# ---------------------------------------------------------------------------
# HTML: plataforma, carrinho, texto, links, JSON-LD
# ---------------------------------------------------------------------------

def detectar_plataforma(html: str, cabecalhos=None) -> str:
    alvo = html.lower()
    if cabecalhos:
        alvo += "\n" + "\n".join(f"{k}: {v}" for k, v in cabecalhos.items()).lower()
    melhor, pontos = PLATAFORMA_DESCONHECIDA, 1
    for nome, assinaturas in ASSINATURAS_PLATAFORMA.items():
        n = sum(alvo.count(a.lower()) for a in assinaturas)
        if n > pontos:
            melhor, pontos = nome, n
    return melhor


TERMOS_CARRINHO = ("carrinho", "sacola", "adicionar ao carrinho", "comprar agora")


def tem_carrinho(html_minusculo: str, links: list[tuple[str, str]]) -> bool:
    if any(t in html_minusculo for t in TERMOS_CARRINHO):
        return True
    return any(re.search(r"/(checkout|cart)\b", urlsplit(u).path, re.I) for u, _ in links)


def texto_visivel(soup: BeautifulSoup) -> str:
    for tag in soup(["script", "style", "noscript", "svg", "template"]):
        tag.decompose()
    return " ".join(soup.get_text(" ").split())


def cortar_paginas(paginas: list[Pagina], limite: int) -> list[Pagina]:
    """Limita a soma dos textos a `limite` caracteres, cortando cada página na
    mesma proporção."""
    total = sum(len(p.texto) for p in paginas)
    if total <= limite:
        return paginas
    fator = limite / total
    return [Pagina(url=p.url, texto=p.texto[:int(len(p.texto) * fator)]) for p in paginas]


@dataclass
class PaginaHTML:
    url: str
    texto: str
    links: list[tuple[str, str]] = field(default_factory=list)       # (url absoluta, texto do link)
    links_menu: list[tuple[str, str]] = field(default_factory=list)  # links dentro de <nav>/<header>
    jsonld: list = field(default_factory=list)
    nome_site: str | None = None


def analisar_html(html: str, url: str) -> PaginaHTML:
    soup = BeautifulSoup(html, "lxml")
    base = url
    if (tag_base := soup.find("base", href=True)) is not None:
        base = urljoin(url, tag_base["href"])

    def links_de(tags) -> list[tuple[str, str]]:
        saida = []
        for a in tags:
            href = (a.get("href") or "").strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:", "whatsapp:")):
                continue
            saida.append((urljoin(base, href).split("#")[0], " ".join(a.get_text(" ").split())[:80]))
        return saida

    jsonld = []
    for tag in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        try:
            jsonld.append(json.loads(tag.string or tag.get_text() or ""))
        except (ValueError, TypeError):
            continue
    og = soup.find("meta", attrs={"property": "og:site_name"})
    nome = (og.get("content") or "").strip() or None if og else None
    pagina = PaginaHTML(url=url, texto="", links=links_de(soup.find_all("a", href=True)),
                        links_menu=links_de(soup.select("nav a[href], header a[href]")),
                        jsonld=jsonld, nome_site=nome)
    pagina.texto = texto_visivel(soup)   # por último: remove script/style do soup
    return pagina


def _objetos(dado):
    """Todos os dicionários de uma estrutura JSON-LD (inclui @graph e aninhados)."""
    pilha = [dado]
    while pilha:
        x = pilha.pop()
        if isinstance(x, dict):
            yield x
            pilha.extend(x.values())
        elif isinstance(x, list):
            pilha.extend(x)


def _tipos(obj: dict) -> set[str]:
    t = obj.get("@type")
    return {str(i) for i in (t if isinstance(t, list) else [t]) if i}


def _num(x) -> float | None:
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    t = str(x).strip()
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def avaliacoes_jsonld(jsonld: list, url: str) -> list[Avaliacao]:
    saida: list[Avaliacao] = []
    for obj in _objetos(jsonld):
        agregado = "AggregateRating" in _tipos(obj) or (
            "ratingValue" in obj and ("reviewCount" in obj or "ratingCount" in obj))
        if not agregado:
            continue
        nota = _num(obj.get("ratingValue"))
        if nota is None:
            continue
        melhor = _num(obj.get("bestRating")) or 5.0
        if melhor > 0 and melhor != 5:
            nota = nota / melhor * 5
        n = _num(obj.get("reviewCount") or obj.get("ratingCount"))
        av = Avaliacao(fonte="jsonld", url=url, nota=round(nota, 2), agregado=True,
                       n_agregado=int(n) if n is not None else None)
        if av not in saida:
            saida.append(av)
    return saida


def precos_jsonld(jsonld: list) -> list[float]:
    precos = []
    for obj in _objetos(jsonld):
        if _tipos(obj) & {"Offer", "AggregateOffer"}:
            for chave in ("price", "lowPrice"):
                v = _num(obj.get(chave))
                if v and v > 0:
                    precos.append(v)
                    break
    return precos


def cnpjs_jsonld(jsonld: list) -> list[str]:
    achados = []
    for obj in _objetos(jsonld):
        for chave in ("taxID", "vatID"):
            v = obj.get(chave)
            if isinstance(v, str) and cnpj_valido(v):
                achados.append(re.sub(r"[.\-/\s]", "", v.upper()))
    return achados


REDES = ("instagram.com", "tiktok.com", "youtube.com", "facebook.com", "x.com", "twitter.com", "linkedin.com")
RE_LINK_NAO_PERFIL = re.compile(r"^/(sharer|share|intent|dialog|plugins|tr|hashtag|watch|embed)\b", re.I)


def redes_e_apps(links: list[tuple[str, str]]) -> tuple[list[str], list[str]]:
    """Perfis em redes sociais (sem botões de compartilhar) e apps nas lojas."""
    redes: list[str] = []
    apps: list[str] = []
    for url, _ in links:
        p = urlsplit(url)
        host = _sem_www(p.hostname or "")
        rede = next((r for r in REDES if host == r or host.endswith("." + r)), None)
        if rede:
            caminho = p.path.rstrip("/")
            if caminho and not RE_LINK_NAO_PERFIL.match(caminho):
                limpo = f"https://{rede}{caminho}"
                if limpo not in redes:
                    redes.append(limpo)
        elif host == "apps.apple.com" or (host == "play.google.com" and "/store/apps" in p.path):
            limpo = url.split("#")[0]
            if limpo not in apps:
                apps.append(limpo)
    return redes, apps


# ---------------------------------------------------------------------------
# Escolha das páginas internas
# ---------------------------------------------------------------------------

RE_PRODUTO = re.compile(r"/p/|/produto|/product|/products/|/p/?$", re.I)
RE_SITEMAP_PRODUTO = re.compile(r"produ|product", re.I)
RE_INSTITUCIONAL = [  # em ordem de preferência (é onde costuma estar o CNPJ)
    re.compile(r"quem[\s\-_]*somos", re.I),
    re.compile(r"\bsobre\b", re.I),
    re.compile(r"institucional", re.I),
    re.compile(r"\babout\b", re.I),
    re.compile(r"pol[ií]tica", re.I),
    re.compile(r"\btermos\b", re.I),
    re.compile(r"privacidade", re.I),
]
RE_LOJAS = re.compile(r"nossas[\s\-_]*lojas|encontre[\s\-_]*(uma|a|sua)?[\s\-_]*loja|lojas[\s\-_]*f[ií]sicas"
                      r"|store[\s\-_]*locator|/lojas/?$", re.I)
RE_EVITAR = re.compile(r"login|entrar|minha[\s\-_]*conta|account|carrinho|/cart|checkout|wishlist|favorit|blog"
                       r"|rastre|pedido|atendimento|contato|ajuda|faq|trabalhe|carreira|imprensa|cadastr"
                       r"|\.(pdf|jpe?g|png|gif|webp|zip)$", re.I)


def escolher_paginas(links: list[tuple[str, str]], url_home: str) -> list[tuple[str, str]]:
    """Até 2 páginas internas: uma institucional e uma de lojas físicas (ou, sem
    ela, uma categoria). -> [(url, "institucional" | "lojas" | "categoria")]."""
    dominio = _registrado(urlsplit(url_home).hostname or "")
    candidatos: list[tuple[str, str, str]] = []   # (url, texto+caminho em minúsculas, caminho)
    vistos = set()
    for url, texto in links:
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname or url in vistos:
            continue
        if _registrado(p.hostname) != dominio or (p.path or "/") == "/":
            continue
        vistos.add(url)
        candidatos.append((url, f"{texto} {unquote(p.path)}".lower(), p.path))

    institucional = None
    for padrao in RE_INSTITUCIONAL:
        institucional = next((u for u, chave, _ in candidatos if padrao.search(chave)), None)
        if institucional:
            break
    lojas = next((u for u, chave, _ in candidatos if RE_LOJAS.search(chave) and u != institucional), None)
    escolhidas = [(institucional, "institucional")] if institucional else []
    if lojas:
        escolhidas.append((lojas, "lojas"))
        return escolhidas
    for u, chave, caminho in candidatos:
        segmentos = [s for s in caminho.split("/") if s]
        if u == institucional or not 1 <= len(segmentos) <= 2:
            continue
        if RE_PRODUTO.search(caminho) or RE_EVITAR.search(chave) or RE_LOJAS.search(chave):
            continue
        if any(p.search(chave) for p in RE_INSTITUCIONAL):
            continue
        escolhidas.append((u, "categoria"))
        break
    return escolhidas


# ---------------------------------------------------------------------------
# Status da home
# ---------------------------------------------------------------------------

TERMOS_ESTACIONADO = (
    "domain for sale", "domain is for sale", "this domain may be for sale", "buy this domain",
    "domain name is for sale", "este domínio pode estar à venda", "este dominio pode estar a venda",
    "domínio está à venda", "domínio à venda", "dominio a venda", "compre este domínio",
    "this domain is parked", "domain parking", "parked domain", "sedoparking", "parkingcrew",
    "este domínio foi registrado", "site em construção", "welcome to nginx", "apache2 default page",
)
DOMINIOS_ESTACIONAMENTO = {"sedo.com", "dan.com", "afternic.com", "hugedomains.com", "parkingcrew.net",
                           "bodis.com", "above.com", "undeveloped.com", "sav.com"}
# Só marcadores da PÁGINA de desafio: "challenge-platform" sozinho também aparece
# em páginas normais atrás da Cloudflare (script de detecção) e daria falso positivo.
TERMOS_DESAFIO = ("_cf_chl_opt", "__cf_chl_", "just a moment...", "checking your browser",
                  "verificando se você é humano", "attention required! | cloudflare",
                  "captcha-delivery.com", "_incapsula_resource", "validate.perfdrive.com")
# Redirecionar a home para um destes é desafio anti-bot, não a loja: a página
# coletada seria a do captcha (ex.: camicado.com.br -> validate.perfdrive.com).
DOMINIOS_ANTIBOT = {"perfdrive.com", "captcha-delivery.com", "hcaptcha.com", "datadome.co"}
RE_DNS = re.compile(r"getaddrinfo|name or service not known|nodename nor servname|temporary failure in name"
                    r"|no address associated|errno 1100[14]|errno -[235]\b", re.I)


def classificar_home(status_http: int, cabecalhos, texto: str, html: str, host_final: str) -> tuple[str | None, str]:
    """-> (status, motivo). status None = respondeu e dá para analisar."""
    html_min = html[:200_000].lower()
    desafio = (str(cabecalhos.get("cf-mitigated", "")).lower() == "challenge"
               or any(t in html_min for t in TERMOS_DESAFIO))
    if _registrado(host_final) in DOMINIOS_ESTACIONAMENTO:
        return "FORA_DO_AR", f"Domínio estacionado (redireciona para {_sem_www(host_final)})"
    if _registrado(host_final) in DOMINIOS_ANTIBOT:
        return "BLOQUEADO", f"Site mandou o robô para um desafio anti-bot ({_sem_www(host_final)})"
    if status_http in (401, 403, 429):
        return "BLOQUEADO", f"Site respondeu {status_http} (anti-bot)"
    if status_http >= 500 and desafio:
        return "BLOQUEADO", f"Site respondeu {status_http} com desafio anti-bot"
    if status_http >= 400:
        return "FORA_DO_AR", f"HTTP {status_http} na home"
    curta = len(texto) < 2000
    if curta and desafio:
        return "BLOQUEADO", "Home mostrou desafio anti-bot"
    if curta and any(t in texto.lower() for t in TERMOS_ESTACIONADO):
        return "FORA_DO_AR", "Domínio estacionado"
    return None, ""


def _eh_ssl(e: BaseException) -> bool:
    msg = str(e).upper()
    return "SSL" in msg or "CERTIFICATE" in msg or isinstance(e.__cause__ or e.__context__, ssl.SSLError)


def _resumo(e: BaseException) -> str:
    if isinstance(e, httpx.TimeoutException):
        return "timeout"
    return (str(e).strip() or type(e).__name__)[:100]


def _playwright_disponivel() -> bool:
    return importlib.util.find_spec("playwright") is not None


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

@dataclass
class Resposta:
    status: int
    url: str
    cabecalhos: httpx.Headers
    conteudo: bytes
    _texto: str | None = None

    def texto(self) -> str:
        if self._texto is None:
            charset = None
            if m := re.search(r"charset=([\w\-]+)", self.cabecalhos.get("content-type", ""), re.I):
                charset = m.group(1)
            elif m := re.search(rb"""<meta[^>]+charset=["']?([\w\-]+)""", self.conteudo[:4096], re.I):
                charset = m.group(1).decode("ascii", "ignore")
            try:
                self._texto = self.conteudo.decode(charset or "utf-8", errors="replace")
            except LookupError:
                self._texto = self.conteudo.decode("utf-8", errors="replace")
        return self._texto


class _Coleta:
    """Estado de uma coleta. Cada etapa grava aqui o que conseguiu, para que um
    estouro do tempo total devolva os dados parciais."""

    def __init__(self, dominio: str, url_limpa: str, transporte=None):
        self.dominio = dominio.strip().lower()
        self.host = (urlsplit(url_limpa or "").hostname or self.dominio).lower()
        self.transporte = transporte
        self.sinais = SinaisCodigo(dominio=self.dominio)
        self.paginas: list[Pagina] = []
        self.status: str | None = None
        self.notas: list[str] = []          # vira o motivo
        self.precos: list[float] = []
        self.precos_ld: list[float] = []
        self.nome: str | None = None
        self.erro_interno = False
        self.tarefas: list[asyncio.Task] = []
        self._clientes: list[httpx.AsyncClient] = []
        self.cliente: httpx.AsyncClient | None = None

    # -- infraestrutura ----------------------------------------------------
    def _novo_cliente(self, verificar_ssl: bool = True) -> httpx.AsyncClient:
        c = httpx.AsyncClient(headers=HEADERS, follow_redirects=True, timeout=config.TIMEOUT_HTTP,
                              verify=verificar_ssl, transport=self.transporte)
        self._clientes.append(c)
        return c

    def _tarefa(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self.tarefas.append(t)
        return t

    async def _baixar(self, url: str, max_bytes: int) -> Resposta:
        """GET com limite de bytes; descompacta .gz. Levanta httpx.HTTPError."""
        async with self.cliente.stream("GET", url) as r:
            dados = bytearray()
            descompactador = None
            primeiro = True
            async for bloco in r.aiter_bytes():
                if primeiro:
                    primeiro = False
                    if bloco[:2] == b"\x1f\x8b":
                        descompactador = zlib.decompressobj(16 + zlib.MAX_WBITS)
                if descompactador is not None:
                    bloco = descompactador.decompress(bloco, max_bytes - len(dados))
                dados += bloco
                if len(dados) >= max_bytes:
                    break
            return Resposta(r.status_code, str(r.url), r.headers, bytes(dados[:max_bytes]))

    # -- execução ----------------------------------------------------------
    async def rodar(self) -> tuple[SinaisCodigo, list[Pagina], str, str]:
        if "/" in self.dominio or "." not in self.dominio:
            self.status = "FORA_DO_AR"
            self.notas.append(f"Não é um domínio coletável: '{self.dominio}'")
            return self._resultado()
        self.cliente = self._novo_cliente()
        try:
            async with asyncio.timeout(config.TIMEOUT_URL):
                await self._etapas()
        except TimeoutError:
            self.notas.append(f"Tempo total de {config.TIMEOUT_URL} s esgotado; devolvidos os dados já coletados")
            if self.status is None:
                self.status = "FORA_DO_AR"
        except Exception as e:  # noqa: BLE001  (um bug não derruba o lote)
            self.erro_interno = True
            self.notas.append(f"Erro inesperado na coleta: {type(e).__name__}: {_resumo(e)}")
            if self.status is None:
                self.status = "FORA_DO_AR"
        finally:
            for t in self.tarefas:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*self.tarefas, return_exceptions=True)
            for c in self._clientes:
                await c.aclose()
        return self._resultado()

    async def _etapas(self) -> None:
        resp = await self._baixar_home()
        if resp is None:  # FORA_DO_AR já registrado
            await fontes.consultar_fontes(self.sinais, self.cliente, apenas=("tranco", "procon", "idade_dominio"))
            if any(m.startswith("RDAP: domínio") and "não registrado" in m for m in self.sinais.motivos):
                self.notas.append("RDAP: domínio não registrado")
            return

        status, motivo = classificar_home(resp.status, resp.cabecalhos, self._texto_rapido(resp),
                                          resp.texto(), urlsplit(resp.url).hostname or "")
        if status == "BLOQUEADO":
            pelo_navegador = await self._tentar_navegador(resp.url)
            if pelo_navegador is not None and pelo_navegador.status < 400:
                resp, status = pelo_navegador, None
                self.notas.append("Home obtida com navegador headless")
            else:
                self.status = "BLOQUEADO"
                self.notas.append(motivo)
                await fontes.consultar_fontes(self.sinais, self.cliente)  # ainda assim, as fontes externas
                return
        if status == "FORA_DO_AR":
            self.status = "FORA_DO_AR"
            self.notas.append(motivo)
            await fontes.consultar_fontes(self.sinais, self.cliente, apenas=("tranco", "procon", "idade_dominio"))
            return

        self.status = "OK"
        home = self._analisar(resp, tipo="home")
        base = f"{urlsplit(resp.url).scheme}://{urlsplit(resp.url).netloc}"
        t_sitemap = self._tarefa(self._sitemap(base))
        t_fontes = self._tarefa(fontes.consultar_fontes(self.sinais, self.cliente, nome=self.nome))
        t_cnpj = self._tarefa(self._cnpj()) if self.sinais.cnpj else None
        await self._paginas_internas(home, resp.url)
        if t_cnpj is None and self.sinais.cnpj:
            t_cnpj = self._tarefa(self._cnpj())
        await asyncio.gather(*(t for t in (t_sitemap, t_fontes, t_cnpj) if t))

    def _texto_rapido(self, resp: Resposta) -> str:
        try:
            return " ".join(BeautifulSoup(resp.texto()[:500_000], "lxml").get_text(" ").split())
        except Exception:  # noqa: BLE001
            return ""

    async def _baixar_home(self) -> Resposta | None:
        """Home do domínio (https, depois http). None = FORA_DO_AR registrado."""
        erros: dict[str, str] = {}
        for esquema in ("https", "http"):
            url = f"{esquema}://{self.host}/"
            try:
                return await self._baixar(url, MAX_BYTES_HTML)
            except httpx.TimeoutException:
                erros[esquema] = "timeout"
            except httpx.TooManyRedirects:
                self._fora_do_ar("Redirecionamentos em excesso na home")
                return None
            except httpx.ConnectError as e:
                if RE_DNS.search(str(e)):
                    self._fora_do_ar("DNS não resolve (domínio sem endereço)")
                    return None
                if not _eh_ssl(e):
                    # sem mensagem = o servidor aceitou e derrubou a conexão (reset)
                    erros[esquema] = (f"conexão falhou ({e})" if str(e).strip()
                                      else "conexão recusada ou encerrada pelo servidor")
                elif esquema == "https" and "local issuer" in str(e).lower():
                    # cadeia de certificado incompleta: o navegador completa sozinho e o site funciona
                    try:
                        self.cliente = self._novo_cliente(verificar_ssl=False)
                        resp = await self._baixar(url, MAX_BYTES_HTML)
                        self.notas.append("Cadeia do certificado SSL incompleta; coletado sem verificar o certificado")
                        return resp
                    except httpx.HTTPError as e2:
                        erros[esquema] = f"erro de SSL ({_resumo(e2)})"
                else:
                    erros[esquema] = "erro de SSL"
            except httpx.HTTPError as e:
                erros[esquema] = _resumo(e)

        if set(erros.values()) == {"timeout"}:
            self._fora_do_ar(f"Timeout de {config.TIMEOUT_HTTP} s em https e em http")
        elif erros.get("https", "").startswith("erro de SSL") and erros.get("http", "").startswith("erro de SSL"):
            self._fora_do_ar("Erro de SSL em https que se repete em http")
        elif len(set(erros.values())) == 1 and len(erros) == 2:
            self._fora_do_ar(f"{erros['https'][:1].upper()}{erros['https'][1:]} em https e em http")
        else:
            self._fora_do_ar("Sem resposta da home: " + "; ".join(f"{k} {v}" for k, v in erros.items()))
        return None

    def _fora_do_ar(self, motivo: str) -> None:
        self.status = "FORA_DO_AR"
        self.notas.append(motivo)

    async def _tentar_navegador(self, url: str) -> Resposta | None:
        """403/429: uma tentativa com navegador headless, se o playwright estiver instalado."""
        if not _playwright_disponivel():
            return None
        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as pw:
                navegador = await pw.chromium.launch(headless=True)
                try:
                    aba = await navegador.new_page(user_agent=config.USER_AGENT, locale="pt-BR")
                    r = await aba.goto(url, timeout=config.TIMEOUT_HTTP * 1000, wait_until="domcontentloaded")
                    html = await aba.content()
                    cabecalhos = httpx.Headers({"content-type": "text/html; charset=utf-8"})
                    return Resposta(r.status if r else 0, aba.url, cabecalhos, html.encode("utf-8"), html)
                finally:
                    await navegador.close()
        except Exception as e:  # noqa: BLE001
            self.sinais.motivos.append(f"navegador headless falhou: {_resumo(e)}")
            return None

    def _analisar(self, resp: Resposta, tipo: str) -> PaginaHTML:
        """Extrai do HTML tudo o que não depende de LLM e guarda a página."""
        html = resp.texto()
        pagina = analisar_html(html, resp.url)
        s = self.sinais
        self.paginas.append(Pagina(url=resp.url, texto=pagina.texto))
        s.paginas_coletadas.append(resp.url)

        cnpjs = extrair_cnpjs(pagina.texto) + cnpjs_jsonld(pagina.jsonld)
        if cnpjs and s.cnpj is None:
            s.cnpj_encontrado_no_site = True
            s.cnpj = DadosCNPJ(cnpj=cnpjs[0])
        redes, apps = redes_e_apps(pagina.links)
        s.redes_sociais += [r for r in redes if r not in s.redes_sociais]
        s.apps += [a for a in apps if a not in s.apps]
        s.avaliacoes += [a for a in avaliacoes_jsonld(pagina.jsonld, resp.url) if a not in s.avaliacoes]
        if tipo in ("home", "categoria"):
            self.precos += extrair_precos(pagina.texto)
            self.precos_ld += precos_jsonld(pagina.jsonld)

        if tipo == "home":
            s.site_coletado = True
            s.plataforma = detectar_plataforma(html, resp.cabecalhos)
            s.tem_carrinho = tem_carrinho(html.lower(), pagina.links)
            self.nome = pagina.nome_site
            host_final = urlsplit(resp.url).hostname or ""
            if _registrado(host_final) != _registrado(self.dominio):
                s.dominio_final = _sem_www(host_final)
                self.notas.append(f"Redireciona para outro domínio: {s.dominio_final}")
        return pagina

    async def _paginas_internas(self, home: PaginaHTML, url_home: str) -> None:
        escolhidas = escolher_paginas(home.links_menu + home.links, url_home)

        async def baixar(url: str):
            try:
                r = await self._baixar(url, MAX_BYTES_HTML)
            except httpx.HTTPError as e:
                self.sinais.motivos.append(f"página interna {url}: {_resumo(e)}")
                return None
            if r.status != 200:
                self.sinais.motivos.append(f"página interna {url}: HTTP {r.status}")
                return None
            return r

        respostas = await asyncio.gather(*(baixar(u) for u, _ in escolhidas))
        for (url, tipo), r in zip(escolhidas, respostas):   # ordem fixa: resultado determinístico
            if r is not None:
                self._analisar(r, tipo=tipo)

    async def _cnpj(self) -> None:
        await fontes.enriquecer_cnpj(self.sinais, self.sinais.cnpj.cnpj, self.cliente)

    async def _sitemap(self, base: str) -> None:
        """Conta URLs com cara de produto no sitemap (robots.txt -> Sitemap:, ou /sitemap.xml)."""
        candidatos = []
        try:
            r = await self._baixar(base + "/robots.txt", 300_000)
            if r.status == 200:
                for linha in r.texto().splitlines():
                    if linha.lower().startswith("sitemap:") and (u := linha.split(":", 1)[1].strip()):
                        candidatos.append(urljoin(base + "/", u))
        except httpx.HTTPError:
            pass
        fila = list(dict.fromkeys(candidatos or [base + "/sitemap.xml"]))
        vistos: set[str] = set()
        total, achou = 0, False
        while fila and len(vistos) < MAX_SITEMAPS and total < config.MAX_URLS_SITEMAP:
            url = fila.pop(0)
            if url in vistos:
                continue
            vistos.add(url)
            try:
                r = await self._baixar(url, MAX_BYTES_SITEMAP)
            except httpx.HTTPError:
                continue
            if r.status != 200 or b"<loc" not in r.conteudo.lower():
                continue
            achou = True
            locs = [m.decode("utf-8", "replace").strip() for m in _RE_LOC.findall(r.conteudo)]
            if b"<sitemapindex" in r.conteudo[:5000].lower():
                filhos = sorted(dict.fromkeys(locs), key=lambda u: 0 if RE_SITEMAP_PRODUTO.search(u) else 1)
                fila = filhos + fila
                continue
            todos_sao_produto = bool(RE_SITEMAP_PRODUTO.search(urlsplit(url).path))
            for loc in locs:
                if todos_sao_produto or RE_PRODUTO.search(urlsplit(loc).path):
                    total += 1
                    if total >= config.MAX_URLS_SITEMAP:
                        break
        if total:
            self.sinais.n_urls_produto = min(total, config.MAX_URLS_SITEMAP)
        else:  # zero vira "sem dado", nunca 0 (o padrão de URL pode não bater com a loja)
            self.sinais.motivos.append("sitemap sem URLs com padrão de produto" if achou
                                       else "sitemap não encontrado (robots.txt e /sitemap.xml)")

    def _resultado(self) -> tuple[SinaisCodigo, list[Pagina], str, str]:
        s = self.sinais
        # preços do texto (home e categoria); com menos de 5, usa a lista mais longa
        # entre o texto e as ofertas do JSON-LD
        precos = self.precos
        if len(precos) < MIN_PRECOS_TICKET and len(self.precos_ld) > len(precos):
            precos = self.precos_ld
        s.precos = precos[:200]
        s.ticket_mediano = ticket_mediano(precos)
        status = self.status or "FORA_DO_AR"
        notas = list(self.notas)
        if status == "OK":
            internas = len(self.paginas) - 1
            notas.insert(0, f"Home e {internas} página(s) interna(s) coletadas" if internas > 0 else "Home coletada")
        return s, cortar_paginas(self.paginas, config.MAX_CHARS_TEXTO), status, "; ".join(n for n in notas if n)


_RE_LOC = re.compile(rb"<loc>\s*(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?\s*</loc>", re.S | re.I)


# ---------------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------------

async def coletar(dominio: str, url_limpa: str, *, forcar: bool = False,
                  transporte: httpx.AsyncBaseTransport | None = None
                  ) -> tuple[SinaisCodigo, list[Pagina], str, str]:
    """Coleta um domínio. -> (sinais, paginas, status, motivo). Nunca levanta.

    `forcar` ignora o cache; `transporte` existe para os testes (httpx.MockTransport)."""
    if not forcar:
        em_cache = cache.ler(dominio)
        if em_cache is not None:
            return em_cache
    coleta = _Coleta(dominio, url_limpa, transporte)
    sinais, paginas, status, motivo = await coleta.rodar()
    if not coleta.erro_interno:  # erro de programa não vai para o cache: será tentado de novo
        try:
            cache.gravar(dominio, sinais, paginas, status, motivo)
        except Exception as e:  # noqa: BLE001
            sinais.motivos.append(f"cache não gravado: {_resumo(e)}")
    return sinais, paginas, status, motivo


async def coletar_varios(itens: list[tuple[str, str]], forcar: bool = False) -> list[dict]:
    """Coleta vários (dominio, url_limpa) em paralelo (até config.CONCORRENCIA)."""
    semaforo = asyncio.Semaphore(config.CONCORRENCIA)

    async def um(dominio: str, url: str) -> dict:
        async with semaforo:
            do_cache = not forcar and cache.ler(dominio) is not None
            inicio = time.monotonic()
            sinais, paginas, status, motivo = await coletar(dominio, url, forcar=forcar)
            return {"dominio": dominio, "sinais": sinais, "paginas": paginas, "status": status,
                    "motivo": motivo, "segundos": time.monotonic() - inicio, "cache": do_cache}

    return list(await asyncio.gather(*(um(d, u) for d, u in itens)))


def imprimir_conferencia(linhas: list[dict], titulo: str = "Coleta") -> None:
    """Tabela de conferência: status, plataforma, CNPJ, produtos, ticket, tranco, idade, tempo."""
    from rich.console import Console
    from rich.table import Table

    def fmt(x, casas=None):
        if x is None:
            return "-"
        return f"{x:.{casas}f}" if casas is not None else str(x)

    tabela = Table(title=titulo, show_lines=False)
    for coluna in ("domínio", "status", "plataforma", "CNPJ", "produtos", "ticket", "tranco",
                   "idade dom.", "tempo (s)", "cache", "motivo"):
        tabela.add_column(coluna, overflow="fold")
    for l in linhas:
        s: SinaisCodigo = l["sinais"]
        cnpj = "-"
        if s.cnpj:
            cnpj = s.cnpj.cnpj + (f" ({s.cnpj.situacao})" if s.cnpj.situacao else "")
        tabela.add_row(l["dominio"], l["status"], s.plataforma or "-", cnpj, fmt(s.n_urls_produto),
                       fmt(s.ticket_mediano, 2), fmt(s.tranco_rank), fmt(s.idade_dominio_anos, 1),
                       f"{l['segundos']:.1f}", "sim" if l["cache"] else "não", l["motivo"][:90])
    Console().print(tabela)


def main(argv: list[str] | None = None) -> int:
    from raiox.normalizar import normalizar_lote

    ap = argparse.ArgumentParser(prog="python -m raiox.coleta")
    ap.add_argument("urls", nargs="+", help="domínio ou URL de loja")
    ap.add_argument("--forcar", action="store_true", help="ignora o cache")
    args = ap.parse_args(argv)
    normalizadas = normalizar_lote(enumerate(args.urls, 1))
    for r in normalizadas:
        if r.status is not None:  # INVALIDA, DUPLICADO, REDE_SOCIAL: não há site para coletar
            print(f"{r.url_bruta}: {r.status} ({r.status_motivo})")
    itens = [(r.dominio, r.url_limpa) for r in normalizadas if r.status is None]
    imprimir_conferencia(asyncio.run(coletar_varios(itens, args.forcar)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
