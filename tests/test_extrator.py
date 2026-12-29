"""Testes do extrator (T4). Offline: o cliente Anthropic é mockado.

O teste de integração (chama o Claude de verdade nas 3 fixtures) só roda com
ANTHROPIC_API_KEY configurada:
    .venv/bin/python -m pytest -q -s tests/test_extrator.py -k integracao
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from raiox import config, extrator
from raiox.extrator import aplicar_trava, carregar_fixture, extrair
from raiox.modelos import Pagina, SinaisLLM
from raiox.prompts import (CATEGORIAS_PADRAO, PROMPT_SISTEMA, formatar_categorias,
                           montar_mensagem, montar_sistema)

URL = "https://www.olicafes.com.br/"
FIXTURES = extrator.FIXTURES_PADRAO


@pytest.fixture(autouse=True)
def sem_espera(monkeypatch):
    monkeypatch.setattr(extrator, "ESPERA_RETRY", 0)


@pytest.fixture
def paginas():
    return carregar_fixture("tests/fixtures/loja_pequena_olicafes.json")


def ev(trecho, url=URL):
    return {"trecho": trecho, "url": url}


def sinais_base(**extra) -> SinaisLLM:
    dados = {
        "segmento": "alimentos_bebidas",
        "segmento_prova": ev("Café especial exótico, torra média, 250g."),
        "oferta_principal": "cafés especiais",
        "fisico_ou_digital": "fisico",
        "recorrencia": "nenhuma",
        "recorrencia_prova": None,
        "n_produtos_escrito": None,
        "canais": [],
        "meios_pagamento": [],
        "parcelamento_max": 12,
        "pix_desconto_pct": None,
        "cashback_fidelidade": None,
        "sellers_terceiros": None,
        "expansao": [],
        "encolhimento": [],
        "tem_variacoes": True,
        "complicadores": [],
        "categorias_sensiveis": [],
        "documentacao_joias": None,
        "mostra_cnpj": False,
        "mostra_endereco": False,
        "mostra_politica_troca": True,
        "mostra_contato": True,
        "sinais_golpe": [],
        "seguidores_escritos": None,
    }
    dados.update(extra)
    return SinaisLLM.model_validate(dados)


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

def test_categorias_padrao_16():
    niveis = [n for _, n in CATEGORIAS_PADRAO]
    assert len(CATEGORIAS_PADRAO) == 16
    assert niveis.count("PROIBIDO") == 13 and niveis.count("RESTRITO") == 3


def test_prompt_sistema_formatado():
    sistema = montar_sistema(None)
    assert sistema.startswith("Você é analista de novos parceiros da Appmax")
    assert "{categorias}" in PROMPT_SISTEMA and "{categorias}" not in sistema
    assert "- Veículos automotores (PROIBIDO)" in sistema
    assert sistema.endswith("- Veículos como motos, carros e patinetes (RESTRITO)")


def test_categorias_da_planilha_e_fallback():
    da_planilha = [{"categoria": "Cat A", "nivel": "PROIBIDO"},
                   {"categoria": "Sinais de fraude", "nivel": "ATENCAO"},
                   {"categoria": "Cat B", "nivel": "restrito"}]
    assert formatar_categorias(da_planilha) == "- Cat A (PROIBIDO)\n- Cat B (RESTRITO)"
    assert formatar_categorias([]) == formatar_categorias(None)


def test_montar_mensagem():
    msg = montar_mensagem("loja.com.br", [Pagina(url="https://a/", texto="um"),
                                          Pagina(url="https://a/b", texto="dois")], "VTEX")
    assert msg == ("Domínio: loja.com.br\nPlataforma detectada pelo código: VTEX\n\n"
                   "=== PÁGINA https://a/ ===\num\n\n=== PÁGINA https://a/b ===\ndois")


def test_fixtures_sao_list_pagina():
    for caminho in FIXTURES:
        paginas = carregar_fixture(caminho)
        assert paginas and all(p.texto.strip() for p in paginas)


# ---------------------------------------------------------------------------
# Trava contra invenção
# ---------------------------------------------------------------------------

def test_trecho_existente_fica_inventado_sai(paginas):
    s = sinais_base(
        canais=[{"tipo": "whatsapp_social", "prova": ev("Contato")},
                {"tipo": "lojas_fisicas", "prova": ev("Visite nossas 12 lojas físicas")}],
        expansao=[{"tipo": "lancamento", "prova": ev("Lançamentos")}],
        sinais_golpe=[{"tipo": "urgencia_falsa", "prova": ev("Só hoje: 90% off em tudo")}],
    )
    conferido, descartes = aplicar_trava(s, paginas)
    assert [c.tipo for c in conferido.canais] == ["whatsapp_social"]
    assert [e.tipo for e in conferido.expansao] == ["lancamento"]
    assert conferido.sinais_golpe == []
    assert "canais[1] descartado: trecho não encontrado no texto" in descartes
    assert "sinais_golpe[0] descartado: trecho não encontrado no texto" in descartes
    assert len(descartes) == 2
    # o original não é alterado
    assert len(s.canais) == 2


def test_normaliza_caixa_e_espacos(paginas):
    s = sinais_base(segmento_prova=ev("  CAFÉ LEVADO A   SÉRIO.\nO resto, nem tanto. "))
    conferido, descartes = aplicar_trava(s, paginas)
    assert descartes == []
    assert conferido.segmento_prova.trecho == "CAFÉ LEVADO A   SÉRIO.\nO resto, nem tanto."


def test_trecho_que_atravessa_linhas(paginas):
    # No texto coletado "Trocas e Devoluções" e "Iniciar sessão" estão em linhas seguidas.
    s = sinais_base(cashback_fidelidade=ev("Trocas e Devoluções Iniciar sessão"))
    conferido, descartes = aplicar_trava(s, paginas)
    assert descartes == [] and conferido.cashback_fidelidade is not None


def test_evidencia_opcional_inventada_vira_none(paginas):
    s = sinais_base(recorrencia="relevante",
                    recorrencia_prova=ev("Assine o Clube Oli e receba café todo mês"),
                    documentacao_joias=ev("Certificado de autenticidade incluso"))
    conferido, descartes = aplicar_trava(s, paginas)
    assert conferido.recorrencia_prova is None and conferido.documentacao_joias is None
    assert conferido.recorrencia == "relevante"  # só a prova cai; a regra decide o resto
    assert "recorrencia_prova descartado: trecho não encontrado no texto" in descartes
    assert "documentacao_joias descartado: trecho não encontrado no texto" in descartes


def test_segmento_mantido_sem_prova(paginas):
    s = sinais_base(segmento_prova=ev("A maior torrefação do Brasil"))
    conferido, descartes = aplicar_trava(s, paginas)
    assert conferido.segmento == "alimentos_bebidas"
    assert conferido.segmento_prova is None
    assert descartes == ["segmento_prova descartado: trecho não encontrado no texto "
                         "(segmento 'alimentos_bebidas' mantido sem prova)"]


def test_url_nao_enviada_procura_em_todas(paginas):
    outra = Pagina(url="https://www.olicafes.com.br/contato", texto="Fale conosco pelo WhatsApp")
    s = sinais_base(canais=[{"tipo": "whatsapp_social",
                             "prova": ev("fale conosco pelo whatsapp", "https://inventada.com/x")}])
    conferido, descartes = aplicar_trava(s, paginas + [outra])
    assert descartes == []
    assert conferido.canais[0].prova.url == "https://www.olicafes.com.br/contato"


def test_trecho_cortado_em_200():
    # o corte acontece antes da conferência: os 200 primeiros caracteres existem
    texto = Pagina(url=URL, texto="x" * 50 + "y" * 220)
    s2 = sinais_base(segmento_prova=ev("y" * 250))
    conferido2, descartes2 = aplicar_trava(s2, [texto])
    assert descartes2 == [] and len(conferido2.segmento_prova.trecho) == 200


def test_trecho_vazio_descartado(paginas):
    s = sinais_base(complicadores=[{"tipo": "personalizacao", "prova": ev("   ")}])
    conferido, descartes = aplicar_trava(s, paginas)
    assert conferido.complicadores == []
    assert descartes == ["complicadores[0] descartado: trecho vazio"]


# ---------------------------------------------------------------------------
# extrair() com cliente mockado
# ---------------------------------------------------------------------------

def _resp(sinais):
    return SimpleNamespace(parsed_output=sinais, stop_reason="end_turn",
                           usage=SimpleNamespace(input_tokens=1000, output_tokens=200))


class ClienteFalso:
    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.chamadas = []
        self.messages = self

    async def parse(self, **kwargs):
        self.chamadas.append(kwargs)
        r = self.respostas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


_REQ = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def _rate_limit():
    return anthropic.RateLimitError("limite", response=httpx.Response(429, request=_REQ), body=None)


def _rodar(cliente, paginas, **kw):
    return asyncio.run(extrair("olicafes.com.br", paginas, "Nuvemshop", None, cliente=cliente, **kw))


def test_extrair_sucesso_chama_parse_com_sinaisllm(paginas):
    s = sinais_base(canais=[{"tipo": "app", "prova": ev("Baixe nosso app")}])
    cliente = ClienteFalso([_resp(s)])
    uso = {}
    sinais, descartes, motivo = _rodar(cliente, paginas, uso=uso)
    assert motivo == ""
    assert sinais.segmento == "alimentos_bebidas" and sinais.canais == []
    assert descartes == ["canais[0] descartado: trecho não encontrado no texto"]
    k = cliente.chamadas[0]
    assert k["output_format"] is SinaisLLM
    assert k["model"] == config.CLAUDE_MODEL and k["max_tokens"] == 4000
    assert "- Ingressos para shows, teatro, festivais e eventos (RESTRITO)" in k["system"]
    assert k["messages"][0]["role"] == "user"
    assert k["messages"][0]["content"].startswith(
        "Domínio: olicafes.com.br\nPlataforma detectada pelo código: Nuvemshop\n\n=== PÁGINA ")
    assert uso["tentativas"] == 1 and uso["input_tokens"] == 1000 and uso["output_tokens"] == 200
    assert "segundos" in uso


def test_limite_de_taxa_tenta_uma_vez_mais(paginas):
    cliente = ClienteFalso([_rate_limit(), _resp(sinais_base())])
    sinais, _, motivo = _rodar(cliente, paginas)
    assert motivo == "" and sinais is not None and len(cliente.chamadas) == 2


def test_falha_duas_vezes_vira_motivo(paginas):
    cliente = ClienteFalso([_rate_limit(), anthropic.APITimeoutError(request=_REQ)])
    sinais, descartes, motivo = _rodar(cliente, paginas)
    assert sinais is None and descartes == []
    assert motivo.startswith("Extração falhou: timeout")
    assert len(cliente.chamadas) == 2


def test_falha_de_validacao_tenta_de_novo(paginas):
    from pydantic import ValidationError
    try:
        SinaisLLM.model_validate_json("{}")
    except ValidationError as e:
        erro = e
    cliente = ClienteFalso([erro, _resp(None)])
    sinais, _, motivo = _rodar(cliente, paginas)
    assert sinais is None and motivo.startswith("Extração falhou: resposta sem JSON")
    assert len(cliente.chamadas) == 2


def test_erro_nao_recuperavel_sem_nova_tentativa(paginas):
    erro = anthropic.AuthenticationError("chave inválida",
                                         response=httpx.Response(401, request=_REQ), body=None)
    cliente = ClienteFalso([erro, _resp(sinais_base())])
    sinais, _, motivo = _rodar(cliente, paginas)
    assert sinais is None and "autenticação" in motivo and len(cliente.chamadas) == 1


def test_excecao_qualquer_nao_escapa(paginas):
    cliente = ClienteFalso([RuntimeError("boom")])
    assert _rodar(cliente, paginas) == (None, [], "Extração falhou: RuntimeError: boom")


def test_sem_chave_vira_motivo(paginas, monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    sinais, descartes, motivo = asyncio.run(extrair("olicafes.com.br", paginas, None, None))
    assert (sinais, descartes) == (None, [])
    assert motivo == "Extração falhou: ANTHROPIC_API_KEY não configurada"


def test_sem_paginas_vira_motivo():
    cliente = ClienteFalso([])
    assert _rodar(cliente, [Pagina(url=URL, texto="  ")]) == (
        None, [], "Extração falhou: nenhuma página com texto")
    assert cliente.chamadas == []


def test_categoria_sensivel_canonizada(paginas):
    s = sinais_base(categorias_sensiveis=[{"categoria": "veículos AUTOMOTORES", "papel": "parte_do_mix",
                                           "prova": ev("Café levado a sério.")}])
    sinais, _, _ = _rodar(ClienteFalso([_resp(s)]), paginas)
    assert sinais.categorias_sensiveis[0].categoria == "Veículos automotores"


# ---------------------------------------------------------------------------
# Integração: chama o Claude de verdade nas 3 lojas (precisa de chave)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not config.ANTHROPIC_API_KEY, reason="sem ANTHROPIC_API_KEY (teste de integração)")
@pytest.mark.parametrize("caminho", FIXTURES)
def test_integracao_claude_tres_lojas(caminho):
    paginas = carregar_fixture(caminho)
    dominio = httpx.URL(paginas[0].url).host
    uso = {}
    sinais, descartes, motivo = asyncio.run(
        extrair(dominio, paginas, config.PLATAFORMA_DESCONHECIDA, None, uso=uso))
    print(f"\n{dominio}: {uso}")
    print(motivo or sinais.model_dump_json(indent=2))
    for d in descartes:
        print("DESCARTE:", d)
    assert motivo == "", motivo
    assert sinais is not None
