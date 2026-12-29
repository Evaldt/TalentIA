"""Leads novos na planilha local: fórmulas, listas e cores estendidas, colunas
que faltavam, registro na aba urls e mescla das abas auxiliares por id."""
import shutil
from pathlib import Path

import openpyxl
import pytest

from raiox import config, planilha

ORIGINAL = Path(__file__).resolve().parent / "fixtures" / "Lead.xlsx"


@pytest.fixture
def xlsx(tmp_path, monkeypatch):
    copia = tmp_path / "Lead.xlsx"
    shutil.copy(ORIGINAL, copia)
    monkeypatch.setattr(config, "PLANILHA", copia)
    return copia


def _lead(caminho):
    ws = openpyxl.load_workbook(caminho)["lead"]
    return ws, {c.value: c.column for c in ws[1]}


def test_lead_novo_ganha_formulas_listas_e_cores(xlsx):
    ws, cab = _lead(xlsx)
    assert ws.cell(102, cab["fila"]).value is None          # a original para na linha 101
    original_an2 = ws.cell(2, cab["squad_final"]).value

    planilha.gravar_lead([{"id": 101, "url_bruta": "https://nova.com.br", "status": "OK"},
                          {"id": 102, "url_bruta": "https://outra.com.br", "status": "OK"}])

    ws, cab = _lead(xlsx)
    sf, fila = cab["squad_final"], cab["fila"]
    assert ws.cell(2, sf).value == original_an2               # linha existente intacta
    assert ws.cell(103, sf).value == \
        '=IF(AO103="PROIBIDO","Sem squad (proibido)",IF(AJ103<>"",AJ103,IF(AE103<>"",AE103,"")))'
    # a contagem da fila cobre todas as linhas, nas antigas e nas novas
    for linha in (2, 101, 103):
        f = ws.cell(linha, fila).value
        assert "COUNTIF($AP$2:$AP$103" in f and f"AP{linha}" in f
    # referência a outra aba não muda
    assert "regras_appmax!$A$33:$B$39" in ws.cell(103, cab["score_fila"]).value
    # listas de valores e formatação condicional até a nova última linha
    sqrefs = [str(dv.sqref) for dv in ws.data_validations.dataValidation]
    assert "F2:F103" in sqrefs and all("101" not in s for s in sqrefs)
    assert any("servico" in (dv.formula1 or "") for dv in ws.data_validations.dataValidation)
    assert {str(cf.sqref) for cf in ws.conditional_formatting} == {"AL2:AL103", "AO2:AO103", "AN2:AN103"}


def test_gravar_de_novo_nao_muda_as_formulas(xlsx):
    planilha.gravar_lead([{"id": 101, "url_bruta": "https://nova.com.br"}])
    ws, cab = _lead(xlsx)
    antes = [[c.value for c in linha] for linha in ws.iter_rows(min_col=cab["squad_final"])]
    planilha.gravar_lead([{"id": 101, "status_motivo": "de novo"}])
    ws, cab = _lead(xlsx)
    assert [[c.value for c in linha] for linha in ws.iter_rows(min_col=cab["squad_final"],
                                                               max_col=cab["fila"])] == \
        [linha[:4] for linha in antes]


def test_coluna_da_zona_que_falta_e_criada_no_fim(xlsx):
    ws, cab = _lead(xlsx)
    assert "C11 Percepção" not in cab
    n_cols = ws.max_column
    planilha.gravar_lead([{"id": 1, "C11 Percepção": 4, "pontos_atencao": "a · b", "produtos_fit": ""}])
    ws, cab = _lead(xlsx)
    assert cab["C11 Percepção"] == n_cols + 1 and cab["pontos_atencao"] == n_cols + 2
    assert cab["produtos_fit"] == n_cols + 3                  # criada mesmo vazia, na ordem da zona
    assert ws.cell(2, cab["C11 Percepção"]).value == 4
    assert cab["fila"] == 43                                  # colunas das fórmulas não se mexem
    assert planilha.ler_lead()[1]["C11 Percepção"] == 4


def test_novas_urls_entram_na_aba_urls_uma_vez(xlsx):
    planilha.gravar_lead([{"id": 101, "url_bruta": "https://nova.com.br"}],
                         novas_urls=[(101, "https://nova.com.br")])
    planilha.registrar_urls([(101, "https://nova.com.br"), (102, "@perfil")])
    urls = planilha.ler_urls()
    assert urls[-2:] == [(101, "https://nova.com.br"), (102, "@perfil")]
    assert len(urls) == 102 and len({i for i, _ in urls}) == 102


def test_mesclar_aba_troca_so_os_ids_pedidos(xlsx):
    cab = ["id", "dominio", "produto", "score_fit", "sinais_que_pesaram"]
    planilha.gravar_aba("fit_portfolio", cab, [[1, "a.com", "P1", 50, "x"], [1, "a.com", "P2", 40, "y"],
                                               [2, "b.com", "P1", 10, "z"]])
    planilha.mesclar_aba("fit_portfolio", cab, [[2, "b.com", "P1", 90, "novo"], [3, "c.com", "P1", 70, ""]],
                         {2, 3})
    ws = openpyxl.load_workbook(xlsx)["fit_portfolio"]
    linhas = [list(r) for r in ws.iter_rows(values_only=True)]
    assert linhas == [cab, [1, "a.com", "P1", 50, "x"], [1, "a.com", "P2", 40, "y"],
                      [2, "b.com", "P1", 90, "novo"], [3, "c.com", "P1", 70, None]]


def test_mesclar_aba_cria_a_aba_se_nao_existir(xlsx):
    planilha.mesclar_aba("aba_nova", ["id", "v"], [[7, "x"]], {7})
    ws = openpyxl.load_workbook(xlsx)["aba_nova"]
    assert [list(r) for r in ws.iter_rows(values_only=True)] == [["id", "v"], [7, "x"]]
