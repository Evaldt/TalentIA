"""Testes offline da percepção (C11, tendência, sinais suspeitos, retrato sem rede)."""
import asyncio
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from raiox import percepcao as p
from raiox.modelos import Avaliacao, Reputacao

HOJE = date(2026, 12, 1)
TEXTOS = [
    "Entrega rápida e produto de ótima qualidade, chegou antes do prazo combinado",
    "O atendimento demorou a responder mas resolveram minha troca sem custo",
    "Produto veio com defeito e a devolução foi complicada pelo site",
    "Gostei da textura, mas o preço está um pouco alto para o tamanho",
    "Pagamento no pix aprovado na hora, recomendo a loja para amigos",
]


def av(nota, dias=10, texto=None, autor="Maria Souza", fonte="widget_site", i=0, **kw):
    return Avaliacao(fonte=fonte, url=f"https://loja.com.br/p/{i}", nota=nota,
                     data=(HOJE - timedelta(days=dias)).isoformat() if dias is not None else None,
                     texto=texto if texto is not None else f"Pedido {i}: {TEXTOS[i % 5]}",
                     autor=autor, **kw)


def espalhadas(notas, inicio=5, passo=7):
    return [av(n, dias=inicio + k * passo, i=k) for k, n in enumerate(notas)]


# --- C11: dados insuficientes ----------------------------------------------

def test_c11_none_com_menos_de_20():
    nota, det = p.c11(espalhadas([5] * 19), hoje=HOJE)
    assert nota is None
    assert "dados insuficientes" in det["motivo"]
    assert det["n_avaliacoes"] == 19


def test_c11_sem_avaliacoes_e_none_nao_zero():
    nota, det = p.c11([], hoje=HOJE)
    assert nota is None and "dados insuficientes" in det["motivo"]


def test_reclamacao_sem_nota_nao_conta_no_c11():
    avs = espalhadas([4] * 15) + [av(None, fonte="reclame_aqui", i=k) for k in range(10)]
    nota, det = p.c11(avs, hoje=HOJE)
    assert nota is None and det["n_avaliacoes"] == 15


def test_agregado_conta_como_n_agregado():
    ag = Avaliacao(fonte="jsonld", url="https://loja.com.br/p/1", nota=4.2, agregado=True, n_agregado=150)
    nota, det = p.c11([ag], hoje=HOJE)
    assert det["n_avaliacoes"] == 150
    assert nota == 4 and det["nota_ponderada"] == 4.2
    assert det["confianca"] == pytest.approx(150 * 0.4 * 0.5 * 0.25)
    assert det["tendencia"] is None  # agregado não tem data


# --- C11: régua ----------------------------------------------------------------

@pytest.mark.parametrize("nota,tend,dif,esperado", [
    (4.8, "estável", 0.0, 5), (4.8, None, None, 5), (4.6, "subindo", 0.4, 5),
    (4.6, "caindo", -0.4, 4), (4.2, "estável", 0.1, 4), (3.7, None, None, 3),
    (3.2, None, None, 2), (2.7, None, None, 1), (2.4, None, None, 0),
    (4.3, "caindo", -0.6, 0),
])
def test_regua_c11(nota, tend, dif, esperado):
    assert p.regua_c11(nota, tend, dif) == esperado


@pytest.mark.parametrize("notas,esperado", [
    ([5, 4] * 12 + [5] * 6, 5),          # 4,8
    ([4] * 30, 4), ([4, 3] * 15, 3), ([3] * 30, 2), ([3, 2] * 15, 1), ([2] * 30, 0),
])
def test_c11_ponta_a_ponta(notas, esperado):
    nota, det = p.c11(espalhadas(notas, passo=3), hoje=HOJE)
    assert nota == esperado, det


# --- pesos ---------------------------------------------------------------------

def test_peso_avaliador():
    base = av(5)
    assert p.peso_avaliador(base) == 0.5
    assert p.peso_avaliador(av(5, compra_verificada=True, n_avaliacoes_autor=20)) == 1.0
    assert p.peso_avaliador(av(5, autor="Cliente", n_avaliacoes_autor=1)) == 0.2
    assert p.peso_avaliador(av(5, autor="A.", n_avaliacoes_autor=1), so_nota_5=True) == 0.1
    assert p.peso_avaliador(av(5, autor=None)) == p.PESO_AVALIADOR_SEM_DADOS


def test_recencia_e_fonte():
    assert p.recencia(av(5, dias=30), HOJE) == 1.0
    assert p.recencia(av(5, dias=250), HOJE) == 0.5
    assert p.recencia(av(5, dias=500), HOJE) == 0.25
    assert p.recencia(av(5, dias=None), HOJE) == 0.25
    assert p.peso_fonte(av(5, fonte="google")) == 0.7
    assert p.peso_fonte(av(5, fonte="reclame_aqui")) == 1.0


def test_compra_verificada_pesa_mais():
    avs = ([av(5, i=k, compra_verificada=True, dias=5 + k) for k in range(10)]
           + [av(2, i=k + 10, autor="Cliente", n_avaliacoes_autor=1, dias=5 + k) for k in range(10)])
    _, det = p.c11(avs, hoje=HOJE)
    assert det["nota_ponderada"] > 3.5  # média simples seria 3,5


# --- tendência -----------------------------------------------------------------

def test_tendencia_caindo():
    avs = [av(3, dias=10 + k, i=k) for k in range(12)] + [av(4.5, dias=220 + k, i=k + 20) for k in range(12)]
    tend, dif = p.tendencia(avs, HOJE)
    assert tend == "caindo" and dif == pytest.approx(-1.5)
    nota, det = p.c11(avs, hoje=HOJE)
    assert nota == 0 and det["tendencia"] == "caindo"  # caiu mais de 0,5 ponto


def test_tendencia_subindo_e_estavel():
    sub = [av(5, dias=10 + k, i=k) for k in range(10)] + [av(4, dias=220 + k, i=k + 20) for k in range(10)]
    assert p.tendencia(sub, HOJE)[0] == "subindo"
    est = [av(4, dias=10 + k, i=k) for k in range(10)] + [av(4.2, dias=220 + k, i=k + 20) for k in range(10)]
    assert p.tendencia(est, HOJE)[0] == "estável"


def test_tendencia_sem_periodo_anterior():
    assert p.tendencia([av(5, dias=10, i=k) for k in range(25)], HOJE) == (None, None)


def test_queda_leve_bloqueia_o_5():
    avs = [av(4.6, dias=10 + k, i=k) for k in range(15)] + [av(5, dias=220 + k, i=k + 20) for k in range(15)]
    nota, det = p.c11(avs, hoje=HOJE)
    assert det["tendencia"] == "caindo" and det["nota_ponderada"] >= 4.5
    assert nota == 4


# --- sinais suspeitos ----------------------------------------------------------

def _prefixo(alertas):
    return all(a.startswith("[ATENCAO] Avaliações com baixa credibilidade: ") and a.endswith(")")
               for a in alertas)


def test_suspeito_rajada_em_3_dias():
    avs = espalhadas([4] * 14, inicio=10, passo=11) + [av(5, dias=40 + (k % 3), i=100 + k) for k in range(8)]
    alertas = p.sinais_suspeitos(avs)
    assert len(alertas) == 1 and _prefixo(alertas)
    assert "8 de 22 avaliações datadas" in alertas[0] and "janela de 3 dias" in alertas[0]
    assert "widget_site" in alertas[0] and "https://loja.com.br/p/" in alertas[0]


def test_sem_rajada_quando_espalhadas():
    assert p.sinais_suspeitos(espalhadas([4, 5] * 10, passo=9)) == []


def test_suspeito_textos_quase_iguais():
    copia = "Amei o produto chegou super rápido e bem embalado recomendo"
    avs = espalhadas([4] * 10, passo=20) + [av(5, dias=30 * k, i=50 + k, texto=f"{copia} {k}") for k in range(3)]
    alertas = p.sinais_suspeitos(avs)
    assert len(alertas) == 1 and _prefixo(alertas)
    assert "3 avaliações começam com as mesmas 8 palavras" in alertas[0]
    assert '"amei o produto chegou super rapido e bem"' in alertas[0]


def test_duas_copias_nao_bastam():
    copia = "Amei o produto chegou super rápido e bem embalado recomendo"
    avs = [av(5, dias=40 * k, i=k, texto=copia) for k in range(2)]
    assert p.sinais_suspeitos(avs) == []


def test_suspeito_quase_tudo_nota_5():
    alertas = p.sinais_suspeitos(espalhadas([5] * 25, passo=9))
    assert len(alertas) == 1 and "25 de 25 avaliações individuais (100%) são nota 5" in alertas[0]
    assert p.sinais_suspeitos(espalhadas([5] * 19, passo=9)) == []          # menos de 20
    assert p.sinais_suspeitos(espalhadas([5] * 20 + [4] * 2, passo=9)) == []  # 91%


def test_suspeito_agregado_perfeito():
    ag = Avaliacao(fonte="jsonld", url="https://loja.com.br/p/9", nota=5.0, agregado=True, n_agregado=40)
    alertas = p.sinais_suspeitos([ag])
    assert len(alertas) == 1 and "mais de 95% de notas 5" in alertas[0] and "https://loja.com.br/p/9" in alertas[0]


def test_suspeito_site_acima_do_reclame_aqui():
    ag = Avaliacao(fonte="jsonld", url="https://loja.com.br/p/9", nota=4.8, agregado=True, n_agregado=300)
    rep = Reputacao(consultado=True, ra_selo="Ruim", ra_url="https://www.reclameaqui.com.br/empresa/loja/")
    alertas = p.sinais_suspeitos([ag], rep)
    assert len(alertas) == 1 and _prefixo(alertas)
    assert "nota do site 4,80" in alertas[0] and 'selo "Ruim"' in alertas[0]
    assert "reclameaqui.com.br/empresa/loja" in alertas[0]
    # com selo Bom (teto 3,95) a diferença é < 1,5: sem alerta
    assert p.sinais_suspeitos([ag], Reputacao(consultado=True, ra_selo="Bom")) == []


def test_suspeito_site_acima_de_avaliacoes_do_ra():
    avs = ([av(5, fonte="widget_site", i=k, dias=9 * k) for k in range(5)]
           + [av(2, fonte="reclame_aqui", i=k + 10, dias=9 * k + 4) for k in range(5)])
    alertas = p.sinais_suspeitos(avs)
    assert any("nota média 2,00 no Reclame Aqui" in a for a in alertas)


def test_suspeitas_pesam_menos_no_c11():
    copia = "Produto excelente entrega rapida recomendo demais para todos voces"
    boas = espalhadas([3] * 20, passo=8)
    falsas = [av(5, dias=8 * k + 3, i=200 + k, texto=f"{copia} {k}") for k in range(6)]
    _, det = p.c11(boas + falsas, hoje=HOJE)
    assert det["alertas"]
    sem_desconto = (20 * 3 + 6 * 5) / 26
    assert det["nota_ponderada"] < sem_desconto


# --- retrato -------------------------------------------------------------------

def _amostra():
    return espalhadas([5, 4, 2, 4, 5] * 5, passo=6)


def test_retrato_sem_chave_degrada_com_motivo(monkeypatch):
    monkeypatch.setattr(p.config, "ANTHROPIC_API_KEY", "")
    linha = asyncio.run(p.retrato(7, "loja.com.br", _amostra(), hoje=HOJE))
    assert set(p.COLUNAS_PERCEPCAO) <= set(linha)
    assert linha["id"] == 7 and linha["n_avaliacoes"] == 25
    assert "ANTHROPIC_API_KEY ausente" in linha["limites"]
    assert linha["temas_elogio"] and linha["temas_reclamacao"]
    exemplos = linha["exemplos"].split(" | ")
    assert 1 <= len(exemplos) <= 3 and all("https://loja.com.br/p/" in e for e in exemplos)
    assert linha["c11"] is not None


def test_retrato_sem_avaliacoes():
    linha = asyncio.run(p.retrato(1, "loja.com.br", [], hoje=HOJE, usar_llm=False))
    assert linha["nota_ponderada"] == "" and linha["c11"] is None
    assert "nenhuma avaliação pública" in linha["limites"]
    assert "dados insuficientes" in linha["c11_evidencia"]


class _ClienteFalso:
    def __init__(self, itens=None, erro=None):
        self.chamadas = []
        self._itens, self._erro = itens, erro
        self.messages = SimpleNamespace(parse=self._parse)

    async def _parse(self, **kw):
        self.chamadas.append(kw)
        if self._erro:
            raise self._erro
        return SimpleNamespace(parsed_output=p.ClassificacaoLote(itens=self._itens))


def test_retrato_com_llm_mockado():
    avs = _amostra()
    itens = [p.ClassificacaoTexto(indice=k, temas=["entrega e prazo"] if a.nota >= 4 else ["atendimento"],
                                  tipo="elogio" if a.nota >= 4 else "reclamacao",
                                  qualidade=1 if k % 2 else 3)
             for k, a in enumerate(avs)]
    cliente = _ClienteFalso(itens)
    linha = asyncio.run(p.retrato(2, "loja.com.br", avs, hoje=HOJE, cliente=cliente))
    assert len(cliente.chamadas) == 1
    assert cliente.chamadas[0]["output_format"] is p.ClassificacaoLote
    assert linha["temas_elogio"] == "entrega e prazo (20)"
    assert linha["temas_reclamacao"] == "atendimento (5)"
    assert "ANTHROPIC_API_KEY" not in linha["limites"]
    # qualidade < 2 pesa metade: confiança menor que sem o fator
    _, det = p.c11(avs, hoje=HOJE)
    assert linha["confianca"] < det["confianca"]


def test_retrato_llm_com_erro_nao_levanta():
    linha = asyncio.run(p.retrato(3, "loja.com.br", _amostra(), hoje=HOJE,
                                  cliente=_ClienteFalso(erro=RuntimeError("sem rede"))))
    assert "classificação por Claude falhou" in linha["limites"]
    assert linha["temas_elogio"]


def test_trecho_ate_150():
    assert len(p._trecho("palavra " * 100)) <= 150


def test_reviews_individuais_jsonld():
    ld = [{"@type": "Product", "aggregateRating": {"@type": "AggregateRating", "ratingValue": "4,5", "reviewCount": 30},
           "review": [{"@type": "Review", "author": {"@type": "Person", "name": "Ana"},
                       "datePublished": "2026-10-02T10:00:00", "reviewBody": "Chegou rápido",
                       "reviewRating": {"@type": "Rating", "ratingValue": 5}},
                      {"@type": "Review", "reviewRating": {"ratingValue": 8, "bestRating": 10}}]}]
    avs = p.avaliacoes_individuais_jsonld(ld, "https://loja.com.br/p/1")
    avs.sort(key=lambda a: -a.nota)
    assert [a.nota for a in avs] == [5.0, 4.0]
    assert avs[0].autor == "Ana" and avs[0].data == "2026-10-02" and avs[0].fonte == "widget_site"


def test_individuais_dentro_do_agregado_nao_contam_duas_vezes():
    url = "https://loja.com.br/p/1"
    ag = Avaliacao(fonte="jsonld", url=url, nota=4.0, agregado=True, n_agregado=30)
    ind = [Avaliacao(fonte="widget_site", url=url, nota=5, data=(HOJE - timedelta(days=k + 40)).isoformat(),
                     texto=f"Pedido {k} chegou bem", autor="Ana Lima") for k in range(5)]
    nota, det = p.c11([ag] + ind, hoje=HOJE)
    assert det["n_avaliacoes"] == 30
    assert 3.8 <= det["nota_ponderada"] <= 4.5


def test_rajada_usa_total_do_agregado_da_pagina():
    # a página mostra só as 10 mais recentes (todas em 3 dias), mas o produto tem 400
    url = "https://loja.com.br/p/1"
    ag = Avaliacao(fonte="jsonld", url=url, nota=4.7, agregado=True, n_agregado=400)
    ind = [Avaliacao(fonte="widget_site", url=url, nota=5, data=(HOJE - timedelta(days=k % 3)).isoformat(),
                     texto=f"Pedido {k} ok", autor="Ana Lima") for k in range(10)]
    assert not any("janela de 3 dias" in a for a in p.sinais_suspeitos([ag] + ind))
    assert any("janela de 3 dias" in a for a in p.sinais_suspeitos(ind))
