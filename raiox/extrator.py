"""Extrator com Claude e trava contra invenção (T4).

O Claude só extrai sinais (SinaisLLM) com trecho literal e URL. Depois da
resposta, a trava confere cada Evidencia contra o texto coletado: trecho que
não aparece na página é descartado e registrado. Quem dá nota são as regras.

API pública:
    await extrair(dominio, paginas, plataforma, categorias) -> (sinais, descartes, motivo)
    aplicar_trava(sinais, paginas) -> (sinais_conferidos, descartes)

Erro nunca vira exceção: volta (None, [], "Extração falhou: <motivo>").

Teste manual nas 3 lojas das fixtures (precisa de ANTHROPIC_API_KEY no .env):
    .venv/bin/python -m raiox.extrator              # as 3 fixtures
    .venv/bin/python -m raiox.extrator tests/fixtures/loja_pequena_olicafes.json
"""
from __future__ import annotations

import asyncio
import re
import time
import unicodedata

from pydantic import ValidationError

from raiox import config
from raiox.modelos import Evidencia, Pagina, SinaisLLM
from raiox.prompts import montar_mensagem, montar_sistema, normalizar_categorias

MAX_TOKENS = 4000
MAX_TRECHO = 200
TIMEOUT_LLM = 120.0        # segundos por chamada (a primeira compila o esquema)
ESPERA_RETRY = 3.0         # espera curta antes da única nova tentativa

# Campos de SinaisLLM com uma Evidencia solta (opcional) e listas de itens com .prova.
CAMPOS_EVIDENCIA = ["segmento_prova", "recorrencia_prova", "cashback_fidelidade",
                    "sellers_terceiros", "documentacao_joias"]
CAMPOS_LISTA = ["canais", "expansao", "encolhimento", "complicadores",
                "categorias_sensiveis", "sinais_golpe"]


class _SemSaida(Exception):
    """Resposta sem JSON utilizável (ex.: cortada por max_tokens ou recusa)."""


# ---------------------------------------------------------------------------
# Trava contra invenção
# ---------------------------------------------------------------------------

def normalizar(texto: str) -> str:
    """Caixa e espaços normalizados (NFKC, casefold, espaços colapsados)."""
    texto = unicodedata.normalize("NFKC", texto or "").casefold()
    return re.sub(r"\s+", " ", texto).strip()


def _norm_url(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


def _conferir(ev: Evidencia | None, textos: dict[str, tuple[str, str]]) -> tuple[Evidencia | None, str]:
    """Devolve (evidência conferida, motivo do descarte ou "").

    textos: url normalizada -> (url original, texto normalizado).
    O trecho é cortado em 200 caracteres. Procura primeiro na página citada e,
    se não estiver lá (ou a URL não for uma das enviadas), em todas; quando
    acha em outra página, corrige a URL para a página onde o trecho está.
    """
    if ev is None:
        return None, ""
    trecho = (ev.trecho or "").strip()[:MAX_TRECHO].strip()
    alvo = normalizar(trecho)
    if not alvo:
        return None, "trecho vazio"
    citada = textos.get(_norm_url(ev.url))
    if citada and alvo in citada[1]:
        return Evidencia(trecho=trecho, url=citada[0]), ""
    for url_original, texto in textos.values():
        if alvo in texto:
            return Evidencia(trecho=trecho, url=url_original), ""
    return None, "trecho não encontrado no texto"


def aplicar_trava(sinais: SinaisLLM, paginas: list[Pagina]) -> tuple[SinaisLLM, list[str]]:
    """Confere todas as evidências. Não altera o objeto recebido."""
    textos = {_norm_url(p.url): (p.url, normalizar(p.texto)) for p in paginas}
    sinais = sinais.model_copy(deep=True)
    descartes: list[str] = []

    for campo in CAMPOS_EVIDENCIA:
        ev, motivo = _conferir(getattr(sinais, campo), textos)
        if motivo:
            extra = f" (segmento '{sinais.segmento}' mantido sem prova)" if campo == "segmento_prova" else ""
            descartes.append(f"{campo} descartado: {motivo}{extra}")
        # segmento_prova é obrigatória no modelo; sem prova vira None (o
        # segmento fica). Atribuição sem validação de propósito.
        setattr(sinais, campo, ev)

    for campo in CAMPOS_LISTA:
        mantidos = []
        for i, item in enumerate(getattr(sinais, campo)):
            ev, motivo = _conferir(item.prova, textos)
            if motivo:
                descartes.append(f"{campo}[{i}] descartado: {motivo}")
                continue
            item.prova = ev
            mantidos.append(item)
        setattr(sinais, campo, mantidos)

    return sinais, descartes


def _canonizar_categorias(sinais: SinaisLLM, categorias: list[tuple[str, str]]) -> None:
    """Ajusta a caixa/espaços do nome da categoria para o nome exato da lista."""
    por_norma = {normalizar(nome): nome for nome, _ in categorias}
    for item in sinais.categorias_sensiveis:
        item.categoria = por_norma.get(normalizar(item.categoria), item.categoria)


# ---------------------------------------------------------------------------
# Chamada ao Claude
# ---------------------------------------------------------------------------

def _novo_cliente():
    from anthropic import AsyncAnthropic
    # max_retries=0: a única nova tentativa é a nossa (ver _chamar).
    return AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY or None,
                          max_retries=0, timeout=TIMEOUT_LLM)


def _recuperavel(e: Exception) -> bool:
    """Limite de taxa, timeout, sobrecarga/5xx e falha de validação: tenta de novo."""
    import anthropic
    return isinstance(e, (anthropic.RateLimitError, anthropic.APITimeoutError,
                          anthropic.APIConnectionError, anthropic.InternalServerError,
                          ValidationError, _SemSaida, asyncio.TimeoutError))


def _descrever(e: Exception) -> str:
    import anthropic
    if isinstance(e, anthropic.RateLimitError):
        tipo = "limite de taxa (429)"
    elif isinstance(e, (anthropic.APITimeoutError, asyncio.TimeoutError)):
        tipo = "timeout"
    elif isinstance(e, anthropic.AuthenticationError):
        tipo = "autenticação recusada (confira ANTHROPIC_API_KEY)"
    elif isinstance(e, anthropic.APIStatusError):
        tipo = f"HTTP {e.status_code}"
    elif isinstance(e, anthropic.APIConnectionError):
        tipo = "falha de conexão"
    elif isinstance(e, ValidationError):
        tipo = f"resposta fora do esquema ({e.error_count()} erro(s))"
    elif isinstance(e, _SemSaida):
        tipo = "resposta sem JSON"
    else:
        tipo = type(e).__name__
    detalhe = re.sub(r"\s+", " ", str(e)).strip()[:160]
    return f"{tipo}: {detalhe}" if detalhe else tipo


async def _chamar(cliente, sistema: str, mensagem: str):
    resp = await cliente.messages.parse(
        model=config.CLAUDE_MODEL,
        max_tokens=MAX_TOKENS,
        system=sistema,
        messages=[{"role": "user", "content": mensagem}],
        output_format=SinaisLLM,
    )
    if resp.parsed_output is None:
        raise _SemSaida(f"stop_reason={getattr(resp, 'stop_reason', None)}")
    return resp


def _somar_uso(uso: dict, resp) -> None:
    u = getattr(resp, "usage", None)
    if u is None:
        return
    for campo in ("input_tokens", "output_tokens"):
        uso[campo] = uso.get(campo, 0) + (getattr(u, campo, 0) or 0)


async def extrair(dominio: str, paginas: list[Pagina], plataforma: str | None,
                  categorias=None, *, cliente=None,
                  uso: dict | None = None) -> tuple[SinaisLLM | None, list[str], str]:
    """Extrai SinaisLLM das páginas e aplica a trava contra invenção.

    categorias: None (usa CATEGORIAS_PADRAO), [(nome, nível)] ou a lista de
    planilha.ler_categorias_risco(). cliente: AsyncAnthropic (injetável nos
    testes). uso: se dado, recebe segundos, tentativas e tokens.

    Devolve (sinais, descartes, motivo). Sucesso -> motivo "". Erro ->
    (None, [], "Extração falhou: ..."). Nunca levanta exceção.
    """
    inicio = time.perf_counter()
    uso = uso if uso is not None else {}
    uso.update({"tentativas": 0, "input_tokens": 0, "output_tokens": 0})
    criado_aqui = False
    try:
        paginas = [Pagina(url=p.url, texto=(p.texto or "")[:config.MAX_CHARS_TEXTO])
                   for p in paginas or [] if (p.texto or "").strip()]
        if not paginas:
            return None, [], "Extração falhou: nenhuma página com texto"
        if cliente is None:
            if not config.ANTHROPIC_API_KEY:
                return None, [], "Extração falhou: ANTHROPIC_API_KEY não configurada"
            cliente = _novo_cliente()
            criado_aqui = True

        cats = normalizar_categorias(categorias)
        sistema = montar_sistema(cats)
        mensagem = montar_mensagem(dominio, paginas, plataforma)

        resp = None
        for tentativa in (1, 2):
            uso["tentativas"] = tentativa
            try:
                resp = await _chamar(cliente, sistema, mensagem)
                break
            except Exception as e:  # noqa: BLE001
                if tentativa == 1 and _recuperavel(e):
                    await asyncio.sleep(ESPERA_RETRY)
                    continue
                return None, [], f"Extração falhou: {_descrever(e)}"
        _somar_uso(uso, resp)

        sinais, descartes = aplicar_trava(resp.parsed_output, paginas)
        _canonizar_categorias(sinais, cats)
        return sinais, descartes, ""
    except Exception as e:  # noqa: BLE001 - nenhuma exceção escapa
        return None, [], f"Extração falhou: {_descrever(e)}"
    finally:
        uso["segundos"] = round(time.perf_counter() - inicio, 2)
        if criado_aqui:
            try:
                await cliente.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# Execução manual: python -m raiox.extrator [fixture.json ...]
# ---------------------------------------------------------------------------

FIXTURES_PADRAO = [
    "tests/fixtures/loja_grande_tokstok.json",
    "tests/fixtures/loja_digital_alura.json",
    "tests/fixtures/loja_pequena_olicafes.json",
]


def carregar_fixture(caminho) -> list[Pagina]:
    import json
    from pathlib import Path
    p = Path(caminho)
    if not p.is_absolute():
        p = config.RAIZ / p
    return [Pagina(**d) for d in json.loads(p.read_text(encoding="utf-8"))]


async def _rodar(caminhos: list[str]) -> list[dict]:
    from urllib.parse import urlparse
    relatorio = []
    for caminho in caminhos:
        paginas = carregar_fixture(caminho)
        dominio = urlparse(paginas[0].url).netloc if paginas else caminho
        uso: dict = {}
        sinais, descartes, motivo = await extrair(dominio, paginas, config.PLATAFORMA_DESCONHECIDA,
                                                  None, uso=uso)
        print(f"\n===== {dominio} ({caminho}) =====")
        print(f"tempo={uso.get('segundos')}s tentativas={uso.get('tentativas')} "
              f"input_tokens={uso.get('input_tokens')} output_tokens={uso.get('output_tokens')}")
        if motivo:
            print(motivo)
        if sinais is not None:
            print(sinais.model_dump_json(indent=2))
        for d in descartes:
            print("DESCARTE:", d)
        relatorio.append({"dominio": dominio, "motivo": motivo, "descartes": descartes, **uso})
    return relatorio


if __name__ == "__main__":
    import sys
    asyncio.run(_rodar(sys.argv[1:] or FIXTURES_PADRAO))
