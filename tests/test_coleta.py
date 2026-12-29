"""Testes offline da coleta (T2): regex de CNPJ e preços, extração do HTML,
cache e um coletar() inteiro sobre httpx.MockTransport (sem rede).

Verificação manual (com rede), fora do pytest:
    python -m raiox.coleta kabum.com.br alura.com.br sallve.com.br ...   # 1ª: coleta
    python -m raiox.coleta kabum.com.br alura.com.br sallve.com.br ...   # 2ª: coluna cache = sim
"""
import asyncio

import httpx
import pytest

from raiox import cache, coleta, fontes
from raiox.coleta import (
    analisar_html, avaliacoes_jsonld, classificar_home, cnpj_valido, cortar_paginas,
    detectar_plataforma, escolher_paginas, extrair_cnpjs, extrair_precos, redes_e_apps,
    ticket_mediano,
)
from raiox.modelos import Pagina, SinaisCodigo


# ---------------------------------------------------------------------------
# CNPJ
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cnpj", [
    "11.222.333/0001-81", "11222333000181",
    "12.ABC.345/01DE-35", "12ABC34501DE35",          # alfanumérico (Receita, jul/2026)
])
def test_cnpj_valido(cnpj):
    assert cnpj_valido(cnpj)


@pytest.mark.parametrize("cnpj", [
    "11.222.333/0001-82",       # 2º verificador errado
    "11.222.333/0001-71",       # 1º verificador errado
    "00.000.000/0000-00", "11.111.111/1111-11",      # repetidos
    "12.ABC.345/01DE-36",       # alfanumérico com verificador errado
    "12.ABC.345/01DE-3A",       # verificador nunca é letra
    "1122233300018",            # 13 caracteres
])
def test_cnpj_invalido(cnpj):
    assert not cnpj_valido(cnpj)


def test_extrair_cnpj_formatado_no_rodape():
    texto = "© 2025 Loja Exemplo LTDA - 11.222.333/0001-81 - Rua A, 10 - São Paulo/SP"
    assert extrair_cnpjs(texto) == ["11222333000181"]


def test_extrair_cnpj_sem_pontuacao_so_perto_da_palavra():
    assert extrair_cnpjs("CNPJ: 11222333000181") == ["11222333000181"]
    # 14 dígitos soltos (código de barras, SKU) não contam, mesmo com DV válido
    assert extrair_cnpjs("Código 11222333000181 do produto") == []


def test_extrair_cnpj_alfanumerico():
    assert extrair_cnpjs("Razão social X, CNPJ 12.ABC.345/01DE-35") == ["12ABC34501DE35"]


def test_extrair_cnpj_ignora_invalido_e_repetido():
    texto = "CNPJ 11.222.333/0001-82. CNPJ 11.222.333/0001-81 e de novo 11.222.333/0001-81"
    assert extrair_cnpjs(texto) == ["11222333000181"]


def test_cnpj_no_jsonld():
    html = ('<html><head><script type="application/ld+json">'
            '{"@type":"Organization","taxID":"11.222.333/0001-81"}</script></head><body>x</body></html>')
    assert coleta.cnpjs_jsonld(analisar_html(html, "https://a.com.br/").jsonld) == ["11222333000181"]


# ---------------------------------------------------------------------------
# Preços
# ---------------------------------------------------------------------------

def test_precos_basicos_e_milhar():
    assert extrair_precos("Tênis R$ 1.299,00 Meia R$9,90 Geladeira R$ 12.345,67") == [1299.0, 9.9, 12345.67]


def test_precos_no_formato_americano_nao_sao_cortados():
    # texto real de ferramentaskennedy.com.br: antes saía R$ 9,10 e R$ 5,11 (ticket de R$ 7)
    texto = ("Ref.: 220255 - 44 % R$9,100.30 R$5,111.10 em 10 x de R$511.11 s/juros ou R$4,855.54 "
             "em 5 x de R$971.11 já com 5 % off OU R$4,599.99 Parafuso R$12.90")
    assert extrair_precos(texto) == [9100.30, 5111.10, 4855.54, 4599.99, 12.90]


def test_preco_nao_corta_numero_no_meio():
    assert extrair_precos("R$ 1.234 R$ 10,999 R$ 5,00") == [5.0]


@pytest.mark.parametrize("texto", [
    "ou 10x de R$ 29,90", "12x R$ 10,00 sem juros", "em até 6 x de R$ 49,90", "3X DE R$ 33,30",
])
def test_precos_ignora_parcela(texto):
    assert extrair_precos(texto) == []


@pytest.mark.parametrize("texto", [
    "Frete R$ 15,00", "Frete: R$ 15,00", "frete fixo de R$ 9,90", "Frete grátis acima de R$ 199,00",
    "Economize R$ 50,00", "cashback de R$ 10,00", "compras a partir de R$ 99,00",
])
def test_precos_ignora_frete_e_corte(texto):
    assert extrair_precos(texto) == []


def test_precos_parcela_nao_vaza_para_o_produto_seguinte():
    texto = "Camiseta R$ 59,90 ou 10x de R$ 5,99 Calça R$ 89,90"
    assert extrair_precos(texto) == [59.9, 89.9]


def test_precos_frete_solto_nao_descarta_preco_seguinte():
    # "frete grátis" no meio do texto, longe do "R$": o preço da calça vale
    texto = "Camiseta R$ 59,90 Frete grátis Calça R$ 89,90"
    assert extrair_precos(texto) == [59.9, 89.9]


def test_precos_vitrine_completa():
    texto = ("Camiseta R$ 59,90 ou 10x de R$ 5,99 Frete grátis Calça R$ 89,90 "
             "Frete: R$ 15,00 Frete grátis acima de R$ 199,00 Tênis R$ 1.299,00 12x R$ 108,25 sem juros")
    assert extrair_precos(texto) == [59.9, 89.9, 1299.0]


def test_ticket_mediano_so_com_5_precos():
    assert ticket_mediano([10.0, 20.0, 30.0, 40.0]) is None
    assert ticket_mediano([10.0, 20.0, 30.0, 40.0, 1000.0]) == 30.0
    assert ticket_mediano([10.0, 20.0, 30.0, 40.0, 50.0, 60.0]) == 35.0


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

def test_plataforma():
    assert detectar_plataforma('<script src="https://cdn.shopify.com/a.js"></script>'
                               '<script>Shopify.theme={}</script>') == "Shopify"
    assert detectar_plataforma('<img src="https://loja.vteximg.com.br/x.png">', {"x-vtex-cache": "1"}) == "VTEX"
    assert detectar_plataforma("<p>Parceiro VTEX</p>") == coleta.PLATAFORMA_DESCONHECIDA  # menção solta
    assert detectar_plataforma("<html>nada</html>") == coleta.PLATAFORMA_DESCONHECIDA


def test_texto_visivel_e_links():
    html = """<html><head><style>.a{}</style><script>var x=1</script></head><body>
      <nav><a href="/institucional/quem-somos">Quem somos</a></nav>
      <noscript>ative o js</noscript><svg><text>ícone</text></svg>
      <p>Bem   vindo</p>
      <a href="https://www.instagram.com/loja/">ig</a>
      <a href="https://www.facebook.com/sharer/sharer.php?u=x">compartilhar</a>
      <a href="https://apps.apple.com/br/app/loja/id1">iOS</a>
      <a href="https://play.google.com/store/apps/details?id=br.loja">Android</a>
    </body></html>"""
    p = analisar_html(html, "https://loja.com.br/")
    assert "Bem vindo" in p.texto
    assert "var x" not in p.texto and "ative o js" not in p.texto and "ícone" not in p.texto
    redes, apps = redes_e_apps(p.links)
    assert redes == ["https://instagram.com/loja"]
    assert len(apps) == 2
    assert p.links_menu[0][0] == "https://loja.com.br/institucional/quem-somos"


def test_avaliacao_jsonld():
    html = ('<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"Product",'
            '"aggregateRating":{"@type":"AggregateRating","ratingValue":"4,6","reviewCount":"1234"}}]}</script>')
    av = avaliacoes_jsonld(analisar_html(html, "https://a.com.br/").jsonld, "https://a.com.br/")
    assert len(av) == 1
    assert av[0].fonte == "jsonld" and av[0].agregado and av[0].nota == 4.6 and av[0].n_agregado == 1234


def test_escolher_paginas():
    links = [("https://loja.com.br/minha-conta", "Minha conta"),
             ("https://loja.com.br/politica-de-privacidade", "Privacidade"),
             ("https://loja.com.br/institucional/quem-somos", "Quem somos"),
             ("https://loja.com.br/feminino", "Feminino"),
             ("https://outra.com/sobre", "Sobre")]
    assert escolher_paginas(links, "https://loja.com.br/") == [
        ("https://loja.com.br/institucional/quem-somos", "institucional"),
        ("https://loja.com.br/feminino", "categoria")]
    links.append(("https://loja.com.br/nossas-lojas", "Nossas lojas"))
    assert escolher_paginas(links, "https://loja.com.br/")[1] == ("https://loja.com.br/nossas-lojas", "lojas")


def test_classificar_home():
    h = httpx.Headers({})
    assert classificar_home(403, h, "", "", "a.com.br") == ("BLOQUEADO", "Site respondeu 403 (anti-bot)")
    assert classificar_home(503, h, "", "", "a.com.br")[0] == "FORA_DO_AR"
    assert classificar_home(200, h, "This domain may be for sale", "", "a.com.br") == ("FORA_DO_AR", "Domínio estacionado")
    assert classificar_home(200, h, "", "", "www.hugedomains.com")[0] == "FORA_DO_AR"
    assert classificar_home(200, h, "Loja " * 1000, "", "a.com.br") == (None, "")


def test_redirecionar_para_desafio_anti_bot_e_bloqueado():
    h = httpx.Headers({})
    # camicado.com.br -> validate.perfdrive.com (Radware): antes a página do captcha virava a "home"
    st, motivo = classificar_home(200, h, "Loja " * 1000, "", "validate.perfdrive.com")
    assert st == "BLOQUEADO" and "validate.perfdrive.com" in motivo
    assert classificar_home(200, h, "", "", "geo.captcha-delivery.com")[0] == "BLOQUEADO"    # DataDome
    html_incapsula = '<html><script src="/_Incapsula_Resource?SWJIYLWA=1"></script></html>'
    assert classificar_home(200, h, "", html_incapsula, "loja.com.br")[0] == "BLOQUEADO"
    # o script do DataDome numa página normal (longa) não é desafio
    html_normal = '<script src="https://js.datadome.co/tags.js"></script>'
    assert classificar_home(200, h, "Loja " * 1000, html_normal, "loja.com.br") == (None, "")


def test_cortar_paginas_proporcional():
    paginas = [Pagina(url="a", texto="x" * 3000), Pagina(url="b", texto="y" * 1000)]
    cortadas = cortar_paginas(paginas, 2000)
    assert [len(p.texto) for p in cortadas] == [1500, 500]


# ---------------------------------------------------------------------------
# Cache e coletar() completo, sem rede
# ---------------------------------------------------------------------------

@pytest.fixture
def cache_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "ARQUIVO", tmp_path / "cache.csv")
    monkeypatch.setattr(fontes.config, "TRANCO_CSV", tmp_path / "nao_existe_tranco.csv")
    monkeypatch.setattr(fontes.config, "PROCON_CSV", tmp_path / "nao_existe_procon.csv")
    return tmp_path / "cache.csv"


def test_cache_grava_le_e_sobrescreve(cache_tmp):
    assert cache.ler("a.com.br") is None
    s = SinaisCodigo(dominio="a.com.br", plataforma="VTEX")
    cache.gravar("a.com.br", s, [Pagina(url="https://a.com.br/", texto="olá, \"mundo\"\n")], "OK", "Home coletada")
    cache.gravar("b.com.br", SinaisCodigo(dominio="b.com.br"), [], "FORA_DO_AR", "DNS não resolve")
    sinais, paginas, status, motivo = cache.ler("A.com.br")
    assert sinais.plataforma == "VTEX" and paginas[0].texto == "olá, \"mundo\"\n" and status == "OK"
    cache.gravar("a.com.br", s, [], "BLOQUEADO", "x")
    assert cache.ler("a.com.br")[2] == "BLOQUEADO"
    assert cache.ler("b.com.br")[2] == "FORA_DO_AR"   # falha também fica no cache


HOME = """<html><head><meta property="og:site_name" content="Loja Teste">
<script src="https://cdn.shopify.com/s/a.js"></script><script>Shopify.theme = {}</script>
<script type="application/ld+json">{"@type":"Product","aggregateRating":{"ratingValue":4.8,"reviewCount":50}}</script>
</head><body><header><a href="/pages/quem-somos">Quem somos</a></header>
<a href="/collections/camisetas">Camisetas</a> <a href="/cart">Carrinho</a>
<a href="https://instagram.com/lojateste">Instagram</a>
<p>Camiseta R$ 59,90 ou 10x de R$ 5,99</p><p>Calça R$ 89,90</p><p>Boné R$ 39,90</p>
<p>Frete grátis acima de R$ 199,00</p></body></html>"""
SOBRE = "<html><body><h1>Quem somos</h1><p>Loja Teste LTDA CNPJ 11.222.333/0001-81</p></body></html>"
CATEGORIA = "<html><body><p>Meia R$ 19,90</p><p>Jaqueta R$ 299,90</p><p>Bermuda R$ 79,90</p></body></html>"
ROBOTS = "User-agent: *\nSitemap: https://lojateste.com.br/sitemap.xml\n"
SITEMAP_INDEX = ("<sitemapindex><sitemap><loc>https://lojateste.com.br/sitemap_products_1.xml</loc></sitemap>"
                 "<sitemap><loc>https://lojateste.com.br/sitemap_pages_1.xml</loc></sitemap></sitemapindex>")
SITEMAP_PRODUTOS = "<urlset>" + "".join(
    f"<url><loc>https://lojateste.com.br/products/p{i}</loc></url>" for i in range(42)) + "</urlset>"


def _transporte(chamadas: list):
    rotas = {
        "/": HOME, "/pages/quem-somos": SOBRE, "/collections/camisetas": CATEGORIA, "/robots.txt": ROBOTS,
        "/sitemap.xml": SITEMAP_INDEX, "/sitemap_products_1.xml": SITEMAP_PRODUTOS,
    }

    def responder(req: httpx.Request) -> httpx.Response:
        chamadas.append(str(req.url))
        if req.url.host.endswith("lojateste.com.br") and req.url.path in rotas:
            return httpx.Response(200, text=rotas[req.url.path], headers={"content-type": "text/html; charset=utf-8"})
        return httpx.Response(404, text="")  # BrasilAPI, RDAP, Wayback, Reclame Aqui: sem dado
    return httpx.MockTransport(responder)


def test_coletar_completo_offline_e_cache(cache_tmp):
    chamadas: list = []
    sinais, paginas, status, motivo = asyncio.run(
        coleta.coletar("lojateste.com.br", "https://lojateste.com.br/", transporte=_transporte(chamadas)))
    assert status == "OK", motivo
    assert sinais.site_coletado and sinais.plataforma == "Shopify" and sinais.tem_carrinho
    assert sinais.cnpj_encontrado_no_site and sinais.cnpj.cnpj == "11222333000181"
    assert sinais.n_urls_produto == 42
    assert sinais.precos == [59.9, 89.9, 39.9, 19.9, 299.9, 79.9]
    assert sinais.ticket_mediano == 69.9
    assert sinais.redes_sociais == ["https://instagram.com/lojateste"]
    assert sinais.avaliacoes[0].nota == 4.8
    assert len(paginas) == 3
    # fontes ausentes viram motivo, sem exceção
    assert any("tranco.csv ausente" in m for m in sinais.motivos)
    assert any("procon.csv ausente" in m for m in sinais.motivos)

    # 2ª execução: vem do cache, sem nenhuma requisição
    chamadas.clear()
    de_novo = asyncio.run(coleta.coletar("lojateste.com.br", "https://lojateste.com.br/",
                                         transporte=_transporte(chamadas)))
    assert chamadas == []
    assert de_novo[0].model_dump() == sinais.model_dump() and de_novo[2:] == (status, motivo)


def test_coletar_dns_vira_fora_do_ar(cache_tmp):
    def responder(req):
        if req.url.host.endswith("naoexiste.com.br"):
            raise httpx.ConnectError("[Errno -2] Name or service not known", request=req)
        return httpx.Response(404)
    _, _, status, motivo = asyncio.run(coleta.coletar("naoexiste.com.br", "https://naoexiste.com.br/",
                                                      transporte=httpx.MockTransport(responder)))
    assert status == "FORA_DO_AR" and "DNS" in motivo
    assert cache.ler("naoexiste.com.br")[2] == "FORA_DO_AR"


def test_coletar_403_vira_bloqueado_e_roda_fontes(cache_tmp, monkeypatch):
    monkeypatch.setattr(coleta, "_playwright_disponivel", lambda: False)

    def responder(req):
        if req.url.host.endswith("bloqueia.com.br"):
            return httpx.Response(403, text="Forbidden")
        if "rdap" in req.url.host:
            return httpx.Response(200, json={"events": [{"eventAction": "registration",
                                                         "eventDate": "2010-01-01T00:00:00Z"}]})
        return httpx.Response(404)
    sinais, _, status, motivo = asyncio.run(coleta.coletar("bloqueia.com.br", "https://bloqueia.com.br/",
                                                           transporte=httpx.MockTransport(responder)))
    assert status == "BLOQUEADO" and motivo == "Site respondeu 403 (anti-bot)"
    assert sinais.idade_dominio_anos and sinais.idade_dominio_anos > 15


def test_fontes_nunca_levantam():
    def explode(req):
        raise httpx.ConnectError("sem rede", request=req)

    async def rodar():
        async with httpx.AsyncClient(transport=httpx.MockTransport(explode)) as c:
            return await asyncio.gather(fontes.cnpj_brasilapi("11222333000181", c), fontes.idade_dominio("a.com.br", c),
                                        fontes.idade_site("a.com.br", c), fontes.reputacao("a.com.br", "A", c))
    (d1, m1), (d2, m2), (d3, m3), (rep, m4) = asyncio.run(rodar())
    assert d1 is None and d2 is None and d3 is None and not rep.consultado
    assert all(m for m in (m1, m2, m3, m4))


@pytest.fixture(autouse=True)
def _zera_bloqueios(monkeypatch):
    """As flags "não insistir nesta execução" não podem vazar de um teste para outro."""
    monkeypatch.setattr(fontes, "_ra_bloqueado", False)
    monkeypatch.setattr(fontes, "_rdap_br_bloqueado", False)


def test_reclame_aqui_usa_selo_do_periodo_principal_e_guarda_reclamacoes():
    # JSON embutido com aspas escapadas e histórico de períodos com selos diferentes
    q = "&#34;"
    pagina = (
        f'<script>{{{q}reputation{q}:[{{{q}main{q}:false,{q}status{q}:{q}RA1000{q}}}],'
        f'{q}currentReputation{q}:{{{q}main{q}:true,{q}type{q}:{q}SIX_MONTHS{q},{q}status{q}:{q}GOOD{q},'
        f'{q}statusDescription{q}:{{{q}label{q}:{q}Boa{q}}}}}}}</script>'
        '<a href="/loja/produto-nao-entregue-apos-30-dias_abc/">Produto não entregue após 30 dias</a>'
        '<a href="/loja/produto-nao-entregue-apos-30-dias_abc/">Ler reclamação completa</a>'
        '<a href="/outra/x_1/">Reclamação de outra empresa qualquer</a>')
    selo, sem, reclamacoes = fontes.ler_pagina_ra(pagina, "https://www.reclameaqui.com.br/empresa/loja/")
    assert selo == "Bom" and not sem
    assert [(a.fonte, a.texto) for a in reclamacoes] == [("reclame_aqui", "Produto não entregue após 30 dias")]
    assert reclamacoes[0].url == "https://www.reclameaqui.com.br/loja/produto-nao-entregue-apos-30-dias_abc/"


def test_rdap_br_negado_nao_insiste():
    chamadas = []

    def responder(req):
        chamadas.append(req.url.host)
        return httpx.Response(403, headers={"Nicbr-Permission-Denied": "1"})

    async def rodar():
        async with httpx.AsyncClient(transport=httpx.MockTransport(responder)) as c:
            return [await fontes.idade_dominio(d, c) for d in ("a.com.br", "b.com.br")]
    (v1, m1), (v2, m2) = asyncio.run(rodar())
    assert v1 is None and v2 is None and "403" in m1 and "não consultado" in m2
    assert chamadas == ["rdap.registro.br"]
