"""Etapa 1: limpeza das URLs (determinística, sem rede, sem LLM).

Decide INVALIDA, DUPLICADO e REDE_SOCIAL. Os status que dependem do site
responder (OK, OK_PARCIAL, FORA_DO_AR, BLOQUEADO) ficam para a coleta.

Uso:
  python -m raiox.normalizar                      # lê a aba urls de planilhas/Lead.xlsx e grava
                                                  # id..duplicado_de na aba lead do mesmo arquivo
  python -m raiox.normalizar --csv dados/urls.csv # só imprime a tabela, sem gravar
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path
from typing import Iterable
from urllib.parse import urlsplit, urlunsplit

import tldextract

from raiox.modelos import Resultado

# Lista de sufixos embarcada no pacote; sem rede e sem cache em disco.
_TLD = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)

REDES = {"instagram.com", "facebook.com", "tiktok.com", "x.com", "twitter.com", "youtube.com"}
SUFIXOS_RESERVADOS = {"example", "invalid", "test", "localhost"}
PARAMS_RASTREIO = {"fbclid", "gclid", "gad_source", "mc_cid", "mc_eid"}
COLUNAS_ETAPA1 = ["id", "url_bruta", "url_limpa", "dominio", "tipo_url",
                  "status", "status_motivo", "duplicado_de"]


# ---------------------------------------------------------------------------
# Utilitários
# ---------------------------------------------------------------------------

def _so_letras(txt: str) -> str:
    return re.sub(r"[_.\-]", "", txt.lower())


def rotulo_dominio(dominio: str) -> str:
    """Parte antes do sufixo: magazineluiza.com.br -> magazineluiza."""
    return _TLD(dominio).domain.lower()


def casa_handle(handle: str, dominio: str) -> bool:
    """Handle casa com domínio quando um contém o outro e o menor tem >= 5 letras."""
    h, d = _so_letras(handle), _so_letras(rotulo_dominio(dominio))
    if not h or not d:
        return False
    menor, maior = sorted((h, d), key=len)
    return len(menor) >= 5 and menor in maior


def _limpar_query(query: str) -> str:
    """Remove utm_* e ids de clique; mantém os outros parâmetros na ordem original."""
    pares = []
    for par in query.split("&"):
        if not par:
            continue
        chave = par.split("=", 1)[0].lower()
        if chave.startswith("utm_") or chave in PARAMS_RASTREIO:
            continue
        pares.append(par)
    return "&".join(pares)


def _montar(bruta: str) -> tuple[str, str, str, str]:
    """-> (url_limpa, host em minúsculas, caminho, query limpa)."""
    if re.match(r"^http://", bruta, re.I):
        bruta = "https://" + bruta[7:]
    elif not re.match(r"^[a-z][a-z0-9+.\-]*://", bruta, re.I):
        bruta = "https://" + bruta
    p = urlsplit(bruta)
    host = (p.hostname or "").lower().strip(".")
    netloc = host + (f":{p.port}" if p.port else "")
    caminho = "" if p.path == "/" else p.path
    query = _limpar_query(p.query)
    return urlunsplit(("https", netloc, caminho, query, "")), host, caminho, query


def _sem_www(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


def _dominio_valido(host: str) -> tuple[bool, str]:
    """-> (válido, motivo se inválido)."""
    if not host:
        return False, "Sem domínio na URL"
    ultimo = host.rsplit(".", 1)[-1]
    if ultimo in SUFIXOS_RESERVADOS:
        return False, f"Domínio reservado .{ultimo}: não existe loja nesse endereço"
    ext = _TLD(host)
    if not ext.domain or not ext.suffix:
        return False, f"Sem domínio válido em '{host}'"
    return True, ""


# ---------------------------------------------------------------------------
# Normalização
# ---------------------------------------------------------------------------

def _normalizar_uma(id_: int, url_bruta: str) -> tuple[Resultado, str | None]:
    """Limpa uma URL sem olhar as outras. -> (Resultado parcial, handle ou None)."""
    r = Resultado(id=id_, url_bruta=url_bruta)
    bruta = (url_bruta or "").strip()

    if not bruta:
        r.tipo_url, r.status, r.status_motivo = "invalida", "INVALIDA", "URL vazia"
        return r, None

    # e-mail: domínio = o que vem depois do @
    if "@" in bruta and "/" not in bruta and not bruta.startswith("@"):
        r.tipo_url = "email"
        dominio = bruta.split("@", 1)[1].strip().lower()
        r.url_limpa, host, _, _ = _montar(dominio)
        r.dominio = _sem_www(host) or None
        ok, motivo = _dominio_valido(host)
        if not ok:
            r.status, r.status_motivo = "INVALIDA", motivo
        return r, None

    # @handle (presumido Instagram)
    if bruta.startswith("@"):
        handle = bruta[1:].strip().strip("/").lower()
        r.tipo_url = "handle"
        if not re.fullmatch(r"[a-z0-9_.]+", handle or ""):
            r.status, r.status_motivo = "INVALIDA", f"Handle inválido '{bruta}'"
            r.tipo_url = "invalida"
            return r, None
        r.url_limpa = f"https://www.instagram.com/{handle}"
        r.dominio = f"instagram.com/{handle}"
        return r, handle

    url_limpa, host, caminho, _ = _montar(bruta)
    r.url_limpa = url_limpa
    base = _sem_www(host)

    # perfil em rede social
    if base in REDES:
        r.tipo_url = "rede_social"
        nome = caminho.strip("/").split("/")[0].lower() if caminho.strip("/") else ""
        nome = nome.lstrip("@")
        r.dominio = f"{base}/{nome}" if nome else base
        return r, (nome or None)

    r.dominio = base or None
    ok, motivo = _dominio_valido(host)
    if not ok:
        r.tipo_url = "invalida" if not host else ("home" if not caminho else "pagina_interna")
        r.status, r.status_motivo = "INVALIDA", motivo
        return r, None
    r.tipo_url = "home" if not caminho else "pagina_interna"
    return r, None


def normalizar_lote(entradas: Iterable[tuple[int, str]]) -> list[Resultado]:
    """Normaliza (id, url_bruta) em ordem crescente de id.

    O id menor de cada parceiro é o original; os seguintes viram DUPLICADO.
    """
    saida: list[Resultado] = []
    dominios: dict[str, int] = {}      # domínio real -> primeiro id
    perfis: dict[str, int] = {}        # "instagram.com/x" -> primeiro id

    for id_, bruta in sorted(entradas, key=lambda e: int(e[0])):
        r, handle = _normalizar_uma(int(id_), bruta)
        saida.append(r)
        if r.status == "INVALIDA":
            continue

        if r.tipo_url in ("handle", "rede_social"):
            if r.dominio in perfis:
                orig = perfis[r.dominio]
                r.status, r.duplicado_de = "DUPLICADO", orig
                r.status_motivo = f"Mesmo perfil do id {orig} ({r.dominio})"
                continue
            par = None
            if handle:
                par = next(((d, i) for d, i in dominios.items() if casa_handle(handle, d)), None)
            if par:
                r.status, r.duplicado_de = "DUPLICADO", par[1]
                r.status_motivo = f"Perfil @{handle} corresponde ao domínio do id {par[1]} ({par[0]})"
            else:
                perfis[r.dominio] = r.id
                r.status = "REDE_SOCIAL"
                r.status_motivo = f"Só perfil @{handle or '?'}; análise limitada ao perfil público"
                if r.tipo_url == "handle":
                    r.status_motivo += " (handle presumido do Instagram)"
            continue

        # domínio real (home, página interna ou e-mail): só igualdade exata
        if r.dominio in dominios:
            orig = dominios[r.dominio]
            r.status, r.duplicado_de = "DUPLICADO", orig
            prefixo = "E-mail com o mesmo" if r.tipo_url == "email" else "Mesmo"
            r.status_motivo = f"{prefixo} domínio do id {orig} ({r.dominio})"
            continue
        dominios[r.dominio] = r.id
        r.status = None
        r.status_motivo = "Normalizado; aguardando coleta"
    return saida


def linhas_etapa1(resultados: list[Resultado]) -> list[dict]:
    """Só as 8 colunas da etapa 1, prontas para planilha.gravar_lead."""
    return [{c: r.para_linha()[c] for c in COLUNAS_ETAPA1} for r in resultados]


# ---------------------------------------------------------------------------
# Comando
# ---------------------------------------------------------------------------

def ler_csv(caminho: str | Path) -> list[tuple[int, str]]:
    with open(caminho, encoding="utf-8-sig", newline="") as f:
        return [(int(l["id"]), l["url_bruta"]) for l in csv.DictReader(f) if l.get("id")]


def _imprimir(resultados: list[Resultado]) -> None:
    from collections import Counter

    from rich.console import Console
    from rich.table import Table

    t = Table(title="Etapa 1 · normalização")
    for c in COLUNAS_ETAPA1:
        t.add_column(c, overflow="fold")
    for ln in linhas_etapa1(resultados):
        t.add_row(*[str(ln[c]) for c in COLUNAS_ETAPA1])
    con = Console()
    con.print(t)
    con.print(dict(Counter(r.status or "(coleta decide)" for r in resultados)))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m raiox.normalizar")
    ap.add_argument("--csv", help="roda offline a partir de um CSV id,url_bruta")
    args = ap.parse_args(argv)

    if args.csv:
        _imprimir(normalizar_lote(ler_csv(args.csv)))
        return 0

    from raiox import planilha
    try:
        resultados = normalizar_lote(planilha.ler_urls())
        planilha.gravar_lead(linhas_etapa1(resultados))
    except planilha.PlanilhaIndisponivel as e:
        print(f"Planilha indisponível: {e}\nUse --csv dados/urls.csv para só ver a tabela.",
              file=sys.stderr)
        return 1
    _imprimir(resultados)
    from raiox import config
    print(f"{len(resultados)} linhas gravadas na aba lead de {config.PLANILHA} "
          f"(colunas id a duplicado_de).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
