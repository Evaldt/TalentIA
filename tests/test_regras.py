"""Testes da T3: notas, scores, risco, pontos de atenção, fit e alocação."""
from datetime import date

import pytest

from raiox import regras
from raiox.modelos import (Canal, CategoriaSensivel, Complicador, DadosCNPJ, Evidencia, Expansao,
                           Nota, Reputacao, Resultado, SinaisCodigo, SinaisLLM)

HOJE = date(2026, 12, 5)


def ev(trecho="trecho", url="https://loja.com.br/"):
    return Evidencia(trecho=trecho, url=url)


def sl_base(**kw) -> SinaisLLM:
    dados = dict(
        segmento="moda", segmento_prova=ev(), oferta_principal="roupas", fisico_ou_digital="fisico",
        recorrencia="nenhuma", recorrencia_prova=None, n_produtos_escrito=None, canais=[],
        meios_pagamento=["cartão", "pix"], parcelamento_max=None, pix_desconto_pct=None,
        cashback_fidelidade=None, sellers_terceiros=None, expansao=[], encolhimento=[],
        tem_variacoes=False, complicadores=[], categorias_sensiveis=[], documentacao_joias=None,
        mostra_cnpj=True, mostra_endereco=True, mostra_politica_troca=True, mostra_contato=True,
        sinais_golpe=[], seguidores_escritos=None)
    dados.update(kw)
    return SinaisLLM(**dados)


def sc_base(**kw) -> SinaisCodigo:
    dados = dict(dominio="loja.com.br", site_coletado=True, tem_carrinho=True,
                 cnpj_encontrado_no_site=True)
    dados.update(kw)
    return SinaisCodigo(**dados)


def N(**valores):
    return {c: Nota(valor=valores.get(c)) for c in regras.CRITERIOS}


def res(status="OK"):
    return Resultado(id=1, url_bruta="https://loja.com.br", status=status)


# ---------------------------------------------------------------------------
# Scores: exemplo obrigatório
# ---------------------------------------------------------------------------

def test_exemplo_numerico_scores():
    s = regras.scores(N(C1=5, C2=3, C3=5, C4=5, C5=5, C6=5, C7=3, C8=0, C9=4), None)
    assert s["potencial"] == 4.05      # 85/21
    assert s["enterprise"] == 4.61     # 129/28
    assert s["growth"] == 4.24         # 89/21
    assert s["digital"] == 2.87        # 43/15
    assert s["cobertura"] == 0.82


def test_scores_sem_nota_e_pesos_da_planilha():
    s = regras.scores(N(), None)
    assert s["potencial"] is None and s["cobertura"] == 0.0
    # formato da aba criterios_pesos (dict por perfil)
    pesos = {"C1": {"potencial": 1, "enterprise": 1, "growth": 1, "digital": 0}}
    s = regras.scores(N(C1=4), pesos)
    assert s["potencial"] == 4.0 and s["digital"] is None


# ---------------------------------------------------------------------------
# Casos de roteamento
# ---------------------------------------------------------------------------

def test_marketplace_grande_enterprise_por_ancora():
    sc = sc_base(n_urls_produto=5000, plataforma="VTEX", ticket_mediano=350.0, precos=[300.0] * 10,
                 tranco_rank=8000, apps=["Android"],
                 cnpj=DadosCNPJ(cnpj="12.345.678/0001-90", situacao="ATIVA",
                                data_abertura="2006-01-10", porte="DEMAIS"),
                 reputacao=Reputacao(consultado=True, ra_selo="Bom"))
    sl = sl_base(segmento="eletro_eletronicos", parcelamento_max=12,
                 canais=[Canal(tipo="marketplace_proprio", prova=ev()), Canal(tipo="app", prova=ev()),
                         Canal(tipo="lojas_fisicas", prova=ev())],
                 tem_variacoes=True, complicadores=[Complicador(tipo="sellers_terceiros", prova=ev())])
    r = regras.avaliar(res(), sc, sl, None, None, None, hoje=HOJE)
    v = {c: n.valor for c, n in r.notas.items()}
    assert v["C1"] == 5 and v["C4"] == 5 and v["C5"] == 5 and v["C6"] == 5 and v["C3"] == 5
    assert r.squad_sugerido == "Enterprise"
    assert r.justificativa_squad.startswith("Enterprise por âncora: C4 = 5")
    assert "Enterprise" in r.squads_elegiveis
    assert r.nivel_risco_auto == "OK"
    assert r.notas["C1"].evidencia == "C1: 5.000 URLs de produto (sitemap.xml)"
    assert r.produtos_fit and r.fit["Pagamentos"] == 70
    assert any("Split" in p for p in r.pontos_atencao)


def test_curso_por_assinatura_digital():
    sc = sc_base(plataforma="Hotmart", ticket_mediano=97.0, precos=[97.0] * 5, idade_dominio_anos=4.0)
    sl = sl_base(segmento="livros_educacao", fisico_ou_digital="digital", recorrencia="principal",
                 recorrencia_prova=ev("plano mensal"),
                 expansao=[Expansao(tipo="lancamento", prova=ev())])
    r = regras.avaliar(res(), sc, sl, None, None, None, hoje=HOJE)
    assert r.notas["C8"].valor == 5
    assert r.squad_sugerido == "Digital"
    assert r.fit["Assinaturas"] == 100


def test_loja_pequena_nuvemshop_long_tail():
    sc = sc_base(n_urls_produto=40, plataforma="Nuvemshop", ticket_mediano=80.0, precos=[80.0] * 6,
                 redes_sociais=["instagram.com/loja"], idade_dominio_anos=3.0)
    sl = sl_base()
    r = regras.avaliar(res(), sc, sl, None, None, None, hoje=HOJE)
    v = {c: n.valor for c, n in r.notas.items()}
    assert v["C1"] == 2 and v["C6"] == 3 and v["C7"] == 1 and v["C3"] == 1
    assert r.squad_sugerido == "Long tail"
    assert r.squads_elegiveis == []
    assert r.justificativa_squad.startswith("Long tail: nenhum squad elegível (score_enterprise ")
    assert r.confianca_roteamento == "alta"


def test_farmacia_proibido():
    sc = sc_base(n_urls_produto=3000, plataforma="VTEX")
    sl = sl_base(segmento="saude_farmacia", categorias_sensiveis=[CategoriaSensivel(
        categoria="drogas, anabolizantes, hormonios, medicamentos, substancias controladas, venenos e agrotoxicos",
        papel="principal", prova=ev("Medicamentos genéricos"))])
    r = regras.avaliar(res(), sc, sl, None, None, None, hoje=HOJE)
    assert r.nivel_risco_auto == "PROIBIDO"
    assert r.squad_sugerido == "Sem squad (proibido)"
    assert r.alertas_risco[0].startswith("[PROIBIDO] Categoria proibida")


# ---------------------------------------------------------------------------
# Bordas
# ---------------------------------------------------------------------------

def test_nota_vazia_nao_conta_como_ancora():
    # C4 = 5, C9 vazio, C1 vazio: só 1 âncora com nota -> não entra por âncora
    notas = N(C4=5, C2=0, C3=0, C5=0, C6=0, C7=0, C8=0, C10=0)
    s = regras.scores(notas, None)
    sug, _, eleg, _, _ = regras.alocar("OK", notas, s, "OK")
    assert "Enterprise" not in eleg and sug == "Long tail"
    # C7 vazio não ativa âncora de Growth
    notas = N(C3=5, C6=5, C8=0)
    _, _, eleg, _, _ = regras.alocar("OK", notas, {"enterprise": 0, "growth": 0, "cobertura": 1}, "OK")
    assert "Growth" not in eleg


def test_score_enterprise_36_sem_c4_c9_nao_e_enterprise():
    notas = N(C1=3, C4=3, C9=3, C8=0)
    s = {"enterprise": 3.6, "growth": 1.0, "digital": 1.0, "cobertura": 1.0}
    _, _, eleg, _, _ = regras.alocar("OK", notas, s, "OK")
    assert "Enterprise" not in eleg
    notas = N(C1=3, C4=4, C9=3, C8=0)
    _, _, eleg, _, just = regras.alocar("OK", notas, s, "OK")
    assert eleg == ["Enterprise"] and just.startswith("Enterprise por média")


def test_rede_social_nunca_enterprise():
    notas = N(C1=5, C4=5, C9=5, C8=0)
    s = {"enterprise": 4.9, "growth": 1.0, "digital": 1.0, "cobertura": 1.0}
    _, _, eleg, _, _ = regras.alocar("REDE_SOCIAL", notas, s, "OK")
    assert "Enterprise" not in eleg
    # notas para REDE_SOCIAL: só C3 e C8
    sc = SinaisCodigo(dominio="instagram.com", n_urls_produto=5000)
    sl = sl_base(seguidores_escritos=150_000)
    ns = regras.notas(sc, sl, "REDE_SOCIAL", 3, hoje=HOJE)
    assert ns["C3"].valor == 4 and ns["C8"].valor == 0
    assert all(ns[c].valor is None for c in ns if c not in ("C3", "C8"))


def test_cobertura_baixa_rebaixa_confianca():
    notas = N(C8=5)
    s = {"enterprise": None, "growth": None, "digital": 5.0, "cobertura": 0.5}
    sug, _, _, conf, just = regras.alocar("OK", notas, s, "OK")
    assert sug == "Digital" and conf == "baixa" and just.endswith("Confiança baixa.")


def test_sl_none_nao_quebra():
    sc = sc_base(n_urls_produto=100, plataforma="Shopify", ticket_mediano=200.0, precos=[200.0] * 5)
    r = regras.avaliar(res(), sc, None, None, None, None, hoje=HOJE)
    for c in ("C4", "C7", "C8", "C9"):
        assert r.notas[c].valor is None
    assert r.notas["C1"].valor == 3 and r.notas["C6"].valor == 4
    assert r.squad_sugerido is not None


def test_status_fora_da_fila_fica_vazio():
    assert regras.alocar("FORA_DO_AR", N(C8=5), {"cobertura": 1}, "OK") == (None, None, [], None, "")


def test_desempate_ancora_vence_media_e_justificativa():
    notas = {
        "C1": Nota(valor=5, evidencia="C1: 1.000+ produtos (sitemap.xml)"),
        "C2": Nota(valor=3), "C3": Nota(valor=5), "C5": Nota(valor=5), "C6": Nota(valor=5),
        "C4": Nota(valor=5, evidencia="C4: marketplace, app e lojas físicas (site)"),
        "C7": Nota(valor=2), "C8": Nota(valor=0), "C9": Nota(valor=4),
        "C10": Nota(), "C11": Nota(),
    }
    s = regras.scores(notas, None)
    sug, sec, eleg, conf, just = regras.alocar("OK", notas, s, "RESTRITO")
    assert (sug, sec, conf) == ("Enterprise", "Growth", "media")
    assert just.startswith("Enterprise por âncora: C4 = 5 (marketplace, app e lojas físicas), C9 = 4, "
                           "C1 = 5 (1.000+ produtos).")
    assert "Também elegível: Growth (média" in just
    assert "Desempate: âncora vence média. Confiança media. Análise prévia." in just


# ---------------------------------------------------------------------------
# Notas e risco: regras pontuais
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("n,esperado", [(9, 0), (10, 1), (30, 2), (50, 3), (300, 3), (301, 4), (1000, 4), (1001, 5)])
def test_regua_c1(n, esperado):
    assert regras.notas(sc_base(n_urls_produto=n), None, "OK", None)["C1"].valor == esperado


def test_c10_divergencia_e_procon():
    sc = sc_base(reputacao=Reputacao(consultado=True, ra_selo="Ótimo", cgov_indice_solucao=55))
    n = regras.notas(sc, None, "OK", None)["C10"]
    assert n.valor == 3 and "diverge" in n.evidencia     # (5 + 2) / 2 -> 3
    sc = sc_base(procon_lista=True)
    assert regras.notas(sc, None, "OK", None)["C10"].valor == 0
    assert regras.notas(sc_base(), None, "OK", None)["C10"].valor is None


def test_c5_cnpj_inativo_e_dominio():
    sc = sc_base(cnpj=DadosCNPJ(cnpj="1", situacao="BAIXADA", data_abertura="2000-01-01"))
    assert regras.notas(sc, None, "OK", None, hoje=HOJE)["C5"].valor == 0
    sc = sc_base(idade_dominio_anos=12.0)
    assert regras.notas(sc, None, "OK", None, hoje=HOJE)["C5"].valor == 4


def test_risco_joias_e_alertas_atencao():
    sl = sl_base(categorias_sensiveis=[CategoriaSensivel(
        categoria="Joias, metais e pedras preciosas, antiguidades e arte sem documentação de origem e fiscal",
        papel="principal", prova=ev("ouro 18k"))], mostra_cnpj=False)
    sc = sc_base(cnpj_encontrado_no_site=False, idade_dominio_anos=82 / 365)
    nivel, alertas = regras.risco(sc, sl, None)
    assert nivel == "ZONA_CINZENTA"
    assert "[ATENCAO] Domínio recente: registrado há 82 dias (RDAP)" in alertas
    assert any(a.startswith("[ATENCAO] CNPJ não encontrado") for a in alertas)
    sl2 = sl.model_copy(update={"documentacao_joias": ev("certificado de autenticidade")})
    assert regras.risco(sc, sl2, None)[0] == "ATENCAO"


def test_risco_suplemento_ok_e_ticket_restrito():
    assert regras.risco(sc_base(), sl_base(segmento="suplementos"), None) == ("OK", [])
    nivel, alertas = regras.risco(sc_base(ticket_mediano=15000.0), sl_base(), None)
    assert nivel == "RESTRITO" and alertas[0].startswith("[RESTRITO] Ticket elevado")
