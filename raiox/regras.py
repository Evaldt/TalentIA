"""Etapa de regras: notas C1..C11, scores, risco, pontos de atenção, fit e alocação.

Tudo aqui são funções puras: recebem os sinais (SinaisCodigo do código,
SinaisLLM do Claude) e devolvem valores, sem rede, sem planilha e sem estado
global. Réguas, cortes e pesos ficam em raiox/regras_config.py.

Regra de ouro: sem dado = nota vazia (None), nunca 0. Toda nota e todo alerta
citam o sinal e a fonte.
"""
from __future__ import annotations

import math
import re
import unicodedata
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable

from raiox import regras_config as rc
from raiox.modelos import CRITERIOS, Evidencia, Nota, Resultado, SinaisCodigo, SinaisLLM

# ---------------------------------------------------------------------------
# Utilitários
# ---------------------------------------------------------------------------


def _sem_acento(txt: str | None) -> str:
    """Minúsculas, sem acento e com espaços simples (para comparar nomes)."""
    if not txt:
        return ""
    nfkd = unicodedata.normalize("NFKD", txt)
    base = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", base.casefold()).strip()


def _regua(x: float, regua: list[tuple[str, float, int]], acima: int | None) -> int | None:
    ops = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
           ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}
    for op, limite, nota in regua:
        if ops[op](x, limite):
            return nota
    return acima


def _arred(x: float, casas: int = 2) -> float:
    q = Decimal(1).scaleb(-casas)
    return float(Decimal(str(x)).quantize(q, rounding=ROUND_HALF_UP))


def _int_br(n: float) -> str:
    return f"{int(round(n)):,}".replace(",", ".")


def _dec_br(x: float | None, casas: int = 2) -> str:
    if x is None:
        return "vazio"
    return f"{x:.{casas}f}".replace(".", ",")


def _reais(x: float) -> str:
    if abs(x - round(x)) < 0.005:
        return f"R$ {_int_br(x)}"
    inteiro, dec = f"{x:.2f}".split(".")
    return f"R$ {_int_br(int(inteiro))},{dec}"


def _v(notas: dict, c: str) -> int:
    """Valor da nota ou -1 quando vazia (vazio nunca conta como âncora)."""
    n = notas.get(c)
    if isinstance(n, Nota):
        n = n.valor
    return -1 if n is None else int(n)


def _valor(notas: dict, c: str) -> int | None:
    n = notas.get(c)
    if isinstance(n, Nota):
        return n.valor
    return n


def _sinal(notas: dict, c: str) -> str:
    """Extrai o sinal da evidência "Cx: sinal (fonte)"."""
    n = notas.get(c)
    if not isinstance(n, Nota) or not n.evidencia:
        return ""
    m = re.match(rf"^{c}: (.*) \([^()]*\)$", n.evidencia)
    if m:
        return m.group(1)
    return n.evidencia.split(": ", 1)[-1]


def _fontes(provas: Iterable[Evidencia | None], maximo: int = 2) -> str:
    urls: list[str] = []
    for p in provas:
        if p is not None and p.url and p.url not in urls:
            urls.append(p.url)
    return ", ".join(urls[:maximo]) or "site"


def _url_segmento(sl: SinaisLLM | None) -> str:
    """URL da prova do segmento; a trava da T4 pode deixá-la None."""
    prova = getattr(sl, "segmento_prova", None) if sl is not None else None
    return prova.url if prova is not None and prova.url else "site"


def _tipos(itens: Iterable) -> list[str]:
    vistos: list[str] = []
    for i in itens:
        if i.tipo not in vistos:
            vistos.append(i.tipo)
    return vistos


def _anos_desde(data_iso: str | None, hoje: date) -> float | None:
    if not data_iso:
        return None
    try:
        d = date.fromisoformat(str(data_iso)[:10])
    except ValueError:
        return None
    return (hoje - d).days / 365.25


def _plataforma_identificada(sc: SinaisCodigo) -> str | None:
    """Nome da plataforma de mercado detectada, ou None se própria/não identificada."""
    p = (sc.plataforma or "").strip()
    if not p or _sem_acento(p) == _sem_acento(rc.PLATAFORMA_DESCONHECIDA):
        return None
    return p


def _nota_plataforma(nome: str) -> int | None:
    n = _sem_acento(nome)
    if n in rc.NOTA_PLATAFORMA:
        return rc.NOTA_PLATAFORMA[n]
    # "Shopify Plus", "VTEX IO" etc.: casa pelo nome contido (o mais longo primeiro)
    for chave in sorted(rc.NOTA_PLATAFORMA, key=len, reverse=True):
        if chave in n:
            return rc.NOTA_PLATAFORMA[chave]
    return None


def _n_produtos(sc: SinaisCodigo, sl: SinaisLLM | None) -> tuple[int | None, str]:
    if sc.n_urls_produto is not None:
        return sc.n_urls_produto, "sitemap"
    if sl is not None and sl.n_produtos_escrito is not None:
        return sl.n_produtos_escrito, "texto"
    return None, ""


def _nota(c: str, valor: int | None, sinal: str = "", fonte: str = "") -> Nota:
    if valor is None:
        return Nota(valor=None, evidencia=f"{c}: sem dado ({sinal})" if sinal else "")
    return Nota(valor=int(valor), evidencia=f"{c}: {sinal} ({fonte or 'site'})")


# ---------------------------------------------------------------------------
# 1) Notas C1..C11
# ---------------------------------------------------------------------------


def _c1(sc, sl) -> Nota:
    n, origem = _n_produtos(sc, sl)
    if n is None:
        return _nota("C1", None, "sem sitemap de produtos nem total escrito no site")
    nota = _regua(n, rc.REGUA_C1, rc.REGUA_C1_ACIMA)
    if origem == "sitemap":
        return _nota("C1", nota, f"{_int_br(n)} URLs de produto", "sitemap.xml")
    fonte = _url_segmento(sl)
    return _nota("C1", nota, f"{_int_br(n)} produtos escritos no site", fonte)


def _c2(sc) -> Nota:
    t = sc.ticket_mediano
    if t is None:
        return _nota("C2", None, "menos de 5 preços no site")
    nota = _regua(t, rc.REGUA_C2, rc.REGUA_C2_ACIMA)
    return _nota("C2", nota, f"ticket mediano {_reais(t)} em {len(sc.precos)} preços", "preços do site")


def _c3(sc, sl, status) -> Nota:
    t = sc.tranco_rank
    s = sl.seguidores_escritos if sl is not None else None
    cand: list[tuple[int, str, str]] = []
    if t is not None:
        nt = _regua(t, rc.REGUA_C3_TRANCO, None)
        if nt is not None:
            cand.append((nt, f"posição {_int_br(t)} no Tranco", "Tranco"))
    if s is not None:
        ns = _regua(s, rc.REGUA_C3_SEGUIDORES, None)
        if ns is not None:
            cand.append((ns, f"{_int_br(s)} seguidores", _url_segmento(sl)))
    if cand:
        nota, sinal, fonte = max(cand, key=lambda x: x[0])
        return _nota("C3", nota, sinal, fonte)
    rede_social = status == "REDE_SOCIAL" and sl is not None
    if not sc.site_coletado and not rede_social:
        return _nota("C3", None, "fora do Tranco e site não coletado")
    if sc.redes_sociais or rede_social:
        redes = ", ".join(sc.redes_sociais[:3]) if sc.redes_sociais else "perfil em rede social"
        return _nota("C3", rc.NOTA_C3_FORA_COM_REDES, f"fora do Tranco, com redes linkadas: {redes}", "site")
    return _nota("C3", rc.NOTA_C3_FORA_SEM_REDES, "fora do Tranco e sem redes sociais linkadas", "site")


def _c4(sc, sl) -> Nota:
    if sl is None:
        return _nota("C4", None, "extração do site falhou")
    canais = _tipos(sl.canais)
    provas: list[Evidencia | None] = [c.prova for c in sl.canais]
    if sc.apps and "app" not in canais:
        canais.append("app")
    k = len(canais)
    if k >= 4 or rc.C4_OMNICANAL <= set(canais):
        nota = 5
    elif k == 3:
        nota = 4
    elif canais == ["whatsapp_social"]:
        nota = 2
    elif k >= 1:
        nota = 3
    elif len(sl.meios_pagamento) <= 1:
        nota = 0
    else:
        nota = 1
    if k:
        sinal = ", ".join(canais)
        fonte = _fontes(provas) if sl.canais else "lojas de apps"
    else:
        sinal = f"nenhum canal além do site, {len(sl.meios_pagamento)} meio(s) de pagamento"
        fonte = "site"
    return _nota("C4", nota, sinal, fonte)


def _c5(sc, hoje: date) -> Nota:
    cnpj = sc.cnpj
    if cnpj is not None and cnpj.situacao and _sem_acento(cnpj.situacao) != "ativa":
        return _nota("C5", 0, f"CNPJ {cnpj.cnpj} com situação {cnpj.situacao}", "BrasilAPI")
    idade, fonte = None, ""
    if cnpj is not None:
        idade = _anos_desde(cnpj.data_abertura, hoje)
        fonte = "BrasilAPI"
    if idade is None and sc.idade_dominio_anos is not None:
        idade, fonte = sc.idade_dominio_anos, "RDAP"
    if idade is None and sc.idade_site_anos is not None:
        idade, fonte = sc.idade_site_anos, "Wayback Machine"
    if idade is None:
        return _nota("C5", None, "sem CNPJ, sem idade do domínio e do site")
    porte = (cnpj.porte if cnpj is not None else None) or ""
    nota = _regua(idade, rc.REGUA_C5, None)
    if nota is None:  # mais de 10 anos
        p = _sem_acento(porte).upper()
        if p == "DEMAIS":
            nota = rc.C5_ACIMA_DEMAIS
        elif p:
            nota = rc.C5_ACIMA_PEQUENA
        else:
            nota = rc.C5_ACIMA_DEMAIS if fonte == "BrasilAPI" else rc.C5_ACIMA_PEQUENA
    quem = {"BrasilAPI": "CNPJ aberto há", "RDAP": "domínio registrado há",
            "Wayback Machine": "site no ar há"}[fonte]
    sinal = f"{quem} {_dec_br(idade, 1)} anos"
    if porte:
        sinal += f", porte {porte}"
    return _nota("C5", nota, sinal, fonte)


def _c6(sc, c1: int | None) -> Nota:
    if not sc.site_coletado:
        return _nota("C6", None, "site não coletado")
    if sc.tem_carrinho is False:
        return _nota("C6", 0, "sem carrinho ou checkout no site", "site")
    nome = _plataforma_identificada(sc)
    if nome is not None:
        nota = _nota_plataforma(nome)
        if nota is not None:
            return _nota("C6", nota, f"plataforma {nome}", "HTML do site")
    rotulo = nome or rc.PLATAFORMA_DESCONHECIDA
    if sc.tem_carrinho is True and c1 is not None and c1 >= rc.C6_C1_MINIMO_PROPRIA:
        return _nota("C6", rc.NOTA_C6_PROPRIA_GRANDE, f"plataforma {rotulo} com carrinho e C1 = {c1}",
                     "HTML do site")
    return _nota("C6", None, f"plataforma {rotulo} sem catálogo grande")


def _c7(sl) -> Nota:
    if sl is None:
        return _nota("C7", None, "extração do site falhou")
    if sl.encolhimento:
        tipos = _tipos(sl.encolhimento)
        return _nota("C7", 0, f"encolhimento: {', '.join(tipos)}", _fontes(e.prova for e in sl.encolhimento))
    tipos = _tipos(sl.expansao)
    k = len(tipos)
    if k == 0:
        return _nota("C7", 1, "nenhum sinal de expansão", "site")
    if k == 1 and tipos[0] == "lancamento":
        nota = 2
    elif k <= 2:
        nota = 3
    elif k == 3:
        nota = 4
    else:
        nota = 5
    return _nota("C7", nota, f"expansão: {', '.join(tipos)}", _fontes(e.prova for e in sl.expansao))


def _c8(sl) -> Nota:
    if sl is None:
        return _nota("C8", None, "extração do site falhou")
    fd, r = sl.fisico_ou_digital, sl.recorrencia
    if fd == "digital" or r == "principal":
        nota = 5
    elif fd == "assinatura" or (r == "relevante" and fd in ("digital", "misto")):
        nota = 4
    elif fd == "misto" or (r == "relevante" and fd == "fisico"):
        nota = 3
    elif r == "secundaria" or fd == "servico":
        nota = 2
    else:
        nota = 0
    sinal = f"{fd}, recorrência {r}"
    if sl.oferta_principal:
        sinal = f"{sl.oferta_principal}: {sinal}"
    fonte = sl.recorrencia_prova.url if sl.recorrencia_prova is not None else _url_segmento(sl)
    return _nota("C8", nota, sinal, fonte)


def _c9(sl, c1: int | None) -> Nota:
    if sl is None:
        return _nota("C9", None, "extração do site falhou")
    if sl.tem_variacoes:
        base, txt = 3, "com variações"
    elif c1 == 0:
        base, txt = 0, "sem variações e catálogo mínimo"
    else:
        base, txt = 1, "sem variações"
    tipos = _tipos(sl.complicadores)
    nota = min(5, base + len(tipos))
    sinal = txt + (f" + {', '.join(tipos)}" if tipos else "")
    fonte = _fontes(c.prova for c in sl.complicadores) if tipos else _url_segmento(sl)
    return _nota("C9", nota, sinal, fonte)


def _c10(sc) -> Nota:
    if sc.procon_lista:
        return _nota("C10", 0, "domínio na lista de sites a evitar", "Procon-SP")
    rep = sc.reputacao
    ra = rc.NOTA_SELO_RA.get(_sem_acento(rep.ra_selo)) if rep.ra_selo else None
    cg = None
    if rep.cgov_indice_solucao is not None:
        cg = _regua(rep.cgov_indice_solucao, rc.REGUA_CGOV, rc.NOTA_CGOV_BAIXO)
    ra_txt = f"Reclame Aqui {rep.ra_selo}"
    cg_txt = f"Consumidor.gov {_dec_br(rep.cgov_indice_solucao, 0)}% de solução"
    ra_fonte = rep.ra_url or "Reclame Aqui"
    cg_fonte = rep.cgov_url or "Consumidor.gov"
    if ra is not None and cg is not None:
        if abs(ra - cg) >= rc.C10_DIVERGENCIA:
            nota = math.floor((ra + cg) / 2)
            return _nota("C10", nota, f"{ra_txt} ({ra}) diverge de {cg_txt} ({cg}), média",
                         f"{ra_fonte}; {cg_fonte}")
        return _nota("C10", ra, f"{ra_txt}; {cg_txt}", f"{ra_fonte}; {cg_fonte}")
    if ra is not None:
        return _nota("C10", ra, ra_txt, ra_fonte)
    if cg is not None:
        return _nota("C10", cg, cg_txt, cg_fonte)
    if rep.consultado or rep.ra_sem_reclamacoes:
        fonte = ra_fonte if (rep.ra_url or rep.ra_sem_reclamacoes) else cg_fonte
        return _nota("C10", rc.NOTA_C10_SEM_RECLAMACOES, "consultado, sem reclamações", fonte)
    return _nota("C10", None, "nenhuma fonte de reputação respondeu")


def notas(sc: SinaisCodigo, sl: SinaisLLM | None, status: str | None, c11: int | None,
          hoje: date | None = None) -> dict[str, Nota]:
    """Notas C1..C11. Vazio (None) quando não foi possível olhar."""
    hoje = hoje or date.today()
    if status == "REDE_SOCIAL":
        res = {c: Nota() for c in CRITERIOS}
        res["C3"] = _c3(sc, sl, status)
        res["C8"] = _c8(sl)
        return res
    c1 = _c1(sc, sl)
    res = {
        "C1": c1,
        "C2": _c2(sc),
        "C3": _c3(sc, sl, status),
        "C4": _c4(sc, sl),
        "C5": _c5(sc, hoje),
        "C6": _c6(sc, c1.valor),
        "C7": _c7(sl),
        "C8": _c8(sl),
        "C9": _c9(sl, c1.valor),
        "C10": _c10(sc),
    }
    if c11 is None:
        res["C11"] = Nota()
    else:
        res["C11"] = Nota(valor=int(c11), evidencia=f"C11: percepção {int(c11)} (aba percepcao)")
    return res


# ---------------------------------------------------------------------------
# 2) Scores
# ---------------------------------------------------------------------------


def _peso(pesos: dict, c: str, perfil: str) -> float:
    p = pesos.get(c)
    if p is None:
        return 0.0
    if isinstance(p, dict):
        return float(p.get(perfil) or 0)
    return float(p[rc.PERFIS.index(perfil)])  # tupla (potencial, enterprise, growth, digital)


def scores(notas: dict, pesos: dict | None = None) -> dict:
    """{potencial, enterprise, growth, digital (2 casas, ou None), cobertura}.

    score = soma(nota x peso) / soma(pesos dos critérios que têm nota).
    """
    pesos = pesos or rc.PESOS_PADRAO
    res: dict = {}
    for perfil in rc.PERFIS:
        num = den = 0.0
        for c in CRITERIOS:
            v = _valor(notas, c)
            if v is None:
                continue
            p = _peso(pesos, c, perfil)
            num += v * p
            den += p
        res[perfil] = _arred(num / den) if den > 0 else None
    com_nota = sum(1 for c in CRITERIOS if _valor(notas, c) is not None)
    res["cobertura"] = _arred(com_nota / len(CRITERIOS))
    return res


# ---------------------------------------------------------------------------
# 3) Risco
# ---------------------------------------------------------------------------


def _mais_grave(a: str, b: str) -> str:
    return a if rc.ORDEM_RISCO.index(a) >= rc.ORDEM_RISCO.index(b) else b


def _prova_txt(p: Evidencia | None) -> str:
    if p is None:
        return "site"
    trecho = (p.trecho or "").strip()
    if len(trecho) > 120:
        trecho = trecho[:117] + "..."
    return f'"{trecho}" ({p.url})' if trecho else f"({p.url})"


def _alerta(nivel: str, titulo: str, evidencia: str, fonte: str | None = None) -> str:
    if fonte is None:
        return f"[{nivel}] {titulo}: {evidencia}"
    return f"[{nivel}] {titulo}: {evidencia} ({fonte})"


def risco(sc: SinaisCodigo, sl: SinaisLLM | None, categorias: list[dict] | None = None
          ) -> tuple[str, list[str]]:
    """(nível mais grave, alertas). Alerta: "[NÍVEL] Alerta: evidência (fonte)"."""
    categorias = categorias or rc.CATEGORIAS_PADRAO
    por_nome = {_sem_acento(c.get("categoria")): (c.get("categoria"), (c.get("nivel") or "").strip().upper())
                for c in categorias if c.get("categoria")}
    achados: list[tuple[str, str]] = []

    if sl is not None:
        for cat in sl.categorias_sensiveis:
            chave = _sem_acento(cat.categoria)
            nome, nivel_cat = por_nome.get(chave, (cat.categoria, ""))
            prova = _prova_txt(cat.prova)
            if cat.papel == "parte_do_mix":
                achados.append(("ZONA_CINZENTA", _alerta("ZONA_CINZENTA", "Categoria sensível no mix",
                                                         f"{nome}: {prova}")))
            elif nivel_cat == "PROIBIDO":
                if chave.startswith(rc.PREFIXO_JOIAS):
                    if sl.documentacao_joias is not None:
                        achados.append(("ATENCAO", _alerta(
                            "ATENCAO", "Joias com documentação", f"{nome}: {prova}; documentação "
                            f"{_prova_txt(sl.documentacao_joias)}")))
                    else:
                        achados.append(("ZONA_CINZENTA", _alerta(
                            "ZONA_CINZENTA", "Joias sem documentação de origem", f"{nome}: {prova}")))
                elif chave == rc.CATEGORIA_VEICULOS_AUTOMOTORES:
                    achados.append(("ZONA_CINZENTA", _alerta(
                        "ZONA_CINZENTA", "Veículos automotores (proibido x restrito no kit)",
                        f"{nome}: {prova}")))
                else:
                    achados.append(("PROIBIDO", _alerta("PROIBIDO", "Categoria proibida como oferta principal",
                                                        f"{nome}: {prova}")))
            elif nivel_cat == "RESTRITO":
                achados.append(("RESTRITO", _alerta("RESTRITO", "Categoria restrita como oferta principal",
                                                    f"{nome}: {prova}")))
            elif nivel_cat in rc.ORDEM_RISCO:
                achados.append((nivel_cat, _alerta(nivel_cat, "Categoria sensível", f"{nome}: {prova}")))
            else:  # nome fora da lista: na dúvida, zona cinzenta com a prova
                achados.append(("ZONA_CINZENTA", _alerta("ZONA_CINZENTA", "Categoria sensível fora da lista",
                                                         f"{nome}: {prova}")))

    if sc.procon_lista:
        achados.append(("PROIBIDO", _alerta("PROIBIDO", "Lista Procon-SP",
                                             f"{sc.dominio} está na lista de sites a evitar", "Procon-SP")))
    if sl is not None:
        for g in sl.sinais_golpe:
            if g.tipo == "promessa_impossivel":
                achados.append(("PROIBIDO", _alerta("PROIBIDO", "Promessa impossível", _prova_txt(g.prova))))

    if sc.ticket_mediano is not None and sc.ticket_mediano > rc.TICKET_RESTRITO:
        achados.append(("RESTRITO", _alerta("RESTRITO", "Ticket elevado",
                                            f"mediana {_reais(sc.ticket_mediano)}", "preços do site")))

    if sc.idade_dominio_anos is not None and sc.idade_dominio_anos < rc.DOMINIO_RECENTE_ANOS:
        dias = int(round(sc.idade_dominio_anos * 365))
        achados.append(("ATENCAO", _alerta("ATENCAO", "Domínio recente", f"registrado há {dias} dias", "RDAP")))
    if sc.site_coletado and not sc.cnpj_encontrado_no_site and not (sl is not None and sl.mostra_cnpj):
        achados.append(("ATENCAO", _alerta("ATENCAO", "CNPJ não encontrado",
                                           f"ausente em {len(sc.paginas_coletadas) or 'todas as'} "
                                           "páginas coletadas", "site")))
    if sc.cnpj is not None and sc.cnpj.situacao and _sem_acento(sc.cnpj.situacao) != "ativa":
        achados.append(("ATENCAO", _alerta("ATENCAO", "CNPJ inativo",
                                           f"{sc.cnpj.cnpj} com situação {sc.cnpj.situacao}", "BrasilAPI")))
    selo = _sem_acento(sc.reputacao.ra_selo)
    if selo in ("ruim", "nao recomendada"):
        achados.append(("ATENCAO", _alerta("ATENCAO", "Reputação ruim", f"selo {sc.reputacao.ra_selo}",
                                           sc.reputacao.ra_url or "Reclame Aqui")))
    if sl is not None:
        nomes_golpe = {"desconto_irreal": "Desconto irreal", "so_pix": "Só aceita Pix",
                       "urgencia_falsa": "Urgência falsa"}
        for g in sl.sinais_golpe:
            if g.tipo in nomes_golpe:
                achados.append(("ATENCAO", _alerta("ATENCAO", nomes_golpe[g.tipo], _prova_txt(g.prova))))
        if not sl.mostra_contato and not sl.mostra_politica_troca:
            achados.append(("ATENCAO", _alerta("ATENCAO", "Sem contato e sem política de troca",
                                               "nenhum dos dois nas páginas coletadas", "site")))

    nivel = "OK"
    alertas: list[str] = []
    for n, a in achados:
        nivel = _mais_grave(nivel, n)
        if a not in alertas:
            alertas.append(a)
    return nivel, alertas


# ---------------------------------------------------------------------------
# 4) Pontos de atenção
# ---------------------------------------------------------------------------


def pontos_atencao(sc: SinaisCodigo, sl: SinaisLLM | None, notas: dict, nivel: str | None) -> list[str]:
    """Até 3 pontos, na ordem de prioridade, cada um com o sinal entre parênteses."""
    v = lambda c: _v(notas, c)  # noqa: E731
    comp = _tipos(sl.complicadores) if sl is not None else []
    pontos: list[str] = []

    def add(cond: bool, texto: str, sinal: str) -> None:
        if cond:
            pontos.append(f"{texto} ({sinal})")

    plat = _plataforma_identificada(sc)
    parcelas = sl.parcelamento_max if sl is not None else None
    ticket = sc.ticket_mediano
    sellers = sl is not None and (sl.sellers_terceiros is not None or "sellers_terceiros" in comp)

    add(nivel in ("RESTRITO", "ZONA_CINZENTA"), "Análise prévia da Appmax antes do onboarding",
        f"risco {nivel}")
    add(sc.site_coletado and plat is None and v("C1") >= 4,
        "Integração por API própria: onboarding técnico longo",
        f"plataforma {sc.plataforma or rc.PLATAFORMA_DESCONHECIDA}, C1 = {v('C1')}")
    add(v("C6") == 0, "Sem checkout: começar por link de pagamento e checkout Appmax", "C6 = 0, sem carrinho")
    add(v("C1") >= 4 and v("C3") >= 4,
        "Alto volume de pedidos, com picos sazonais: dimensionar antifraude e suporte",
        f"C1 = {v('C1')}, C3 = {v('C3')}")
    add(sellers, "Split e conciliação entre sellers", "sellers terceiros no site")
    add(v("C8") >= 4, "Disputas de 'não reconheço a compra', reembolsos e falhas de cobrança recorrente",
        f"C8 = {v('C8')}")
    add(sl is not None and sl.fisico_ou_digital == "servico",
        "Chargeback por cancelamento ou serviço não prestado", "venda de serviço")
    add(ticket is not None and ticket >= rc.TICKET_PARCELAS_LONGAS and parcelas is not None
        and parcelas >= rc.PARCELAS_LONGAS,
        "Recusas por limite do cartão em parcelas longas",
        f"ticket {_reais(ticket or 0)}, {parcelas}x")
    add("b2b" in comp, "Clientes PJ: dúvidas de nota fiscal e boleto faturado", "venda B2B")
    add("frete_especial" in comp, "Reclamações de entrega e prazo", "frete especial")
    add("personalizacao" in comp, "Trocas e devoluções difíceis em produto personalizado", "personalização")
    add(plat is not None, f"Integração pela plataforma {plat}", f"plataforma {plat}")
    return pontos[:rc.MAX_PONTOS_ATENCAO]


# ---------------------------------------------------------------------------
# 5) Fit de produtos Appmax
# ---------------------------------------------------------------------------


def fit(sc: SinaisCodigo, sl: SinaisLLM | None, notas: dict
        ) -> tuple[dict[str, int], dict[str, str], str]:
    """(scores por produto 0-100, motivos por produto, top 3 formatado)."""
    P = rc.PONTOS_FIT
    seg = sl.segmento if sl is not None else None
    fd = sl.fisico_ou_digital if sl is not None else None
    fisico = fd in rc.FISICO
    ticket = sc.ticket_mediano
    parcelas = sl.parcelamento_max if sl is not None else None
    canais = {c.tipo for c in sl.canais} if sl is not None else set()
    whatsapp = "whatsapp_social" in canais
    n_prod, _ = _n_produtos(sc, sl)
    sellers = sl is not None and (sl.sellers_terceiros is not None
                                  or any(c.tipo == "sellers_terceiros" for c in sl.complicadores))
    c1, c6 = _valor(notas, "C1"), _valor(notas, "C6")
    plat = _plataforma_identificada(sc)
    t_txt = f"ticket {_reais(ticket)}" if ticket is not None else ""
    seg_txt = f"segmento {seg}"

    regras: dict[str, list[tuple[bool, int, str]]] = {
        "Recuperação de carrinho": [
            (fisico, P["carrinho_fisico"], "físico"),
            (ticket is not None and ticket >= P["carrinho_ticket_min"], P["carrinho_ticket"], t_txt),
            (n_prod is not None and n_prod >= P["carrinho_catalogo_min"], P["carrinho_catalogo"],
             f"{_int_br(n_prod or 0)} produtos"),
            (whatsapp, P["carrinho_whatsapp"], "WhatsApp"),
        ],
        "Recuperação de negados no cartão": [
            (parcelas is not None and parcelas >= P["negados_parcelas_min"], P["negados_parcelas"], f"{parcelas}x"),
            (ticket is not None and ticket >= P["negados_ticket_min"], P["negados_ticket"], t_txt),
            (seg in rc.SEGMENTOS_NEGADOS, P["negados_segmento"], seg_txt),
        ],
        "Recuperação de Pix": [
            (sl is not None and (sl.pix_desconto_pct or 0) > 0, P["pix_desconto"],
             f"Pix com {_dec_br(sl.pix_desconto_pct if sl else 0, 0)}% de desconto"),
            (seg in rc.SEGMENTOS_PIX, P["pix_segmento"], seg_txt),
            (ticket is not None and ticket < P["pix_ticket_max"], P["pix_ticket"], t_txt),
        ],
        "Store Credits": [
            (seg in rc.SEGMENTOS_CREDITS, P["credits_segmento"], seg_txt),
            (sl is not None and sl.cashback_fidelidade is None, P["credits_sem_cashback"], "sem cashback"),
            (ticket is not None and ticket < P["credits_ticket_max"], P["credits_ticket"], t_txt),
        ],
        "Assinaturas": [
            (sl is not None and sl.recorrencia in ("relevante", "principal"), P["assin_recorrencia"],
             f"recorrência {sl.recorrencia if sl else ''}"),
            (fd == "digital", P["assin_digital"], "digital"),
            (seg in rc.SEGMENTOS_ASSINATURA, P["assin_segmento"], seg_txt),
        ],
        "Recuperação de chargeback": [
            (fisico, P["cb_fisico"], "físico"),
            (ticket is not None and ticket >= P["cb_ticket_min"], P["cb_ticket"], t_txt),
            (seg in rc.SEGMENTOS_CHARGEBACK, P["cb_segmento"], seg_txt),
        ],
        "Checkout e link de pagamento": [
            (whatsapp, P["checkout_whatsapp"], "venda por WhatsApp/redes"),
            (c1 is not None and c1 <= P["checkout_c1_max"], P["checkout_c1"], f"C1 = {c1}"),
            (c6 is not None and c6 <= P["checkout_c6_max"], P["checkout_c6"], f"C6 = {c6}"),
        ],
        "Antecipação, split e Compra Protegida": [
            (sellers, P["split_sellers"], "sellers terceiros"),
            (parcelas is not None and parcelas >= P["split_parcelas_min"], P["split_parcelas"], f"{parcelas}x"),
            (c1 is not None and P["split_c1_min"] <= c1 <= P["split_c1_max"], P["split_c1"], f"C1 = {c1}"),
        ],
        "Pagamentos": [
            (True, P["pag_piso"], "piso"),
            (plat is not None, P["pag_plataforma"], f"plataforma {plat}"),
        ],
        "Antifraude com IA": [
            (True, P["af_piso"], "piso"),
            (seg in rc.SEGMENTOS_ANTIFRAUDE, P["af_segmento"], seg_txt),
            (sc.idade_dominio_anos is not None and sc.idade_dominio_anos < P["af_dominio_max_anos"],
             P["af_dominio"], f"domínio com {_dec_br(sc.idade_dominio_anos, 1)} anos"),
        ],
    }

    pontos: dict[str, int] = {}
    motivos: dict[str, str] = {}
    for produto in rc.PRODUTOS_FIT:
        ok = [(p, m) for cond, p, m in regras[produto] if cond]
        pontos[produto] = min(rc.FIT_MAXIMO, sum(p for p, _ in ok))
        motivos[produto] = ", ".join(m for _, m in ok if m and m != "piso")

    ordem = list(rc.PRODUTOS_FIT)
    top = sorted((p for p in ordem if pontos[p] > 0), key=lambda p: (-pontos[p], ordem.index(p)))
    partes = []
    for p in top[:rc.TOP_PRODUTOS_FIT]:
        curto = rc.PRODUTOS_FIT[p]
        partes.append(f"{curto} ({pontos[p]}: {motivos[p]})" if motivos[p] else f"{curto} ({pontos[p]})")
    return pontos, motivos, " · ".join(partes)


# ---------------------------------------------------------------------------
# 6) Alocação em squad
# ---------------------------------------------------------------------------


def _nota_txt(notas: dict, c: str) -> str:
    v = _valor(notas, c)
    if v is None:
        return f"{c} vazio"
    s = _sinal(notas, c)
    return f"{c} = {v} ({s})" if s else f"{c} = {v}"


def alocar(status: str | None, notas: dict, s: dict, nivel: str | None
           ) -> tuple[str | None, str | None, list[str], str | None, str]:
    """(squad_sugerido, squad_secundario, squads_elegiveis, confianca, justificativa)."""
    if status not in rc.STATUS_ROTEAVEIS:
        return None, None, [], None, ""
    if nivel == "PROIBIDO":
        return (rc.SQUAD_PROIBIDO, None, [], "alta",
                f"{rc.SQUAD_PROIBIDO}: risco PROIBIDO pela política da Appmax; sai da fila.")

    v = lambda c: _v(notas, c)  # noqa: E731
    se, sg, sd = s.get("enterprise"), s.get("growth"), s.get("digital")
    cobertura = s.get("cobertura")

    # (squad, modo, notas decisivas, score, corte)
    eleg: list[tuple[str, str, list[str], float | None, str]] = []

    if v("C8") >= rc.CORTE_DIGITAL_C8:
        eleg.append(("Digital", "âncora", ["C8"], sd, f"C8 ≥ {rc.CORTE_DIGITAL_C8}"))

    if status != "REDE_SOCIAL":
        anc = [c for c in rc.ANCORA_ENTERPRISE_CRITERIOS if v(c) >= rc.ANCORA_ENTERPRISE_NOTA]
        fortes = [c for c in ("C4", "C9") if v(c) >= rc.ANCORA_ENTERPRISE_NOTA]
        corte_e = _dec_br(rc.CORTE_ENTERPRISE, 1)
        if len(anc) >= rc.ANCORA_ENTERPRISE_MINIMO:
            eleg.append(("Enterprise", "âncora", anc, se, corte_e))
        elif se is not None and se >= rc.CORTE_ENTERPRISE and (se >= rc.CORTE_ENTERPRISE_FRONTEIRA or fortes):
            eleg.append(("Enterprise", "média", fortes, se, corte_e))

    c3_c6 = max(("C3", "C6"), key=v)
    corte_g = _dec_br(rc.CORTE_GROWTH, 1)
    if v("C7") >= rc.ANCORA_GROWTH_C7 and v(c3_c6) >= rc.ANCORA_GROWTH_C3_C6:
        eleg.append(("Growth", "âncora", ["C7", c3_c6], sg, corte_g))
    elif sg is not None and sg >= rc.CORTE_GROWTH and (sg >= rc.CORTE_GROWTH_FRONTEIRA
                                                       or v("C7") >= rc.ANCORA_GROWTH_C7):
        eleg.append(("Growth", "média", ["C7"] if v("C7") >= rc.ANCORA_GROWTH_C7 else [], sg, corte_g))

    baixa_cob = cobertura is not None and cobertura < rc.COBERTURA_MINIMA
    sufixo = " Análise prévia." if nivel in ("RESTRITO", "ZONA_CINZENTA") else ""

    if not eleg:
        conf = "baixa" if baixa_cob else "alta"
        just = (f"{rc.SQUAD_LONG_TAIL}: nenhum squad elegível (score_enterprise {_dec_br(se)}; "
                f"score_growth {_dec_br(sg)}; {_nota_txt(notas, 'C8').split(' (')[0]}).")
        if baixa_cob:
            just += f" Cobertura {_dec_br(cobertura)} abaixo de {_dec_br(rc.COBERTURA_MINIMA, 1)}."
        return rc.SQUAD_LONG_TAIL, None, [], conf, f"{just} Confiança {conf}.{sufixo}"

    prioridade = {nome: i for i, nome in enumerate(rc.PRIORIDADE_SQUADS)}
    eleg.sort(key=lambda e: (0 if e[0] == "Digital" else 1, 0 if e[1] == "âncora" else 1, prioridade[e[0]]))
    elegiveis = [e[0] for e in eleg]
    squad, modo, decisivas, score, corte = eleg[0]
    secundario = eleg[1][0] if len(eleg) > 1 else None

    if len(eleg) == 1:
        conf, regra = "alta", None
    elif squad == "Digital":
        conf, regra = "media", "Digital vem primeiro"
    elif modo == "âncora" and eleg[1][1] == "média":
        conf, regra = "media", "âncora vence média"
    else:
        conf, regra = "baixa", "prioridade Enterprise > Growth"
    if baixa_cob:
        conf = "baixa"

    partes = [f"{squad} por {modo}"]
    if decisivas:
        partes[0] += ": " + ", ".join(_nota_txt(notas, c) for c in decisivas)
    just = partes[0] + "."
    just += f" score_{squad.lower()} {_dec_br(score)} (corte {corte})."
    if len(eleg) > 1:
        outros = []
        for nome, m, dec, sc_, _ in eleg[1:]:
            if m == "média":
                outros.append(f"{nome} (média {_dec_br(sc_)})")
            else:
                outros.append(f"{nome} (âncora: {', '.join(f'{c} = {_valor(notas, c)}' for c in dec)})")
        just += f" Também elegível: {', '.join(outros)}."
        just += f" Desempate: {regra}."
    if baixa_cob:
        just += f" Cobertura {_dec_br(cobertura)} abaixo de {_dec_br(rc.COBERTURA_MINIMA, 1)}."
    just += f" Confiança {conf}.{sufixo}"
    return squad, secundario, elegiveis, conf, just


# ---------------------------------------------------------------------------
# 7) Avaliação completa (chamada pelo pipeline)
# ---------------------------------------------------------------------------


def avaliar(resultado: Resultado, sc: SinaisCodigo, sl: SinaisLLM | None, c11: int | None = None,
            pesos: dict | None = None, categorias: list[dict] | None = None,
            hoje: date | None = None) -> Resultado:
    """Devolve uma cópia de `resultado` com notas, scores, risco, squad e fit preenchidos."""
    r = resultado.model_copy(deep=True)
    status = r.status
    if sl is not None:
        r.segmento = sl.segmento
        r.fisico_ou_digital = sl.fisico_ou_digital
    r.plataforma = sc.plataforma
    r.cnpj = sc.cnpj.cnpj if sc.cnpj is not None else None

    ns = notas(sc, sl, status, c11, hoje)
    s = scores(ns, pesos)
    nivel, alertas = risco(sc, sl, categorias)
    r.notas = ns
    r.cobertura = s["cobertura"]
    r.score_potencial = s["potencial"]
    r.score_enterprise = s["enterprise"]
    r.score_growth = s["growth"]
    r.score_digital = s["digital"]
    r.nivel_risco_auto = nivel
    r.alertas_risco = alertas
    r.evidencias = [ns[c].evidencia for c in CRITERIOS if ns[c].valor is not None and ns[c].evidencia]

    sug, sec, eleg, conf, just = alocar(status, ns, s, nivel)
    r.squad_sugerido, r.squad_secundario, r.squads_elegiveis = sug, sec, eleg
    r.confianca_roteamento, r.justificativa_squad = conf, just

    if status in rc.STATUS_ROTEAVEIS:
        r.pontos_atencao = pontos_atencao(sc, sl, ns, nivel)
        r.fit, r.fit_motivos, r.produtos_fit = fit(sc, sl, ns)
    return r
