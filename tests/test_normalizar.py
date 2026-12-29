"""Testes offline da etapa 1 (normalização) sobre as 100 URLs reais."""
from collections import Counter
from pathlib import Path

import pytest

from raiox import config
from raiox.normalizar import casa_handle, ler_csv, linhas_etapa1, normalizar_lote

CSV = Path(__file__).resolve().parent.parent / "dados" / "urls.csv"


@pytest.fixture(scope="module")
def res():
    return {r.id: r for r in normalizar_lote(ler_csv(CSV))}


def test_csv_tem_100_linhas():
    assert len(ler_csv(CSV)) == 100


@pytest.mark.parametrize("id_, url_limpa, dominio, tipo", [
    (5, "https://www.marisa.com.br", "marisa.com.br", "home"),
    (1, "https://www.magazineluiza.com.br", "magazineluiza.com.br", "home"),
    (32, "https://maxtitanium.com.br", "maxtitanium.com.br", "home"),
    (20, "https://www.hopelingerie.com.br", "hopelingerie.com.br", "home"),
    (18, "https://melissa.com.br", "melissa.com.br", "home"),
    (83, None, "loja.goodvibres.com.br", None),
    (7, None, "electrolux.com.br", "pagina_interna"),
    (99, "https://minha-loja.invalid/produto?id=1", None, None),
])
def test_limpeza(res, id_, url_limpa, dominio, tipo):
    r = res[id_]
    if url_limpa is not None:
        assert r.url_limpa == url_limpa
    if dominio is not None:
        assert r.dominio == dominio
    if tipo is not None:
        assert r.tipo_url == tipo


@pytest.mark.parametrize("id_, original, tipo", [
    (84, 1, "rede_social"),
    (85, 26, "rede_social"),
    (86, 28, "handle"),
    (87, 15, "email"),
    (88, 3, "home"),
    (89, 39, "pagina_interna"),
    (90, 11, "home"),
])
def test_duplicados(res, id_, original, tipo):
    r = res[id_]
    assert r.status == "DUPLICADO"
    assert r.duplicado_de == original
    assert r.tipo_url == tipo
    assert str(original) in r.status_motivo


def test_email_dominio(res):
    assert res[87].dominio == "insiderstore.com.br"


@pytest.mark.parametrize("id_", [98, 99])
def test_invalidas(res, id_):
    assert res[id_].status == "INVALIDA"
    assert "reservado" in res[id_].status_motivo


def test_totais(res):
    cont = Counter(r.status for r in res.values())
    assert cont["DUPLICADO"] == 7
    assert cont["INVALIDA"] == 2
    dup = {i for i, r in res.items() if r.status == "DUPLICADO"}
    assert dup == {84, 85, 86, 87, 88, 89, 90}


def test_resto_aguarda_coleta(res):
    for r in res.values():
        if r.status is None:
            assert r.status_motivo == "Normalizado; aguardando coleta"
            assert r.url_limpa.startswith("https://")
            assert r.dominio and "#" not in r.url_limpa and "utm_" not in r.url_limpa


def test_deterministico():
    a = linhas_etapa1(normalizar_lote(ler_csv(CSV)))
    b = linhas_etapa1(normalizar_lote(list(reversed(ler_csv(CSV)))))
    assert a == b


def test_linhas_so_zona_codigo():
    for ln in linhas_etapa1(normalizar_lote(ler_csv(CSV))):
        assert list(ln) == config.ZONA_CODIGO[:8]


def test_handle_sem_par_vira_rede_social():
    r = normalizar_lote([(1, "https://www.kabum.com.br"), (2, "@lojinhadamaria")])[1]
    assert r.status == "REDE_SOCIAL" and r.tipo_url == "handle"


def test_casa_handle():
    assert casa_handle("magazineluiza", "magazineluiza.com.br")
    assert casa_handle("oboticario", "boticario.com.br")
    assert casa_handle("sallve", "sallve.com.br")
    assert not casa_handle("abc", "abcdef.com.br")      # menor com menos de 5 letras


def test_gravar_lead_recusa_coluna_fora_da_zona():
    from raiox import planilha
    with pytest.raises(ValueError):
        planilha.gravar_lead([{"id": 1, "squad_manual": "Growth"}])
    with pytest.raises(ValueError):
        planilha.gravar_lead([{"id": 1, "coluna_inventada": 1}])



# ---------------------------------------------------------------------------
# planilha.py sobre uma cópia temporária da planilha original (tests/fixtures/Lead.xlsx)
# (os testes nunca gravam no arquivo do time)
# ---------------------------------------------------------------------------

# Cópia fixa da planilha original: planilhas/Lead.xlsx é o arquivo de trabalho
# (o lote e a interface gravam nele), então os testes não podem depender dele.
LEAD_XLSX = Path(__file__).resolve().parent / "fixtures" / "Lead.xlsx"
COLUNAS_FINAIS = ["squad_manual", "risco_manual", "motivo_revisao", "revisado_por",
                  "squad_final", "risco_final", "score_fila", "fila"]


@pytest.fixture
def planilha_tmp(tmp_path, monkeypatch):
    import shutil
    copia = tmp_path / "Lead.xlsx"
    shutil.copy(LEAD_XLSX, copia)
    monkeypatch.setattr(config, "PLANILHA", copia)
    return copia


def _celulas_lead(caminho, colunas):
    """{(linha, coluna): valor} das colunas pedidas, com as fórmulas como texto."""
    import openpyxl
    ws = openpyxl.load_workbook(caminho)["lead"]
    cab = {c.value: c.column for c in ws[1]}
    return {(r, n): ws.cell(r, cab[n]).value
            for r in range(1, ws.max_row + 1) for n in colunas if n in cab}


def test_ler_urls_da_planilha_igual_ao_csv(planilha_tmp):
    from raiox import planilha
    assert planilha.ler_urls() == ler_csv(CSV)


def test_gravar_lead_so_zona_codigo(planilha_tmp):
    import openpyxl
    from raiox import planilha
    antes = _celulas_lead(planilha_tmp, COLUNAS_FINAIS)
    n_validacoes = len(openpyxl.load_workbook(planilha_tmp)["lead"].data_validations.dataValidation)

    planilha.gravar_lead(linhas_etapa1(normalizar_lote(planilha.ler_urls())))

    assert _celulas_lead(planilha_tmp, COLUNAS_FINAIS) == antes      # fórmulas e revisão intactas
    ws = openpyxl.load_workbook(planilha_tmp)["lead"]
    assert len(ws.data_validations.dataValidation) == n_validacoes   # listas de valores mantidas
    lead = planilha.ler_lead()
    assert len(lead) == 100
    cont = Counter(l["status"] for l in lead.values())
    assert cont["DUPLICADO"] == 7 and cont["INVALIDA"] == 2 and cont[None] == 91
    assert lead[84]["duplicado_de"] == 1 and isinstance(lead[84]["duplicado_de"], (int, float))
    assert lead[5]["url_limpa"] == "https://www.marisa.com.br"
    assert lead[1]["duplicado_de"] is None                           # vazio = célula em branco


def test_gravar_lead_duas_vezes_da_o_mesmo(planilha_tmp):
    from raiox import planilha
    linhas = linhas_etapa1(normalizar_lote(planilha.ler_urls()))
    planilha.gravar_lead(linhas)
    primeira = _celulas_lead(planilha_tmp, config.ZONA_CODIGO[:8])
    planilha.gravar_lead(linhas)
    assert _celulas_lead(planilha_tmp, config.ZONA_CODIGO[:8]) == primeira


def test_gravar_lead_id_novo_vai_para_o_fim(planilha_tmp):
    from raiox import planilha
    planilha.gravar_lead([{"id": 101, "url_bruta": "@lojanova", "status": "REDE_SOCIAL"},
                          {"id": 2, "url_limpa": "https://www.americanas.com.br"}])
    lead = planilha.ler_lead()
    assert lead[101]["url_bruta"] == "@lojanova" and lead[101]["status"] == "REDE_SOCIAL"
    assert lead[2]["url_limpa"] == "https://www.americanas.com.br"
    assert planilha.proximo_id() == 102
    celulas = _celulas_lead(planilha_tmp, ["id"])
    assert celulas[(102, "id")] == 101 and celulas[(3, "id")] == 2


def test_texto_com_igual_nao_vira_formula(planilha_tmp):
    import openpyxl
    from raiox import planilha
    planilha.gravar_lead([{"id": 1, "status_motivo": "=1+1 \x0b"}])
    ws = openpyxl.load_workbook(planilha_tmp)["lead"]
    cab = {c.value: c.column for c in ws[1]}
    celula = ws.cell(2, cab["status_motivo"])
    assert celula.value == "=1+1 " and celula.data_type == "s"       # caractere de controle removido


def test_arquivo_aberto_no_excel_vira_planilha_indisponivel(planilha_tmp, monkeypatch):
    from raiox import planilha

    def bloqueado(*_):
        raise PermissionError("arquivo em uso")
    monkeypatch.setattr(planilha.os, "replace", bloqueado)
    with pytest.raises(planilha.PlanilhaIndisponivel, match="aberto"):
        planilha.gravar_lead([{"id": 1, "status_motivo": "x"}])
    assert [p.name for p in planilha_tmp.parent.iterdir()] == ["Lead.xlsx"]  # sem temporário largado


def test_arquivo_ausente_vira_planilha_indisponivel(tmp_path, monkeypatch):
    from raiox import planilha
    monkeypatch.setattr(config, "PLANILHA", tmp_path / "nao_existe.xlsx")
    with pytest.raises(planilha.PlanilhaIndisponivel):
        planilha.ler_urls()
    assert planilha.ler_pesos() is None


def test_gravar_aba_cria_e_substitui(planilha_tmp):
    import openpyxl
    from raiox import planilha
    planilha.gravar_aba("fit_portfolio", ["id", "produto", "score"], [[1, "Assinaturas", 80], [2, "Pagamentos", 40]])
    planilha.gravar_aba("fit_portfolio", ["id", "produto", "score"], [[3, "Antifraude", 55]])
    ws = openpyxl.load_workbook(planilha_tmp)["fit_portfolio"]
    assert [list(r) for r in ws.iter_rows(values_only=True)] == [["id", "produto", "score"], [3, "Antifraude", 55]]


def test_ler_tabelas_da_planilha_real(planilha_tmp):
    from raiox import planilha
    pesos = planilha.ler_pesos()
    assert {f"C{i}" for i in range(1, 11)} <= set(pesos)
    assert all(set(p) == {"potencial", "enterprise", "growth", "digital"} for p in pesos.values())
    assert set(planilha.ler_fatores_risco()) == set(config.FATORES_RISCO_PADRAO)
    cats = planilha.ler_categorias_risco()
    assert cats and {c["nivel"] for c in cats} <= {"PROIBIDO", "RESTRITO", "ATENCAO", "ZONA_CINZENTA"}
    assert any(c["termos"] for c in cats)


_CRITERIOS_PESOS = [
    ["Critérios de avaliação do lead e pesos"], [],
    ["Código", "Critério", "O que mede", "Peso Potencial", "Peso Enterprise", "Peso Growth", "Peso Digital"],
    ["C1", "Tamanho do catálogo", "x", 3, 4, 2, 0],
    ["C10", "Reputação", "x", 3, 1, 1, 1],
    ["Soma", 24, 29, 22, 16],
]
_REGRAS = [
    ["Regras da Appmax"], [],
    ["Categoria", "Nível", "Sinais / termos a procurar no site", "Ação"],
    ["Armas", "PROIBIDO", "réplica de arma, munição, 'primeira linha'", "Sai da fila"],
    ["Ódio", "PROIBIDO", "—", "Sai da fila"],
    [],
    ["Nível de risco e fator sobre o potencial"],
    ["Nível de risco", "Fator", "Significado"],
    ["OK", 1, "x"], ["ATENCAO", "0,8", "x"], ["PROIBIDO", 0, "x"],
    [],
    ["Status", "Entra na fila?"],
]


def test_ler_tabelas_auxiliares(monkeypatch):
    from raiox import planilha
    tabelas = {"criterios_pesos": _CRITERIOS_PESOS, "regras_appmax": _REGRAS}
    monkeypatch.setattr(planilha, "_valores", lambda chave: tabelas[chave])
    assert planilha.ler_pesos() == {
        "C1": {"potencial": 3.0, "enterprise": 4.0, "growth": 2.0, "digital": 0.0},
        "C10": {"potencial": 3.0, "enterprise": 1.0, "growth": 1.0, "digital": 1.0},
    }
    assert planilha.ler_fatores_risco() == {"OK": 1.0, "ATENCAO": 0.8, "PROIBIDO": 0.0}
    cats = planilha.ler_categorias_risco()
    assert [c["categoria"] for c in cats] == ["Armas", "Ódio"]
    assert cats[0]["termos"] == ["réplica de arma", "munição", "primeira linha"]
    assert cats[1]["termos"] == []


def test_leituras_auxiliares_falham_para_none(monkeypatch):
    from raiox import planilha

    def falha(chave):
        raise planilha.PlanilhaIndisponivel("arquivo ausente")
    monkeypatch.setattr(planilha, "_valores", falha)
    assert planilha.ler_pesos() is None
    assert planilha.ler_fatores_risco() is None
    assert planilha.ler_categorias_risco() is None
