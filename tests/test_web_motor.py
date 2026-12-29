"""Testes offline do motor da interface (raiox/web/motor.py): URLs novas (uma ou
várias) pelo mesmo pipeline do terminal, ids reservados, gravação nas abas lead
e urls, plano B em CSV."""
import csv
import shutil
import time
from pathlib import Path

import openpyxl
import pytest

from raiox import cache, coleta, config, extrator, pipeline, planilha
from raiox.modelos import Pagina, Resultado, SinaisCodigo
from raiox.web import motor

ORIGINAL = Path(__file__).resolve().parent / "fixtures" / "Lead.xlsx"


@pytest.fixture
def leads_falsos(tmp_path, monkeypatch):
    """Aba lead e aba urls falsas com 2 leads; CSV de saída temporário."""
    leads = {1: {"url_bruta": "https://www.loja-a.com.br"}, 2: {"url_bruta": "lojab.com.br"}}
    monkeypatch.setattr(planilha, "ler_lead", lambda: leads)
    monkeypatch.setattr(planilha, "ler_urls", lambda: [(i, d["url_bruta"]) for i, d in leads.items()])
    monkeypatch.setattr(motor, "CSV_SAIDA", tmp_path / "raiox.csv")
    motor._em_andamento.clear()
    yield leads
    motor._em_andamento.clear()


@pytest.fixture
def sem_rede(tmp_path, monkeypatch):
    """Planilha = cópia da original; coleta e extração falsas; sem percepção."""
    copia = tmp_path / "Lead.xlsx"
    shutil.copy(ORIGINAL, copia)
    monkeypatch.setattr(config, "PLANILHA", copia)
    monkeypatch.setattr(config, "DIR_SAIDA", tmp_path)
    monkeypatch.setattr(motor, "CSV_SAIDA", tmp_path / "raiox.csv")
    monkeypatch.setattr(cache, "ler", lambda d: None)
    monkeypatch.setattr(pipeline, "_modulo_percepcao", lambda: None)
    chamadas = {"coleta": []}

    async def coletar(dominio, url, *, forcar=False, transporte=None):
        chamadas["coleta"].append(dominio)
        if dominio.startswith("sumiu"):
            return SinaisCodigo(dominio=dominio), [], "FORA_DO_AR", "DNS não resolve (domínio sem endereço)"
        return (SinaisCodigo(dominio=dominio, site_coletado=True, plataforma="Shopify", tem_carrinho=True,
                             n_urls_produto=300, ticket_mediano=120.0),
                [Pagina(url=f"https://{dominio}/", texto="Loja de roupas com frete grátis")], "OK", "Home coletada")

    async def extrair(*a, **k):
        return None, [], "Extração falhou: teste offline"

    monkeypatch.setattr(coleta, "coletar", coletar)
    monkeypatch.setattr(extrator, "extrair", extrair)
    motor._em_andamento.clear()
    yield {"xlsx": copia, "chamadas": chamadas}
    motor._em_andamento.clear()


def _esperar(g: motor.Gerenciador, tid: str, limite: float = 20.0) -> dict:
    fim = time.time() + limite
    while time.time() < fim:
        t = g.obter(tid)
        if t["estado"] in ("concluido", "erro"):
            return t
        time.sleep(0.05)
    raise AssertionError(f"trabalho {tid} não terminou: {g.obter(tid)}")


# ---------------------------------------------------------------------------
# Entradas
# ---------------------------------------------------------------------------

def test_separar_urls_aceita_texto_colado_e_lista():
    texto = " https://a.com.br\n\nb.com.br, c.com.br;d.com.br   @perfil \r\n"
    assert motor.separar_urls(texto) == ["https://a.com.br", "b.com.br", "c.com.br", "d.com.br", "@perfil"]
    assert motor.separar_urls(["  x.com ", "", "y.com"]) == ["x.com", "y.com"]
    assert motor.separar_urls(None) == []


def test_linha_com_espacos_que_nao_sao_enderecos_e_uma_entrada_so():
    assert motor.separar_urls("nao eh url nenhuma@\nloja.com.br") == ["nao eh url nenhuma@", "loja.com.br"]
    assert motor.separar_urls("Loja X   https://lojax.com.br") == ["Loja X https://lojax.com.br"]


def test_normalizar_nova_detecta_duplicado_e_reserva_ids(leads_falsos):
    a = motor.normalizar_nova("https://loja-a.com.br/?utm_source=x")
    assert (a.id, a.status, a.duplicado_de) == (3, "DUPLICADO", 1)
    b = motor.normalizar_nova("https://nova.com.br")
    c = motor.normalizar_nova("nova.com.br/produto")  # em andamento conta como existente
    assert b.id == 4 and c.id == 5
    assert c.status == "DUPLICADO" and c.duplicado_de == 4
    motor.liberar_ids([3, 4, 5])
    assert motor._em_andamento == {}


def test_varias_novas_entre_si_e_contra_a_aba_urls(leads_falsos, monkeypatch):
    urls_aba = [(1, "https://www.loja-a.com.br"), (2, "lojab.com.br"), (7, "https://so-na-aba-urls.com.br")]
    monkeypatch.setattr(planilha, "ler_urls", lambda: urls_aba)
    rs = motor.normalizar_novas(["https://x.com.br", "lojab.com.br/produto", "x.com.br/a", "so-na-aba-urls.com.br"])
    assert [r.id for r in rs] == [8, 9, 10, 11]                  # depois do maior id de lead e urls
    assert [r.status for r in rs] == [None, "DUPLICADO", "DUPLICADO", "DUPLICADO"]
    assert [r.duplicado_de for r in rs] == [None, 2, 8, 7]


def test_normalizar_existente_pega_o_lead_pelo_id(leads_falsos):
    r = motor.normalizar_existente(2)
    assert r.id == 2 and r.dominio == "lojab.com.br"
    with pytest.raises(KeyError):
        motor.normalizar_existente(99)


# ---------------------------------------------------------------------------
# Fluxo completo (offline) numa cópia da planilha
# ---------------------------------------------------------------------------

def test_varias_urls_vao_para_lead_e_urls_com_ids_novos(sem_rede):
    id1_url = planilha.ler_urls()[0][1]
    g = motor.Gerenciador()
    tid = g.processar_urls(["https://www.nova-loja.com.br", id1_url, "https://sumiu-loja.com.br"],
                           "planilha", False)
    t = _esperar(g, tid)
    assert t["estado"] == "concluido", t["erro"] or t["log"]
    assert t["tipo"] == "urls" and (t["prontos"], t["total"]) == (3, 3)
    por_id = {i["id"]: i for i in t["itens"]}
    assert set(por_id) == {101, 102, 103}
    assert por_id[101]["status"] == "OK_PARCIAL"       # sem extração: cobertura abaixo do mínimo
    assert por_id[102]["status"] == "DUPLICADO" and por_id[102]["duplicado_de"] == 1
    assert por_id[103]["status"] == "FORA_DO_AR"
    assert sem_rede["chamadas"]["coleta"] == ["nova-loja.com.br", "sumiu-loja.com.br"]  # duplicado não coleta
    assert "abas lead, urls, fit_portfolio" in t["destino"]

    lead = planilha.ler_lead()
    assert lead[101]["dominio"] == "nova-loja.com.br" and lead[101]["plataforma"] == "Shopify"
    assert lead[101]["squad_sugerido"] and lead[103]["squad_sugerido"] is None
    assert planilha.ler_urls()[-3:] == [(101, "https://www.nova-loja.com.br"), (102, id1_url),
                                        (103, "https://sumiu-loja.com.br")]
    ws = openpyxl.load_workbook(sem_rede["xlsx"])["lead"]
    cab = {c.value: c.column for c in ws[1]}
    assert ws.cell(104, cab["fila"]).value.startswith('=IF(AP104=""')      # fórmula estendida
    fit = [list(r) for r in openpyxl.load_workbook(sem_rede["xlsx"])["fit_portfolio"].iter_rows(values_only=True)]
    assert any(l[0] == 101 for l in fit[1:]) and not any(l[0] in (102, 103) for l in fit[1:])

    cartao = g.cartao(tid, 101)
    assert cartao["linha"]["id"] == 101 and cartao["sinais"]["plataforma"] == "Shopify"
    assert cartao["diagnostico"]["motivo_llm"] == "Extração falhou: teste offline"
    assert motor._em_andamento == {}                    # ids liberados depois de gravar


def test_uma_url_mostra_as_etapas(sem_rede):
    g = motor.Gerenciador()
    t = _esperar(g, g.processar_urls(["https://www.nova-loja.com.br"], "planilha", False))
    assert t["tipo"] == "url" and t["descricao"] == "nova-loja.com.br (id 101)"
    etapas = {e["chave"]: e for e in t["etapas"]}
    assert etapas["coletando"]["estado"] == "ok"
    assert etapas["extraindo"]["estado"] == "aviso" and "teste offline" in etapas["extraindo"]["detalhe"]
    assert etapas["percepcao"]["estado"] == "ok" and etapas["pontuando"]["estado"] == "ok"
    assert etapas["gravando"]["estado"] == "ok"
    assert t["resultado"]["linha"]["status"] == "OK_PARCIAL"


def test_destino_csv_nao_mexe_na_planilha(sem_rede):
    antes = sem_rede["xlsx"].read_bytes()
    g = motor.Gerenciador()
    t = _esperar(g, g.processar_urls(["nova-loja.com.br"], "csv", False))
    assert t["destino"].startswith("CSV") and sem_rede["xlsx"].read_bytes() == antes
    with open(motor.CSV_SAIDA, encoding="utf-8-sig") as f:
        assert [l["id"] for l in csv.DictReader(f)] == ["101"]


def test_mais_urls_que_o_limite_e_recusado():
    with pytest.raises(ValueError, match="No máximo"):
        motor.Gerenciador().processar_urls([f"loja{i}.com.br" for i in range(motor.MAX_URLS_POR_ENVIO + 1)],
                                           "csv", False)


# ---------------------------------------------------------------------------
# Gravação e etapas
# ---------------------------------------------------------------------------

def test_gravar_csv_atualiza_por_id(leads_falsos):
    r = motor.normalizar_nova("https://nova.com.br")
    motor.gravar([r], "csv")
    r.status_motivo = "mudou"
    motor.gravar([r], "csv")
    with open(motor.CSV_SAIDA, encoding="utf-8-sig") as f:
        linhas = list(csv.DictReader(f))
    assert len(linhas) == 1 and linhas[0]["status_motivo"] == "mudou"


def test_gravar_cai_para_csv_se_planilha_falhar(leads_falsos, monkeypatch):
    def falha(*_a, **_k):
        raise planilha.PlanilhaIndisponivel("arquivo aberto no Excel")
    monkeypatch.setattr(planilha, "gravar_lead", falha)
    r = motor.normalizar_nova("https://nova.com.br")
    onde = motor.gravar([r], "planilha", novas_urls=[(r.id, r.url_bruta)])
    assert "planilha indisponível" in onde and motor.CSV_SAIDA.exists()


def test_etapas_do_lead_explicam_cada_caso():
    dup = Resultado(id=5, url_bruta="x", status="DUPLICADO", duplicado_de=2)
    assert motor.etapas_do_lead(dup, {})["coletando"] == ("pulado", "duplicado do id 2")
    fora = Resultado(id=6, url_bruta="x", status="FORA_DO_AR")
    e = motor.etapas_do_lead(fora, {"status_coleta": "FORA_DO_AR", "motivo_coleta": "DNS não resolve"})
    assert e["coletando"] == ("erro", "DNS não resolve") and e["extraindo"][0] == "pulado"
    ok = Resultado(id=7, url_bruta="x", status="OK", squad_sugerido="Growth", score_potencial=3.5)
    e = motor.etapas_do_lead(ok, {"status_coleta": "OK", "do_cache": True, "n_paginas": 4, "extraiu": True,
                                  "descartes": ["canais[0]"], "c11": 4, "suspeitos": []})
    assert e["coletando"] == ("ok", "site coletado (cache) · 4 página(s)")
    assert e["extraindo"] == ("ok", "sinais extraídos · 1 trecho(s) descartado(s) pela trava")
    assert e["percepcao"] == ("ok", "C11 = 4") and e["pontuando"] == ("ok", "squad Growth · potencial 3,50")
    lento = motor.etapas_do_lead(ok, {"status_coleta": "OK", "etapa_timeout": "extraindo"})
    assert lento["extraindo"][0] == "aviso" and f"{config.TIMEOUT_EXTRACAO} s" in lento["extraindo"][1]


def test_estado_tasks_le_o_json():
    info = motor.estado_tasks()
    ids = [t["id"] for t in info["tasks"]]
    assert ids[:2] == ["T0", "T1"]
    assert all(t["situacao"] in {"concluida", "parcial", "pendente"} for t in info["tasks"])


def test_lead_que_saiu_da_fila_perde_a_linha_da_percepcao(monkeypatch):
    import asyncio
    import types

    async def sem_retratos(resultados, ctx, usar_llm=None):
        return None
    monkeypatch.setattr(pipeline, "linhas_percepcao", sem_retratos)
    monkeypatch.setattr(pipeline, "_modulo_percepcao", lambda: types.SimpleNamespace(COLUNAS_PERCEPCAO=["id", "c11"]))
    r = Resultado(id=107, url_bruta="x", status="BLOQUEADO")
    avulsa = asyncio.run(motor.abas_auxiliares([r], pipeline.Contexto()))
    assert ("percepcao", ["id", "c11"], []) in avulsa             # mescla vazia apaga a linha antiga
    lote = asyncio.run(motor.abas_auxiliares([r], pipeline.Contexto(), lote=True))
    assert [nome for nome, _, _ in lote] == ["fit_portfolio"]      # lote não zera a aba
