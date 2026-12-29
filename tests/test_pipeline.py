"""Testes da T5 (offline): pipeline, status final, timeout, fila e CLI em modo CSV."""
import asyncio
import csv
import types

import pytest

from raiox import __main__ as cli
from raiox import cache, coleta, config, extrator, pipeline, planilha, regras
from raiox.modelos import (Avaliacao, Canal, Complicador, DadosCNPJ, Evidencia, Expansao, Pagina,
                           Reputacao, Resultado, SinaisCodigo, SinaisLLM)

URL = "https://loja.com.br/"


def ev(trecho="trecho", url=URL):
    return Evidencia(trecho=trecho, url=url)


def sl_base(**kw) -> SinaisLLM:
    dados = dict(
        segmento="moda", segmento_prova=ev(), oferta_principal="roupas", fisico_ou_digital="fisico",
        recorrencia="nenhuma", recorrencia_prova=None, n_produtos_escrito=None,
        canais=[Canal(tipo="app", prova=ev()), Canal(tipo="lojas_fisicas", prova=ev())],
        meios_pagamento=["cartão", "pix"], parcelamento_max=10, pix_desconto_pct=None,
        cashback_fidelidade=None, sellers_terceiros=None,
        expansao=[Expansao(tipo="lancamento", prova=ev())], encolhimento=[],
        tem_variacoes=True, complicadores=[Complicador(tipo="personalizacao", prova=ev())],
        categorias_sensiveis=[], documentacao_joias=None, mostra_cnpj=True, mostra_endereco=True,
        mostra_politica_troca=True, mostra_contato=True, sinais_golpe=[], seguidores_escritos=None)
    dados.update(kw)
    return SinaisLLM(**dados)


def sc_base(**kw) -> SinaisCodigo:
    dados = dict(dominio="loja.com.br", site_coletado=True, tem_carrinho=True, plataforma="VTEX",
                 cnpj_encontrado_no_site=True, n_urls_produto=800, ticket_mediano=250.0,
                 precos=[200.0, 250.0, 300.0, 220.0, 280.0], tranco_rank=50_000,
                 idade_dominio_anos=8.0,
                 cnpj=DadosCNPJ(cnpj="11222333000181", situacao="ATIVA", data_abertura="2015-01-01",
                                porte="DEMAIS"),
                 reputacao=Reputacao(consultado=True, ra_selo="Bom", ra_url="https://ra/loja"))
    dados.update(kw)
    return SinaisCodigo(**dados)


def lead(id_=1, status=None, dominio="loja.com.br", **kw):
    return Resultado(id=id_, url_bruta=f"https://{dominio}", url_limpa=f"https://{dominio}",
                     dominio=dominio, tipo_url="home", status=status,
                     status_motivo="Normalizado; aguardando coleta", **kw)


PAGINAS = [Pagina(url=URL, texto="trecho de uma loja de roupas")]


@pytest.fixture
def ambiente(monkeypatch, tmp_path):
    """Sem rede, sem Claude, sem planilha real; caches em tmp_path."""
    estado = {"coleta": {}, "extrair": None, "chamadas_coleta": 0, "chamadas_llm": 0, "cache": {}}

    def ler(dominio):
        return estado["cache"].get(dominio)

    async def coletar(dominio, url, *, forcar=False, transporte=None):
        estado["chamadas_coleta"] += 1
        res = estado["coleta"].get(dominio)
        if callable(res):
            res = await res()
        return res

    async def extrair(dominio, paginas, plataforma, categorias=None, *, cliente=None, uso=None):
        estado["chamadas_llm"] += 1
        f = estado["extrair"]
        if f is None:
            return None, [], "Extração falhou: ANTHROPIC_API_KEY não configurada"
        return await f() if asyncio.iscoroutinefunction(f) else f()

    monkeypatch.setattr(cache, "ler", ler)
    monkeypatch.setattr(coleta, "coletar", coletar)
    monkeypatch.setattr(extrator, "extrair", extrair)
    monkeypatch.setattr(config, "DIR_SAIDA", tmp_path)
    monkeypatch.setattr(pipeline, "_modulo_percepcao", lambda: None)
    return estado


def rodar(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Status finais
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["DUPLICADO", "INVALIDA"])
def test_duplicado_e_invalida_voltam_como_estao(ambiente, status):
    r = lead(status=status, duplicado_de=1 if status == "DUPLICADO" else None)
    out = rodar(pipeline.processar(r, pipeline.Contexto()))
    assert out == r
    assert ambiente["chamadas_coleta"] == 0


def test_fora_do_ar_para_e_nao_tem_squad(ambiente):
    ambiente["coleta"]["loja.com.br"] = (SinaisCodigo(dominio="loja.com.br"), [], "FORA_DO_AR",
                                         "DNS não resolve (domínio sem endereço)")
    out = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    assert out.status == "FORA_DO_AR"
    assert out.status_motivo == "DNS não resolve (domínio sem endereço)"
    assert out.squad_sugerido is None and ambiente["chamadas_llm"] == 0


def test_ok_completo_com_extracao(ambiente):
    ambiente["coleta"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    ambiente["extrair"] = lambda: (sl_base(), [], "")
    out = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    assert out.status == "OK"
    assert out.cobertura >= 0.6
    assert out.squad_sugerido is not None
    assert "Home coletada" in out.status_motivo and "cobertura" in out.status_motivo
    assert out.segmento == "moda" and out.plataforma == "VTEX"


def test_extracao_falha_vira_ok_parcial_com_motivo(ambiente):
    ambiente["coleta"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    out = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    assert out.status == "OK_PARCIAL"  # sem Claude: C4, C7, C8, C9 e C11 vazios -> cobertura < 0,6
    assert out.cobertura < 0.6
    assert "ANTHROPIC_API_KEY" in out.status_motivo
    assert out.squad_sugerido is not None  # OK_PARCIAL entra na fila
    assert all(n.valor is None for c, n in out.notas.items() if c in ("C4", "C7", "C8", "C9", "C11"))


def test_bloqueado_com_fontes_suficientes_vira_ok_parcial(ambiente):
    sc = sc_base(site_coletado=False, plataforma=None, n_urls_produto=None, ticket_mediano=None,
                 precos=[], tem_carrinho=None)
    ambiente["coleta"]["loja.com.br"] = (sc, [], "BLOQUEADO", "Site respondeu 403 (anti-bot)")
    out = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    assert out.status == "OK_PARCIAL"
    assert out.status_motivo.startswith("Site bloqueou o robô (403); avaliado só com BrasilAPI, RDAP")
    assert "Tranco" in out.status_motivo
    assert ambiente["chamadas_llm"] == 0  # sem páginas, sem Claude


def test_bloqueado_sem_fontes_fica_fora_da_fila(ambiente):
    sc = SinaisCodigo(dominio="loja.com.br")
    ambiente["coleta"]["loja.com.br"] = (sc, [], "BLOQUEADO", "Site respondeu 429 (anti-bot)")
    out = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    assert out.status == "BLOQUEADO"
    assert "(429)" in out.status_motivo and "nenhuma fonte externa respondeu" in out.status_motivo
    assert out.squad_sugerido is None and out.squads_elegiveis == [] and out.produtos_fit == ""


def test_rede_social_nao_coleta_e_entra_na_fila(ambiente):
    r = Resultado(id=5, url_bruta="@lojinha", url_limpa="https://www.instagram.com/lojinha",
                  dominio="instagram.com/lojinha", tipo_url="handle", status="REDE_SOCIAL",
                  status_motivo="Só perfil @lojinha")
    out = rodar(pipeline.processar(r, pipeline.Contexto()))
    assert out.status == "REDE_SOCIAL"
    assert out.squad_sugerido is not None  # Long tail (fila), nunca Enterprise
    assert out.squad_sugerido != "Enterprise"
    assert ambiente["chamadas_coleta"] == 0


def test_timeout_da_coleta_interna_vira_ok_parcial(ambiente):
    motivo = "Home coletada; Tempo total de 25 s esgotado; devolvidos os dados já coletados"
    ambiente["coleta"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", motivo)
    ambiente["extrair"] = lambda: (sl_base(), [], "")
    out = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    assert out.status == "OK_PARCIAL"
    assert "esgotado" in out.status_motivo


# ---------------------------------------------------------------------------
# Trava da T4: segmento_prova None, descartes
# ---------------------------------------------------------------------------

def test_segmento_prova_none_nao_quebra_regras_nem_pipeline(ambiente):
    sl = sl_base(n_produtos_escrito=120, seguidores_escritos=50_000)
    sl.segmento_prova = None  # o que a trava faz quando o trecho do segmento não confere
    # direto nas regras (C1 por total escrito, C3 por seguidores, C8 e C9 sem complicador)
    sc = sc_base(n_urls_produto=None, tranco_rank=None)
    r = regras.avaliar(lead(status="OK"), sc, sl.model_copy(update={"complicadores": []}))
    assert r.notas["C1"].valor is not None and r.notas["C3"].valor is not None
    assert r.notas["C8"].valor is not None and r.notas["C9"].valor is not None
    # e pelo pipeline, com descartes
    ambiente["coleta"]["loja.com.br"] = (sc, PAGINAS, "OK", "Home coletada")
    descartes = ["segmento_prova descartado: trecho não encontrado no texto (segmento 'moda' mantido sem prova)"]
    ambiente["extrair"] = lambda: (sl, descartes, "")
    out = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    assert out.status in ("OK", "OK_PARCIAL")
    assert out.segmento == "moda"
    assert out.evidencias[-1] == "descartado: " + descartes[0]


def test_cache_llm_guarda_segmento_prova_none(ambiente):
    sl = sl_base()
    sl.segmento_prova = None
    pipeline.gravar_cache_llm("Loja.com.br", sl, ["x descartado: y"])
    lido, descartes = pipeline.ler_cache_llm("loja.com.br")
    assert lido.segmento_prova is None and lido.segmento == "moda"
    assert descartes == ["x descartado: y"]
    assert (config.DIR_SAIDA / "cache_llm.csv").exists()


# ---------------------------------------------------------------------------
# Percepção (T6 opcional)
# ---------------------------------------------------------------------------

def test_sem_percepcao_c11_vazio(ambiente):
    ambiente["coleta"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    ambiente["extrair"] = lambda: (sl_base(), [], "")
    out = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    assert out.notas["C11"].valor is None


def test_percepcao_c11_e_suspeitos_sobem_para_atencao(ambiente, monkeypatch):
    falso = types.SimpleNamespace(
        c11=lambda avals, reputacao=None: (4, {"evidencia": "C11: nota ponderada 4,2 em 30 avaliações"}),
        sinais_suspeitos=lambda avals, rep=None: ["[ATENCAO] Avaliações com baixa credibilidade: x (site)"])
    monkeypatch.setattr(pipeline, "_modulo_percepcao", lambda: falso)
    ambiente["coleta"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    ambiente["extrair"] = lambda: (sl_base(), [], "")
    out = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    assert out.notas["C11"].valor == 4
    assert out.notas["C11"].evidencia.startswith("C11: nota ponderada")
    assert out.nivel_risco_auto == "ATENCAO"
    assert any("baixa credibilidade" in a for a in out.alertas_risco)


def test_percepcao_que_levanta_nao_derruba(ambiente, monkeypatch):
    def explode(*a, **k):
        raise RuntimeError("bug na T6")
    monkeypatch.setattr(pipeline, "_modulo_percepcao",
                        lambda: types.SimpleNamespace(c11=explode, sinais_suspeitos=explode))
    ambiente["coleta"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    ambiente["extrair"] = lambda: (sl_base(), [], "")
    out = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    assert out.notas["C11"].valor is None
    assert "C11 falhou" in out.status_motivo


# ---------------------------------------------------------------------------
# Lote: timeout, erro isolado, ordem
# ---------------------------------------------------------------------------

def test_lote_timeout_e_erro_nao_derrubam(ambiente, monkeypatch):
    monkeypatch.setattr(config, "TIMEOUT_URL", 0.3)
    monkeypatch.setattr(config, "TIMEOUT_EXTRACAO", 0.3)
    monkeypatch.setattr(pipeline, "GRACA_COLETA", 0.1)

    async def lenta():
        await asyncio.sleep(5)
        return sl_base(), [], ""

    async def quebra():
        raise RuntimeError("bug na coleta")

    ambiente["coleta"]["lenta.com.br"] = (sc_base(dominio="lenta.com.br"), PAGINAS, "OK", "Home coletada")
    ambiente["coleta"]["quebra.com.br"] = quebra
    ambiente["coleta"]["ok.com.br"] = (sc_base(dominio="ok.com.br"), [], "FORA_DO_AR", "HTTP 500 na home")
    ambiente["extrair"] = lenta
    rs = [lead(1, dominio="lenta.com.br"), lead(2, dominio="quebra.com.br"),
          lead(3, dominio="ok.com.br"), lead(4, status="INVALIDA", dominio="x.example")]
    out = rodar(pipeline.processar_lote(rs, pipeline.Contexto()))
    assert [r.id for r in out] == [1, 2, 3, 4]
    assert out[0].status == "OK_PARCIAL" and "esgotado na etapa extraindo" in out[0].status_motivo
    assert out[0].notas["C1"].valor is not None  # o que já tinha foi pontuado
    assert "bug na coleta" in out[1].status_motivo and out[1].squad_sugerido is None
    assert out[2].status == "FORA_DO_AR"
    assert out[3].status == "INVALIDA"


def test_extracao_tem_limite_proprio_alem_da_coleta(ambiente, monkeypatch):
    """Coleta lenta (perto do limite dela) não tira a extração: cada etapa tem o seu limite."""
    monkeypatch.setattr(config, "TIMEOUT_URL", 0.4)
    monkeypatch.setattr(config, "TIMEOUT_EXTRACAO", 0.4)
    monkeypatch.setattr(pipeline, "GRACA_COLETA", 0.1)

    async def coleta_lenta():
        await asyncio.sleep(0.3)
        return sc_base(), PAGINAS, "OK", "Home coletada"

    async def extracao_lenta():
        await asyncio.sleep(0.3)
        return sl_base(), [], ""

    ambiente["coleta"]["loja.com.br"] = coleta_lenta
    ambiente["extrair"] = extracao_lenta
    ctx = pipeline.Contexto()
    out = rodar(pipeline.processar_lote([lead()], ctx))[0]  # 0,6 s no total > TIMEOUT_URL
    assert out.status == "OK", out.status_motivo
    assert out.notas["C8"].valor is not None            # veio da extração
    assert ctx.diagnostico[1]["extraiu"] and not ctx.diagnostico[1]["timeout"]


def test_extracao_que_estoura_diz_a_etapa_e_o_limite(ambiente, monkeypatch):
    monkeypatch.setattr(config, "TIMEOUT_EXTRACAO", 0.2)

    async def travada():
        await asyncio.sleep(5)

    ambiente["coleta"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    ambiente["extrair"] = travada
    ctx = pipeline.Contexto()
    out = rodar(pipeline.processar(lead(), ctx))
    assert out.status == "OK_PARCIAL"
    assert "Tempo de 0.2 s esgotado na etapa extraindo" in out.status_motivo
    assert ctx.diagnostico[1]["etapa_timeout"] == "extraindo"


def test_completar_pesos_poe_c11_padrao_sem_mexer_no_resto():
    da_planilha = {f"C{i}": {"potencial": 1, "enterprise": 1, "growth": 1, "digital": 1} for i in range(1, 11)}
    pesos = pipeline.completar_pesos(da_planilha)
    assert pesos["C11"] == {"potencial": 2, "enterprise": 1, "growth": 3, "digital": 3}
    assert pesos["C1"] == da_planilha["C1"] and "C11" not in da_planilha
    assert pipeline.completar_pesos(None) is None


def test_lote_timeout_sem_coleta_vira_fora_do_ar(ambiente, monkeypatch):
    monkeypatch.setattr(config, "TIMEOUT_URL", 0.2)
    monkeypatch.setattr(pipeline, "GRACA_COLETA", 0.1)

    async def travada():
        await asyncio.sleep(5)

    ambiente["coleta"]["loja.com.br"] = travada
    out = rodar(pipeline.processar_lote([lead()], pipeline.Contexto()))[0]
    assert out.status == "FORA_DO_AR" and "esgotado" in out.status_motivo


def test_offline_usa_so_caches(ambiente):
    ambiente["cache"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    pipeline.gravar_cache_llm("loja.com.br", sl_base(), [])
    ctx = pipeline.Contexto(offline=True)
    rs = [lead(1), lead(2, dominio="nunca.com.br")]
    out = rodar(pipeline.processar_lote(rs, ctx))
    assert ambiente["chamadas_coleta"] == 0 and ambiente["chamadas_llm"] == 0
    assert out[0].status == "OK" and out[0].notas["C8"].valor is not None
    assert ctx.sem_cache == {2}
    assert out[1].status is None and "Sem coleta no cache.csv" in out[1].status_motivo


def test_cache_da_coleta_reaproveita_extracao(ambiente):
    ambiente["cache"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    pipeline.gravar_cache_llm("loja.com.br", sl_base(), [])
    out = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    assert ambiente["chamadas_llm"] == 0 and out.status == "OK"


# ---------------------------------------------------------------------------
# Fila
# ---------------------------------------------------------------------------

def test_posicao_fila_conta_da_planilha_e_desempate():
    fatores = {"OK": 1.0, "ATENCAO": 0.8, "PROIBIDO": 0.0}
    rs = [
        Resultado(id=1, url_bruta="a", status="OK", score_potencial=3.0, nivel_risco_auto="OK", cobertura=0.7),
        Resultado(id=2, url_bruta="b", status="OK_PARCIAL", score_potencial=4.0, nivel_risco_auto="ATENCAO",
                  cobertura=0.5),  # 3,2
        Resultado(id=3, url_bruta="c", status="OK", score_potencial=3.0, nivel_risco_auto="OK", cobertura=0.9),
        Resultado(id=4, url_bruta="d", status="BLOQUEADO", score_potencial=5.0, nivel_risco_auto="OK"),
        Resultado(id=5, url_bruta="e", status="REDE_SOCIAL", score_potencial=3.0, nivel_risco_auto="OK",
                  cobertura=0.9),
        Resultado(id=6, url_bruta="f", status="OK", score_potencial=None),
    ]
    pos = pipeline.posicao_fila(rs, fatores)
    assert pos == {2: 1, 3: 2, 5: 3, 1: 4}
    assert pipeline.score_fila(rs[1], fatores) == pytest.approx(3.2)


def test_linhas_fit_so_na_fila(ambiente):
    ambiente["coleta"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    ambiente["extrair"] = lambda: (sl_base(), [], "")
    ok = rodar(pipeline.processar(lead(), pipeline.Contexto()))
    fora = lead(2, status="FORA_DO_AR")
    linhas = pipeline.linhas_fit([fora, ok])
    assert linhas and {ln[0] for ln in linhas} == {1}
    assert all(len(ln) == len(pipeline.COLUNAS_FIT) for ln in linhas)


# ---------------------------------------------------------------------------
# CLI: plano B em CSV
# ---------------------------------------------------------------------------

def _sem_planilha(monkeypatch):
    def indisponivel(*a, **k):
        raise planilha.PlanilhaIndisponivel("teste")
    for nome in ("ler_lead", "ler_urls", "proximo_id", "gravar_lead", "gravar_aba"):
        monkeypatch.setattr(planilha, nome, indisponivel)
    for nome in ("ler_pesos", "ler_fatores_risco", "ler_categorias_risco"):
        monkeypatch.setattr(planilha, nome, lambda: None)


def _ler_csv(caminho):
    with open(caminho, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_cli_url_planilha_indisponivel_grava_csv(ambiente, monkeypatch, tmp_path):
    _sem_planilha(monkeypatch)
    ambiente["coleta"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    ambiente["extrair"] = lambda: (sl_base(), [], "")
    assert cli.main(["https://www.loja.com.br/?utm_source=x"]) == 0
    linhas = _ler_csv(tmp_path / "raiox.csv")
    assert list(linhas[0].keys()) == config.ZONA_CODIGO
    assert linhas[0]["id"] == "1" and linhas[0]["status"] == "OK" and linhas[0]["squad_sugerido"]
    assert not set(linhas[0]) & planilha.COLUNAS_PROIBIDAS
    # segunda vez: mesmo domínio vira DUPLICADO do id 1, com id 2
    assert cli.main(["loja.com.br", "--sem-planilha"]) == 0
    linhas = _ler_csv(tmp_path / "raiox.csv")
    assert [l["id"] for l in linhas] == ["1", "2"]
    assert linhas[1]["status"] == "DUPLICADO" and linhas[1]["duplicado_de"] == "1"


def test_cli_lote_e_recalcular_por_csv(ambiente, monkeypatch, tmp_path):
    _sem_planilha(monkeypatch)
    urls = tmp_path / "urls.csv"
    urls.write_text("id,url_bruta\n1,https://loja.com.br\n2,www.loja.com.br/x\n3,https://a.example\n",
                    encoding="utf-8")
    ambiente["coleta"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    ambiente["extrair"] = lambda: (sl_base(), [], "")
    assert cli.main(["--lote", "--csv", str(urls), "--sem-planilha"]) == 0
    linhas = {l["id"]: l for l in _ler_csv(tmp_path / "raiox.csv")}
    assert linhas["1"]["status"] == "OK" and linhas["2"]["status"] == "DUPLICADO"
    assert linhas["3"]["status"] == "INVALIDA"
    assert (tmp_path / "fit_portfolio.csv").exists()

    # recalcular: sem rede nem Claude (contadores não mudam), a partir dos caches
    ambiente["cache"]["loja.com.br"] = (sc_base(), PAGINAS, "OK", "Home coletada")
    antes = (ambiente["chamadas_coleta"], ambiente["chamadas_llm"])
    (tmp_path / "raiox.csv").unlink()
    assert cli.main(["--recalcular", "--csv", str(urls)]) == 0  # planilha cai para CSV sozinha
    assert (ambiente["chamadas_coleta"], ambiente["chamadas_llm"]) == antes
    linhas = {l["id"]: l for l in _ler_csv(tmp_path / "raiox.csv")}
    assert linhas["1"]["status"] == "OK" and linhas["1"]["C8 Digital/recorrência"] != ""


def test_cli_exige_um_modo():
    with pytest.raises(SystemExit):
        cli.main([])
    with pytest.raises(SystemExit):
        cli.main(["x.com.br", "--lote"])


def test_linha_zona_nunca_tem_colunas_manuais():
    r = Resultado(id=1, url_bruta="x")
    assert set(cli.linha_zona(r)) <= set(config.ZONA_CODIGO)
    assert not set(cli.linha_zona(r)) & planilha.COLUNAS_PROIBIDAS


def test_avaliacao_c11_sem_modulo_real_importa_ou_none():
    # _modulo_percepcao nunca levanta: devolve o módulo ou None
    mod = pipeline._modulo_percepcao()
    assert mod is None or hasattr(mod, "c11")
