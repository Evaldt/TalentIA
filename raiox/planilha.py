"""Acesso à planilha "Lead" local (planilhas/Lead.xlsx), a fonte da verdade.

O caminho vem de config.PLANILHA (variável RAIOX_PLANILHA no .env para trocar).

Regras:
- Colunas sempre pelo nome do cabeçalho (linha 1), nunca pela letra.
- Linhas sempre casadas pelo id, nunca pela posição.
- O código só escreve nas colunas de config.ZONA_CODIGO (nunca na revisão
  manual nem nas fórmulas finais).
- Cada gravação abre o arquivo uma vez e salva uma vez (o "lote"), de forma
  atômica: grava num temporário e troca, para não corromper o .xlsx.
- Qualquer falha de leitura/gravação vira PlanilhaIndisponivel (o pipeline
  cai para CSV). Arquivo aberto no Excel impede a gravação no Windows.

Atenção: o openpyxl não calcula fórmulas. Depois que o código salva, as
colunas de fórmula (squad_final, risco_final, score_fila, fila) só têm valor
quando o arquivo for aberto e salvo no Excel ou LibreOffice (o arquivo já pede
recálculo ao abrir). Até lá, ler_lead() devolve None nessas colunas.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

from raiox import config

COLUNAS_PROIBIDAS = {"squad_manual", "risco_manual", "motivo_revisao", "revisado_por",
                     "squad_final", "risco_final", "score_fila", "fila"}
MAX_CHARS_CELULA = 32767  # limite do Excel


class PlanilhaIndisponivel(Exception):
    """Falha ao ler ou gravar a planilha (arquivo ausente, aberto no Excel, aba ausente...)."""


# ---------------------------------------------------------------------------
# Arquivo e utilitários
# ---------------------------------------------------------------------------

def _caminho() -> Path:
    return Path(config.PLANILHA)


def _carregar(somente_valores: bool):
    """somente_valores=True lê os valores (cache das fórmulas); False mantém as
    fórmulas e é o único modo usado para gravar."""
    try:
        import openpyxl
        return openpyxl.load_workbook(_caminho(), data_only=somente_valores)
    except Exception as e:  # noqa: BLE001
        raise PlanilhaIndisponivel(f"Não abriu {_caminho()}: {e}") from e


def _aba(wb, chave: str):
    titulo = config.ABAS.get(chave, chave)
    if titulo not in wb.sheetnames:
        raise PlanilhaIndisponivel(f"Aba '{titulo}' não existe em {_caminho().name}")
    return wb[titulo]


def _valores(chave: str) -> list[list[Any]]:
    """Todas as linhas de uma aba, como listas de valores."""
    ws = _aba(_carregar(True), chave)
    return [list(linha) for linha in ws.iter_rows(values_only=True)]


def _salvar(wb) -> None:
    destino = _caminho()
    wb.calculation.fullCalcOnLoad = True   # Excel/LibreOffice recalculam ao abrir
    fd, tmp = tempfile.mkstemp(prefix=".lead-", suffix=".xlsx", dir=destino.parent)
    os.close(fd)
    try:
        wb.save(tmp)
        os.replace(tmp, destino)
    except PermissionError as e:
        raise PlanilhaIndisponivel(
            f"Não gravou {destino.name}: o arquivo está aberto em outro programa "
            f"(feche o Excel e rode de novo)") from e
    except Exception as e:  # noqa: BLE001
        raise PlanilhaIndisponivel(f"Não gravou {destino.name}: {e}") from e
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _texto(x: Any) -> str:
    return "" if x is None else str(x).strip()


def _num(x: Any) -> float | None:
    """Número vindo da planilha (aceita '0,8' e '1.234,5' por segurança)."""
    if isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    t = _texto(x)
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _id(x: Any) -> int | None:
    n = _num(x)
    return int(n) if n is not None and n == int(n) else None


def _escrever(celula, valor: Any) -> None:
    """Grava um valor: vazio vira célula em branco; número segue número;
    texto que começa com '=' continua texto (não vira fórmula)."""
    if valor is None or valor == "":
        celula.value = None
        return
    if isinstance(valor, str):
        from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
        valor = ILLEGAL_CHARACTERS_RE.sub("", valor)[:MAX_CHARS_CELULA]
    celula.value = valor
    if isinstance(valor, str) and valor.startswith("="):
        celula.data_type = "s"


def _cabecalho_e_ids(valores: list[list[Any]]) -> tuple[dict[str, int], dict[int, int], int]:
    """-> (nome da coluna -> índice 0, id -> número da linha 1-based, última linha com id)."""
    if not valores:
        raise PlanilhaIndisponivel("Aba lead sem cabeçalho")
    cab = {_texto(n): i for i, n in enumerate(valores[0]) if _texto(n)}
    if "id" not in cab:
        raise PlanilhaIndisponivel("Aba lead sem coluna 'id' no cabeçalho")
    ci = cab["id"]
    linhas, ultima = {}, 1
    for num, linha in enumerate(valores[1:], start=2):
        i = _id(linha[ci]) if ci < len(linha) else None
        if i is not None:
            linhas.setdefault(i, num)
            ultima = num
    return cab, linhas, ultima


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------

def ler_urls() -> list[tuple[int, str]]:
    """Aba urls -> [(id, url_bruta)], na ordem de id."""
    valores = _valores("urls")
    if not valores:
        return []
    cab = {_texto(n): i for i, n in enumerate(valores[0])}
    if "id" not in cab or "url_bruta" not in cab:
        raise PlanilhaIndisponivel("Aba urls sem colunas id/url_bruta")
    saida = []
    for linha in valores[1:]:
        i = _id(linha[cab["id"]]) if cab["id"] < len(linha) else None
        url = _texto(linha[cab["url_bruta"]]) if cab["url_bruta"] < len(linha) else ""
        if i is not None:
            saida.append((i, url))
    return sorted(saida)


def ler_lead() -> dict[int, dict[str, Any]]:
    """Aba lead -> {id: {nome da coluna: valor}}. Célula vazia -> None."""
    valores = _valores("lead")
    cab, linhas, _ = _cabecalho_e_ids(valores)
    saida = {}
    for i, num in linhas.items():
        linha = valores[num - 1]
        saida[i] = {nome: (linha[idx] if idx < len(linha) else None) for nome, idx in cab.items()}
    return saida


def proximo_id() -> int:
    ids = ler_lead().keys()
    return (max(ids) if ids else 0) + 1


def _achar_tabela(valores: list[list[Any]], primeiro: str) -> int | None:
    """Índice da linha cujo valor na coluna A é `primeiro`."""
    for idx, linha in enumerate(valores):
        if linha and _texto(linha[0]) == primeiro:
            return idx
    return None


def ler_pesos() -> dict[str, dict[str, float]] | None:
    """Aba criterios_pesos -> {"C1": {"potencial": 3.0, ...}, ...}. Falha -> None."""
    try:
        valores = _valores("criterios_pesos")
        ini = _achar_tabela(valores, "Código")
        if ini is None:
            return None
        cab = {_texto(n): i for i, n in enumerate(valores[ini])}
        perfis = {"potencial": "Peso Potencial", "enterprise": "Peso Enterprise",
                  "growth": "Peso Growth", "digital": "Peso Digital"}
        if any(nome not in cab for nome in perfis.values()):
            return None
        pesos: dict[str, dict[str, float]] = {}
        for linha in valores[ini + 1:]:
            cod = _texto(linha[0]) if linha else ""
            if not re.fullmatch(r"C(1[01]|[1-9])", cod):
                continue
            vals = {}
            for perfil, nome in perfis.items():
                n = _num(linha[cab[nome]]) if cab[nome] < len(linha) else None
                if n is None:
                    break
                vals[perfil] = n
            else:
                pesos[cod] = vals
        return pesos or None
    except Exception as e:  # noqa: BLE001
        print(f"[planilha] ler_pesos falhou: {e}", file=sys.stderr)
        return None


def ler_fatores_risco() -> dict[str, float] | None:
    """Tabela 'Nível de risco | Fator' da aba regras_appmax. Falha -> None."""
    try:
        valores = _valores("regras_appmax")
        ini = _achar_tabela(valores, "Nível de risco")
        if ini is None:
            return None
        cab = {_texto(n): i for i, n in enumerate(valores[ini])}
        if "Fator" not in cab:
            return None
        fatores = {}
        for linha in valores[ini + 1:]:
            nivel = _texto(linha[0]) if linha else ""
            if not nivel:
                break
            f = _num(linha[cab["Fator"]]) if cab["Fator"] < len(linha) else None
            if f is not None:
                fatores[nivel] = f
        return fatores or None
    except Exception as e:  # noqa: BLE001
        print(f"[planilha] ler_fatores_risco falhou: {e}", file=sys.stderr)
        return None


def _separar_termos(texto: str) -> list[str]:
    termos = []
    for t in re.split(r"[,;]", texto):
        t = t.strip().strip("'\"“”‘’").strip()
        if t and t not in {"—", "-"}:
            termos.append(t)
    return termos


def ler_categorias_risco() -> list[dict] | None:
    """Tabela 'Categoria | Nível | Sinais / termos...' da aba regras_appmax.

    -> [{"categoria", "nivel", "termos": [str], "termos_texto": str, "acao": str}]
    """
    try:
        valores = _valores("regras_appmax")
        ini = _achar_tabela(valores, "Categoria")
        if ini is None:
            return None
        cab = {_texto(n): i for i, n in enumerate(valores[ini])}
        col_termos = next((i for n, i in cab.items() if n.startswith("Sinais")), None)
        if "Nível" not in cab or col_termos is None:
            return None

        def cel(linha, idx):
            return _texto(linha[idx]) if idx is not None and idx < len(linha) else ""

        cats = []
        for linha in valores[ini + 1:]:
            categoria = cel(linha, 0)
            if not categoria:
                break
            texto = cel(linha, col_termos)
            cats.append({"categoria": categoria, "nivel": cel(linha, cab["Nível"]),
                         "termos": _separar_termos(texto), "termos_texto": texto,
                         "acao": cel(linha, cab.get("Ação"))})
        return cats or None
    except Exception as e:  # noqa: BLE001
        print(f"[planilha] ler_categorias_risco falhou: {e}", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------
# Escrita
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Estrutura da aba lead para leads novos (id além dos 100 originais)
# ---------------------------------------------------------------------------

# Intervalo absoluto que começa na linha 2 da própria aba, como $AP$2:$AP$101 na
# contagem da fila (não pega referências a outras abas, como regras_appmax!$A$33).
_INTERVALO_DA_COLUNA = re.compile(r"(?<![!\w$])(\$[A-Z]{1,3}\$2:\$[A-Z]{1,3}\$)(\d+)")


def _ampliar_intervalo(sqref: Any, ate: int) -> str:
    """'E2:E101 AJ2:AJ101' -> 'E2:E{ate} AJ2:AJ{ate}'. Só cresce, e só os que começam na linha 2."""
    partes = []
    for p in str(sqref).split():
        m = re.fullmatch(r"([A-Z]{1,3})2:([A-Z]{1,3})(\d+)", p)
        if m and int(m.group(3)) < ate:
            p = f"{m.group(1)}2:{m.group(2)}{ate}"
        partes.append(p)
    return " ".join(partes)


def _garantir_colunas(ws, cab: dict[str, int], nomes: list[str]) -> list[str]:
    """Cria as colunas da zona do código que a aba ainda não tem (C11 Percepção,
    pontos_atencao, produtos_fit), no fim do cabeçalho: no meio deslocaria as
    colunas que as fórmulas usam (o openpyxl não ajusta fórmulas). Atualiza `cab`."""
    from copy import copy

    from openpyxl.utils import get_column_letter
    ultima = max(cab.values()) + 1            # 1-based
    estilo = ws.cell(row=1, column=ultima)
    criadas = []
    for nome in nomes:
        ultima += 1
        cel = ws.cell(row=1, column=ultima)
        cel.value = nome
        if estilo.has_style:
            cel._style = copy(estilo._style)
        ws.column_dimensions[get_column_letter(ultima)].width = 30
        cab[nome] = ultima - 1
        criadas.append(nome)
    return criadas


def _estender_lead(ws, ate: int) -> None:
    """Deixa as linhas 2..ate com o que a planilha original só tem até a linha 101:
    fórmulas finais (squad_final, risco_final, score_fila, fila), listas de valores
    e formatação condicional. Fórmula só entra em célula vazia, copiada da linha 2
    com as referências ajustadas (como arrastar no Excel); a contagem da fila passa
    a ir até a última linha. Nada que já existe é sobrescrito."""
    from openpyxl.formatting.formatting import ConditionalFormattingList
    from openpyxl.formula.translate import Translator
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.cell_range import MultiCellRange

    # só fórmulas de verdade: texto que começa com "=" (gravado por _escrever) não é modelo
    modelos = {c.column: c.value for c in ws[2] if c.data_type == "f" and isinstance(c.value, str)}
    for col, formula in modelos.items():
        letra = get_column_letter(col)
        for linha in range(2, ate + 1):
            cel = ws.cell(row=linha, column=col)
            if cel.value is None or cel.value == "":
                cel.value = Translator(formula, origin=f"{letra}2").translate_formula(f"{letra}{linha}")
            if cel.data_type == "f" and isinstance(cel.value, str):
                ampliada = _INTERVALO_DA_COLUNA.sub(lambda m: m.group(1) + str(max(int(m.group(2)), ate)),
                                                    cel.value)
                if ampliada != cel.value:
                    cel.value = ampliada

    for dv in ws.data_validations.dataValidation:
        novo = _ampliar_intervalo(dv.sqref, ate)
        if novo != str(dv.sqref):
            dv.sqref = MultiCellRange(novo)
        f = dv.formula1 or ""
        if "fisico,digital" in f and "servico" not in f and f.endswith('"'):
            dv.formula1 = f[:-1] + ',servico"'     # T3 também classifica como serviço

    antiga = ws.conditional_formatting
    if any(_ampliar_intervalo(cf.sqref, ate) != str(cf.sqref) for cf in antiga):
        nova = ConditionalFormattingList()
        for cf in antiga:
            for regra in cf.rules:
                nova.add(_ampliar_intervalo(cf.sqref, ate), regra)
        ws.conditional_formatting = nova


def _registrar_urls_em(wb, pares: list[tuple[int, str]]) -> list[int]:
    """Acrescenta (id, url_bruta) na aba urls, se o id ainda não estiver lá. -> ids acrescentados."""
    ws = _aba(wb, "urls")
    valores = [list(r) for r in ws.iter_rows(values_only=True)]
    cab = {_texto(n): i for i, n in enumerate(valores[0])} if valores else {}
    if "id" not in cab or "url_bruta" not in cab:
        raise PlanilhaIndisponivel("Aba urls sem colunas id/url_bruta")
    ci = cab["id"]
    existentes, ultima = set(), 1
    for num, linha in enumerate(valores[1:], start=2):
        i = _id(linha[ci]) if ci < len(linha) else None
        if i is not None:
            existentes.add(i)
            ultima = num
    novos = []
    for i, url in sorted(pares):
        if i in existentes:
            continue
        ultima += 1
        _escrever(ws.cell(row=ultima, column=ci + 1), i)
        _escrever(ws.cell(row=ultima, column=cab["url_bruta"] + 1), url)
        existentes.add(i)
        novos.append(i)
    return novos


def registrar_urls(pares: list[tuple[int, str]]) -> list[int]:
    """Acrescenta URLs novas na aba urls (a lista de entrada do --lote e do --recalcular)."""
    if not pares:
        return []
    wb = _carregar(False)
    novos = _registrar_urls_em(wb, pares)
    if novos:
        _salvar(wb)
    return novos


def mesclar_aba(nome: str, cabecalho: list[str], linhas: list[list[Any]], ids: set[int]) -> None:
    """Como gravar_aba, mas só troca as linhas dos `ids` (1ª coluna = id) e mantém as
    dos outros leads, casando as colunas pelo nome. Para URLs avulsas: a aba
    fit_portfolio e a percepcao do lote continuam lá."""
    wb = _carregar(False)
    titulo = config.ABAS.get(nome, nome)
    mantidas: list[list[Any]] = []
    if titulo in wb.sheetnames:
        ws = wb[titulo]
        valores = [list(r) for r in ws.iter_rows(values_only=True)]
        if valores:
            antigo = [_texto(n) for n in valores[0]]
            for linha in valores[1:]:
                d = {n: (linha[i] if i < len(linha) else None) for i, n in enumerate(antigo) if n}
                i = _id(d.get(cabecalho[0]))
                if i is None or i in ids:
                    continue
                mantidas.append([d.get(c) for c in cabecalho])
        if ws.max_row:
            ws.delete_rows(1, ws.max_row)
    else:
        ws = wb.create_sheet(titulo)
    todas = sorted(mantidas + [list(l) for l in linhas], key=lambda l: _id(l[0]) or 0)  # estável
    for r, linha in enumerate([cabecalho] + todas, start=1):
        for c, valor in enumerate(linha, start=1):
            _escrever(ws.cell(row=r, column=c), valor)
    _salvar(wb)


def gravar_lead(linhas: list[dict], novas_urls: list[tuple[int, str]] | None = None) -> None:
    """Grava linhas (dicts {coluna: valor}, com 'id') num único salvamento.

    Só aceita colunas de config.ZONA_CODIGO (senão ValueError). Ids novos vão
    para as primeiras linhas vazias depois da última linha com id, e ganham as
    fórmulas, listas e cores da planilha (_estender_lead). Coluna da zona que a
    aba ainda não tem é criada no fim do cabeçalho. `novas_urls` [(id, url_bruta)]
    entram também na aba urls, no mesmo salvamento.
    """
    zona = set(config.ZONA_CODIGO)
    for ln in linhas:
        if "id" not in ln or _id(ln["id"]) is None:
            raise ValueError(f"Linha sem id válido: {ln!r}")
        fora = [c for c in ln if c not in zona or c in COLUNAS_PROIBIDAS]
        if fora:
            raise ValueError(f"Colunas fora da zona do código: {fora}")
    if not linhas:
        return

    wb = _carregar(False)
    ws = _aba(wb, "lead")
    valores = [list(r) for r in ws.iter_rows(values_only=True)]
    cab, linha_do_id, ultima = _cabecalho_e_ids(valores)

    usadas = {c for ln in linhas for c in ln}
    ausentes = [c for c in config.ZONA_CODIGO if c in usadas and c not in cab]
    if ausentes:
        criadas = _garantir_colunas(ws, cab, ausentes)
        print(f"[planilha] colunas criadas no fim da aba lead: {criadas}", file=sys.stderr)

    for ln in sorted(linhas, key=lambda d: _id(d["id"])):
        i = _id(ln["id"])
        novo = i not in linha_do_id
        if novo:
            ultima += 1
            linha_do_id[i] = ultima
        num = linha_do_id[i]
        for coluna, valor in ln.items():
            if coluna not in cab or (coluna == "id" and not novo):
                continue  # o id só é escrito em linha nova; nas existentes ele já casa a linha
            _escrever(ws.cell(row=num, column=cab[coluna] + 1), i if coluna == "id" else valor)

    _estender_lead(ws, ultima)
    if novas_urls:
        _registrar_urls_em(wb, novas_urls)
    _salvar(wb)


def gravar_aba(nome: str, cabecalho: list[str], linhas: list[list[Any]]) -> None:
    """Limpa e grava uma aba inteira (fit_portfolio, percepcao...). Cria se não existir."""
    wb = _carregar(False)
    titulo = config.ABAS.get(nome, nome)
    if titulo in wb.sheetnames:
        ws = wb[titulo]
        if ws.max_row:
            ws.delete_rows(1, ws.max_row)
    else:
        ws = wb.create_sheet(titulo)
    for r, linha in enumerate([cabecalho] + list(linhas), start=1):
        for c, valor in enumerate(linha, start=1):
            _escrever(ws.cell(row=r, column=c), valor)
    _salvar(wb)
