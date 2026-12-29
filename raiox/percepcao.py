"""Percepção dos usuários: nota C11 e retrato do Desafio 02 (sem LLM na nota).

API pública:
    nota, detalhes = c11(avaliacoes)                     # C11 de 0 a 5, ou None
    alertas = sinais_suspeitos(avaliacoes, reputacao)    # "[ATENCAO] Avaliações com baixa credibilidade: ..."
    linha = await retrato(id, dominio, avaliacoes)       # colunas da aba percepcao

- C11 usa só avaliações de clientes com nota (estrelas). Reclamações formais
  (Reclame Aqui, Consumidor.gov.br) sem nota ficam no C10 e entram aqui só nos
  temas do retrato, para nada contar duas vezes.
- Menos de 20 avaliações = (None, "dados insuficientes"), nunca nota ruim.
- Avaliações suspeitas não são rotuladas como robô: só pesam menos e geram alerta.
- O Claude só classifica textos (temas, elogio/reclamação, qualidade). Sem
  ANTHROPIC_API_KEY ou com erro na chamada, o retrato sai com classificação por
  estrelas e palavras-chave e o motivo vai em `limites`. Nunca levanta exceção.

Uso avulso (retrato real de 2 ou 3 leads, grava saida/percepcao.json):
    python -m raiox.percepcao creamy.com.br sallve.com.br [--paginas 6] [--planilha]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import unicodedata
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Iterable, Literal

from pydantic import BaseModel, Field

from raiox import config
from raiox.modelos import Avaliacao, Reputacao

# ---------------------------------------------------------------------------
# Parâmetros (do enunciado da T6)
# ---------------------------------------------------------------------------

MIN_AVALIACOES = 20
PESO_FONTE = {"consumidor_gov": 1.0, "reclame_aqui": 1.0, "google": 0.7,
              "widget_site": 0.4, "jsonld": 0.4}
FONTES_RECLAMACAO = {"consumidor_gov", "reclame_aqui"}
PESO_AVALIADOR_SEM_DADOS = 0.5
PESO_AGREGADO = (0.4, 0.5, 0.25)          # fonte, avaliador, recência
FATOR_SUSPEITA = 0.5                       # avaliação suspeita pesa metade
FATOR_BAIXA_QUALIDADE = 0.5                # texto com qualidade < 2 pesa metade
LIMIAR_TENDENCIA = 0.3
QUEDA_FORTE = 0.5

# Cortes de reputação do Reclame Aqui (0 a 10) levados à escala 1 a 5. Usa o
# teto de cada faixa (o mais favorável à loja), para o alerta só sair com folga.
TETO_SELO_RA = {"RA1000": 5.0, "Ótimo": 5.0, "Bom": 3.95, "Regular": 3.45,
                "Ruim": 2.95, "Não recomendada": 2.45}

TEMAS = ["entrega e prazo", "atendimento", "qualidade do produto", "preço",
         "troca e devolução", "pagamento e cobrança", "site e app"]
COLUNAS_PERCEPCAO = ["id", "fontes_consultadas", "n_avaliacoes", "nota_ponderada", "confianca",
                     "tendencia", "temas_elogio", "temas_reclamacao", "exemplos",
                     "sinais_suspeitos", "limites"]

_RE_NOME_GENERICO = re.compile(
    r"^(cliente|comprador[a]?|consumidor[a]?|an[oô]nimo|anonymous|usu[aá]rio|user|visitante|"
    r"guest|teste|test|admin|null|none|[a-z]\.?|[a-z]\.?\s?[a-z]\.?)(\s*\d+)?$", re.I)

# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def _data(texto: str | None) -> date | None:
    if not texto:
        return None
    try:
        return date.fromisoformat(str(texto)[:10])
    except ValueError:
        return None


def _meses(d: date, hoje: date) -> float:
    return (hoje - d).days / 30.44


def _normalizar(texto: str) -> list[str]:
    t = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    return re.findall(r"[a-z0-9]+", t)


def _nome_generico(autor: str | None) -> bool:
    return bool(autor) and bool(_RE_NOME_GENERICO.match(autor.strip()))


def _conta(a: Avaliacao) -> int:
    """Quantas avaliações o item representa (agregado JSON-LD vale n_agregado)."""
    if a.agregado:
        return max(int(a.n_agregado or 1), 1)
    return 1


def _usaveis(avaliacoes: Iterable[Avaliacao]) -> list[tuple[int, Avaliacao]]:
    """(índice original, avaliação) das que entram no C11: com nota de 1 a 5.
    Reclamação formal sem nota fica de fora (ela é do C10)."""
    saida = []
    for i, a in enumerate(avaliacoes):
        if a.nota is None or not 0 < a.nota <= 5:
            continue
        saida.append((i, a))
    return saida


def peso_fonte(a: Avaliacao) -> float:
    return PESO_AGREGADO[0] if a.agregado else PESO_FONTE.get(a.fonte, 0.4)


def peso_avaliador(a: Avaliacao, so_nota_5: bool | None = None) -> float:
    """Escala 1 a 10 dividida por 10. Sem dados do autor (ex.: agregado) = 0,5.

    `so_nota_5`: o autor só dá nota 5 (quando a fonte mostra). Campos opcionais
    que a fonte pode trazer além do modelo (tem_fotos) são lidos com getattr."""
    if a.agregado:
        return PESO_AGREGADO[1]
    tem_fotos = getattr(a, "tem_fotos", None)
    if (a.autor is None and a.compra_verificada is None and a.n_avaliacoes_autor is None
            and tem_fotos is None and so_nota_5 is None):
        return PESO_AVALIADOR_SEM_DADOS
    p = 5
    if a.compra_verificada:
        p += 3
    if a.n_avaliacoes_autor is not None and a.n_avaliacoes_autor > 10:
        p += 2
    if tem_fotos:
        p += 1
    if a.n_avaliacoes_autor == 1:
        p -= 2
    if _nome_generico(a.autor):
        p -= 1
    if so_nota_5:
        p -= 2
    return min(max(p, 1), 10) / 10


def recencia(a: Avaliacao, hoje: date) -> float:
    if a.agregado:
        return PESO_AGREGADO[2]
    d = _data(a.data)
    if d is None:
        return 0.25
    m = _meses(d, hoje)
    if m <= 6:
        return 1.0
    if m <= 12:
        return 0.5
    return 0.25


def _autores_so_nota_5(avaliacoes: list[Avaliacao]) -> set[str]:
    """Autores com 3+ avaliações nesta amostra, todas nota 5 (o que a fonte mostra)."""
    notas: dict[str, list[float]] = {}
    for a in avaliacoes:
        if a.autor and not a.agregado and a.nota is not None and not _nome_generico(a.autor):
            notas.setdefault(a.autor.strip().lower(), []).append(a.nota)
    return {k for k, v in notas.items() if len(v) >= 3 and all(n >= 5 for n in v)}


def _fmt(x: float) -> str:
    return f"{x:.2f}".replace(".", ",")


# ---------------------------------------------------------------------------
# Sinais suspeitos
# ---------------------------------------------------------------------------

def _alerta(prova: str, fonte: str) -> str:
    return f"[ATENCAO] Avaliações com baixa credibilidade: {prova} ({fonte})"


def _fonte_de(itens: list[Avaliacao]) -> str:
    fontes = sorted({a.fonte for a in itens})
    urls = sorted({a.url for a in itens if a.url})
    texto = ", ".join(fontes)
    if urls:
        texto += f"; ex.: {urls[0]}" + (f" e mais {len(urls) - 1} URL(s)" if len(urls) > 1 else "")
    return texto


def _total_por_url(avaliacoes: list[Avaliacao], amostra: list[Avaliacao]) -> int:
    """Total de avaliações das URLs da amostra: o maior entre o que foi visto e o agregado."""
    vistas = Counter(a.url for a in amostra)
    agregado = {}
    for a in avaliacoes:
        if a.agregado and a.n_agregado:
            agregado[a.url] = max(agregado.get(a.url, 0), a.n_agregado)
    return sum(max(n, agregado.get(u, 0)) for u, n in vistas.items())


def _analisar_suspeitos(avaliacoes: list[Avaliacao], reputacao: Reputacao | None = None
                        ) -> tuple[list[str], set[int]]:
    """-> (alertas, índices das avaliações suspeitas, que pesam menos no C11)."""
    alertas: list[str] = []
    suspeitas: set[int] = set()
    individuais = [(i, a) for i, a in enumerate(avaliacoes) if not a.agregado]

    # 1) mais de 30% das avaliações datadas numa janela de 3 dias
    datadas = sorted(((d, i, a) for i, a in individuais if (d := _data(a.data))), key=lambda x: x[0])
    if len(datadas) >= 10:
        melhor = (0, 0, 0)  # (quantidade, início, fim) em posições de `datadas`
        j = 0
        for k in range(len(datadas)):
            while datadas[k][0] - datadas[j][0] > timedelta(days=2):
                j += 1
            if k - j + 1 > melhor[0]:
                melhor = (k - j + 1, j, k)
        n, j, k = melhor
        # A página costuma mostrar só as avaliações mais recentes de cada produto; o
        # total real de cada URL vem do agregado (JSON-LD) da mesma página.
        total = _total_por_url(avaliacoes, [x[2] for x in datadas])
        if n / total > 0.30:
            grupo = [x[2] for x in datadas[j:k + 1]]
            suspeitas.update(x[1] for x in datadas[j:k + 1])
            base = f"{len(datadas)} avaliações datadas" if total == len(datadas) else \
                f"{total} avaliações das mesmas páginas"
            alertas.append(_alerta(
                f"{n} de {base} ({n / total:.0%}) foram publicadas "
                f"entre {datadas[j][0].isoformat()} e {datadas[k][0].isoformat()} (janela de 3 dias)",
                _fonte_de(grupo)))

    # 2) textos quase iguais: mesmas 8 primeiras palavras em 3 ou mais avaliações
    grupos: dict[tuple[str, ...], list[int]] = {}
    for i, a in individuais:
        palavras = _normalizar(a.texto or "")
        if len(palavras) >= 8:
            grupos.setdefault(tuple(palavras[:8]), []).append(i)
    for chave, idx in grupos.items():
        if len(idx) >= 3:
            suspeitas.update(idx)
            alertas.append(_alerta(
                f"{len(idx)} avaliações começam com as mesmas 8 palavras: \"{' '.join(chave)}\"",
                _fonte_de([avaliacoes[i] for i in idx])))

    # 3) mais de 95% de notas 5 com 20 avaliações ou mais
    com_nota = [(i, a) for i, a in individuais if a.nota is not None]
    if len(com_nota) >= MIN_AVALIACOES:
        cinco = [i for i, a in com_nota if a.nota >= 5]
        if len(cinco) / len(com_nota) > 0.95:
            suspeitas.update(cinco)
            alertas.append(_alerta(
                f"{len(cinco)} de {len(com_nota)} avaliações individuais ({len(cinco) / len(com_nota):.0%}) "
                f"são nota 5", _fonte_de([a for _, a in com_nota])))
    for i, a in enumerate(avaliacoes):
        # média > 4,95 só é possível com menos de 5% de notas abaixo de 5
        if a.agregado and a.nota is not None and a.nota > 4.95 and (a.n_agregado or 0) >= MIN_AVALIACOES:
            suspeitas.add(i)
            alertas.append(_alerta(
                f"média publicada {_fmt(a.nota)} em {a.n_agregado} avaliações: só é possível com "
                f"mais de 95% de notas 5",
                _fonte_de([a])))

    # 4) nota do site 1,5 ponto ou mais acima da reputação do Reclame Aqui
    site = [(a.nota, _conta(a)) for a in avaliacoes
            if a.fonte in ("widget_site", "jsonld") and a.nota is not None]
    ra = [a for a in avaliacoes if a.fonte == "reclame_aqui" and a.nota is not None]
    nota_ra, prova_ra, url_ra = None, "", ""
    if ra:
        nota_ra = sum(a.nota for a in ra) / len(ra)
        prova_ra, url_ra = f"nota média {_fmt(nota_ra)} no Reclame Aqui", ra[0].url
    elif reputacao and reputacao.ra_selo in TETO_SELO_RA:
        nota_ra = TETO_SELO_RA[reputacao.ra_selo]
        prova_ra = f"selo \"{reputacao.ra_selo}\" no Reclame Aqui (no máximo {_fmt(nota_ra)} em 5)"
        url_ra = reputacao.ra_url or "reclameaqui.com.br"
    if site and nota_ra is not None:
        n_site = sum(n for _, n in site)
        nota_site = sum(v * n for v, n in site) / n_site
        if nota_site - nota_ra >= 1.5:
            itens_site = [a for a in avaliacoes if a.fonte in ("widget_site", "jsonld") and a.nota is not None]
            suspeitas.update(i for i, a in enumerate(avaliacoes)
                             if a.fonte in ("widget_site", "jsonld") and a.nota is not None)
            alertas.append(_alerta(
                f"nota do site {_fmt(nota_site)} em {n_site} avaliações contra {prova_ra}: "
                f"diferença de {_fmt(nota_site - nota_ra)} ponto(s)",
                f"{_fonte_de(itens_site)}; {url_ra}"))
    return alertas, suspeitas


def sinais_suspeitos(avaliacoes: list[Avaliacao], reputacao: Reputacao | None = None) -> list[str]:
    """Alertas "[ATENCAO] Avaliações com baixa credibilidade: {prova} ({fonte})".
    `reputacao` (opcional) dá o selo do Reclame Aqui quando não há avaliações dele."""
    return _analisar_suspeitos(list(avaliacoes), reputacao)[0]


# ---------------------------------------------------------------------------
# C11
# ---------------------------------------------------------------------------

def _media(pares: list[tuple[float, float]]) -> float | None:
    soma = sum(p for p, _ in pares)
    return sum(p * n for p, n in pares) / soma if soma > 0 else None


def tendencia(avaliacoes: list[Avaliacao], hoje: date | None = None,
              fatores: dict[int, float] | None = None) -> tuple[str | None, float | None]:
    """Nota dos últimos 6 meses menos a dos 6 anteriores (só avaliações datadas).
    -> ("subindo" | "caindo" | "estável", diferença) ou (None, None) sem dados nos dois períodos."""
    hoje = hoje or date.today()
    fatores = fatores or {}
    autores5 = _autores_so_nota_5(avaliacoes)
    recente, anterior = [], []
    for i, a in _usaveis(avaliacoes):
        d = _data(a.data)
        if a.agregado or d is None or d > hoje:
            continue
        p = (peso_fonte(a) * peso_avaliador(a, (a.autor or "").strip().lower() in autores5 or None)
             * fatores.get(i, 1.0))
        m = _meses(d, hoje)
        if m <= 6:
            recente.append((p, a.nota))
        elif m <= 12:
            anterior.append((p, a.nota))
    nr, na = _media(recente), _media(anterior)
    if nr is None or na is None:
        return None, None
    dif = nr - na
    rotulo = "subindo" if dif > LIMIAR_TENDENCIA else "caindo" if dif < -LIMIAR_TENDENCIA else "estável"
    return rotulo, round(dif, 2)


def _agregados_sem_individuais(usaveis: list[tuple[int, Avaliacao]]) -> dict[int, tuple[int, float]]:
    """Quando a mesma URL publica o agregado e algumas avaliações individuais, as
    individuais já estão dentro do agregado. Para não contar duas vezes, o agregado
    passa a valer só o resto: -> {índice do agregado: (n restante, nota do resto)}."""
    por_url: dict[str, list[Avaliacao]] = {}
    for _, a in usaveis:
        if not a.agregado:
            por_url.setdefault(a.url, []).append(a)
    saida = {}
    for i, a in usaveis:
        ind = por_url.get(a.url)
        if not a.agregado or not ind or not a.n_agregado:
            continue
        resto = a.n_agregado - len(ind)
        if resto <= 0:
            saida[i] = (0, a.nota)
            continue
        nota = (a.nota * a.n_agregado - sum(x.nota for x in ind)) / resto
        saida[i] = (resto, min(max(nota, 1.0), 5.0))
    return saida


def regua_c11(nota: float, tend: str | None, dif: float | None) -> int:
    """Régua do C11. Tendência desconhecida (sem datas) não bloqueia o 5."""
    if nota < 2.5 or (dif is not None and dif < -QUEDA_FORTE):
        return 0
    if nota >= 4.5:
        return 5 if tend in (None, "estável", "subindo") else 4
    if nota >= 4.0:
        return 4
    if nota >= 3.5:
        return 3
    if nota >= 3.0:
        return 2
    return 1


def c11(avaliacoes: list[Avaliacao], hoje: date | None = None,
        fatores: dict[int, float] | None = None,
        reputacao: Reputacao | None = None) -> tuple[int | None, dict]:
    """C11 Percepção. -> (nota 0 a 5 ou None, detalhes).

    detalhes: nota_ponderada, n_avaliacoes, confianca (soma dos pesos), tendencia,
    variacao_tendencia, fontes, evidencia, alertas (e motivo quando None).
    `fatores`: multiplicador extra por índice da lista (ex.: 0,5 para texto de
    baixa qualidade, vindo do retrato)."""
    avaliacoes = list(avaliacoes)
    hoje = hoje or date.today()
    fatores = dict(fatores or {})
    usaveis = _usaveis(avaliacoes)
    restantes = _agregados_sem_individuais(usaveis)
    n_total = sum(restantes.get(i, (_conta(a),))[0] for i, a in usaveis)
    fontes = sorted({a.fonte for _, a in usaveis})
    alertas, suspeitas = _analisar_suspeitos(avaliacoes, reputacao)
    detalhes: dict = {"nota_ponderada": None, "n_avaliacoes": n_total, "confianca": 0.0,
                      "tendencia": None, "variacao_tendencia": None, "fontes": fontes,
                      "alertas": alertas, "evidencia": ""}
    if n_total < MIN_AVALIACOES:
        detalhes["motivo"] = (f"dados insuficientes: {n_total} avaliação(ões) com nota, "
                              f"mínimo {MIN_AVALIACOES}")
        detalhes["evidencia"] = f"C11: {detalhes['motivo']}"
        return None, detalhes

    for i in suspeitas:
        fatores[i] = fatores.get(i, 1.0) * FATOR_SUSPEITA
    autores5 = _autores_so_nota_5(avaliacoes)
    pares = []
    for i, a in usaveis:
        so5 = True if (a.autor or "").strip().lower() in autores5 else getattr(a, "so_nota_5", None)
        p = peso_fonte(a) * peso_avaliador(a, so5) * recencia(a, hoje) * fatores.get(i, 1.0)
        n, valor = restantes.get(i, (_conta(a), a.nota))
        if n > 0:
            pares.append((p * n, valor))
    nota = _media(pares)
    if nota is None:
        detalhes["motivo"] = "dados insuficientes: pesos zerados"
        return None, detalhes
    tend, dif = tendencia(avaliacoes, hoje, fatores)
    valor = regua_c11(nota, tend, dif)
    detalhes.update({"nota_ponderada": round(nota, 2), "confianca": round(sum(p for p, _ in pares), 2),
                     "tendencia": tend, "variacao_tendencia": dif})
    urls = sorted({a.url for _, a in usaveis if a.url})
    trecho_tend = f", tendência {tend} ({dif:+.2f})".replace(".", ",") if tend else ", tendência sem datas"
    detalhes["evidencia"] = (f"C11: nota ponderada {_fmt(nota)} em {n_total} avaliações "
                             f"({', '.join(fontes)}){trecho_tend}"
                             + (f"; fonte: {urls[0]}" if urls else ""))
    return valor, detalhes


# ---------------------------------------------------------------------------
# Retrato (Desafio 02)
# ---------------------------------------------------------------------------

Tema = Literal["entrega e prazo", "atendimento", "qualidade do produto", "preço",
               "troca e devolução", "pagamento e cobrança", "site e app"]


class ClassificacaoTexto(BaseModel):
    indice: int = Field(description="Número do texto na lista enviada")
    temas: list[Tema] = Field(description="Temas tratados no texto; lista vazia se nenhum")
    tipo: Literal["elogio", "reclamacao", "neutro"]
    qualidade: int = Field(description="0 a 4: +1 específico, +1 traz prós e contras, "
                                       "+1 nota coerente com o texto, +1 vai além de 'top'")


class ClassificacaoLote(BaseModel):
    itens: list[ClassificacaoTexto]


SISTEMA_CLASSIFICACAO = (
    "Você classifica avaliações e reclamações de clientes de uma loja online brasileira. "
    "Para cada texto numerado devolva: os temas tratados (só da lista dada), se é elogio, "
    "reclamação ou neutro, e a qualidade de 0 a 4 (some 1 ponto para cada: é específico; "
    "traz prós e contras; a nota em estrelas é coerente com o texto; vai além de 'top', "
    "'ótimo', 'recomendo'). Use só o que está escrito; não invente. Devolva um item por texto.")

PALAVRAS_TEMA = {
    "entrega e prazo": ["entrega", "entregue", "chegou", "chegaram", "prazo", "frete", "correio",
                        "transportadora", "atras", "demor", "rapido", "rapida", "rastre"],
    "atendimento": ["atendimento", "atendente", "sac", "suporte", "respond", "contato", "whatsapp"],
    "qualidade do produto": ["qualidade", "produto", "material", "textura", "cheiro", "resultado",
                             "funciona", "defeito", "quebr", "durab", "tecido", "tamanho", "pele"],
    "preço": ["preco", "caro", "barato", "custo", "valor", "promocao", "desconto"],
    "troca e devolução": ["troca", "trocar", "devolu", "devolver", "reembolso", "estorno", "arrepend"],
    "pagamento e cobrança": ["pagamento", "cobranca", "cobrad", "cartao", "boleto", "pix", "parcel", "fatura"],
    "site e app": ["site", "aplicativo", "app", "checkout", "carrinho", "cupom", "login", "cadastro"],
}


def _classificar_local(textos: list[tuple[int, Avaliacao]]) -> list[ClassificacaoTexto]:
    """Classificação sem LLM: temas por palavra-chave, elogio/reclamação pelas estrelas
    (>= 4 elogio, <= 2 reclamação; reclamação formal é reclamação)."""
    saida = []
    for k, (_, a) in enumerate(textos):
        palavras = " ".join(_normalizar(a.texto or ""))
        temas = [t for t, termos in PALAVRAS_TEMA.items() if any(p in palavras for p in termos)]
        if a.fonte in FONTES_RECLAMACAO and a.nota is None:
            tipo = "reclamacao"
        elif a.nota is None:
            tipo = "neutro"
        else:
            tipo = "elogio" if a.nota >= 4 else "reclamacao" if a.nota <= 2 else "neutro"
        n = len(palavras.split())
        qualidade = (1 if n >= 12 else 0) + (1 if temas else 0) + (1 if n >= 25 else 0)
        saida.append(ClassificacaoTexto(indice=k, temas=temas, tipo=tipo, qualidade=qualidade))
    return saida


async def _classificar_llm(textos: list[tuple[int, Avaliacao]], cliente=None) -> list[ClassificacaoTexto]:
    """Uma chamada a client.messages.parse com o modelo pydantic ClassificacaoLote."""
    if cliente is None:
        from anthropic import AsyncAnthropic
        cliente = AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY, timeout=60, max_retries=1)
    linhas = []
    for k, (_, a) in enumerate(textos):
        estrelas = f"{a.nota:g} estrelas" if a.nota is not None else "sem nota (reclamação formal)"
        linhas.append(f"[{k}] ({estrelas}) {(a.texto or '')[:500]}")
    resposta = await cliente.messages.parse(
        model=config.CLAUDE_MODEL,
        max_tokens=8000,
        system=SISTEMA_CLASSIFICACAO,
        messages=[{"role": "user", "content":
                   f"Temas possíveis: {', '.join(TEMAS)}.\n\nTextos:\n" + "\n".join(linhas)}],
        output_format=ClassificacaoLote,
    )
    lote = resposta.parsed_output
    if lote is None:
        raise ValueError("resposta do Claude sem saída estruturada")
    validos = {}
    for item in lote.itens:
        if 0 <= item.indice < len(textos):
            item.qualidade = min(max(item.qualidade, 0), 4)
            validos[item.indice] = item
    return [validos[k] for k in sorted(validos)]


def _trecho(texto: str, limite: int = 150) -> str:
    t = " ".join(texto.split())
    return t if len(t) <= limite else t[:limite - 1].rsplit(" ", 1)[0] + "…"


MAX_TEXTOS_LLM = 80


async def retrato(id: int, dominio: str, avaliacoes: list[Avaliacao], *,
                  reputacao: Reputacao | None = None, limites_coleta: list[str] | None = None,
                  hoje: date | None = None, cliente=None, usar_llm: bool | None = None) -> dict:
    """Uma linha da aba percepcao (colunas COLUNAS_PERCEPCAO). Nunca levanta.

    `cliente`: AsyncAnthropic (ou dublê nos testes). `usar_llm=None` usa o Claude
    se houver ANTHROPIC_API_KEY ou cliente."""
    avaliacoes = list(avaliacoes)
    limites: list[str] = list(limites_coleta or [])
    textos = [(i, a) for i, a in enumerate(avaliacoes) if not a.agregado and (a.texto or "").strip()]
    if len(textos) > MAX_TEXTOS_LLM:
        limites.append(f"{len(textos)} textos encontrados; classificados os {MAX_TEXTOS_LLM} mais recentes")
        textos = sorted(textos, key=lambda x: x[1].data or "", reverse=True)[:MAX_TEXTOS_LLM]

    classes: list[ClassificacaoTexto] = []
    if usar_llm is None:
        usar_llm = cliente is not None or bool(config.ANTHROPIC_API_KEY)
    if textos:
        if usar_llm:
            try:
                classes = await _classificar_llm(textos, cliente)
                if len(classes) < len(textos):
                    limites.append(f"Claude classificou {len(classes)} de {len(textos)} textos")
            except Exception as e:  # noqa: BLE001
                limites.append(f"classificação por Claude falhou ({type(e).__name__}: {str(e)[:80]}); "
                               "usada classificação por estrelas e palavras-chave")
                classes = _classificar_local(textos)
        else:
            limites.append("classificação de temas sem Claude (ANTHROPIC_API_KEY ausente): "
                           "temas por palavras-chave e elogio/reclamação pelas estrelas")
            classes = _classificar_local(textos)

    # texto com qualidade < 2 pesa metade no C11
    fatores = {textos[c.indice][0]: FATOR_BAIXA_QUALIDADE for c in classes if c.qualidade < 2}
    nota, det = c11(avaliacoes, hoje=hoje, fatores=fatores, reputacao=reputacao)

    elogios, reclamacoes = Counter(), Counter()
    for c in classes:
        alvo = elogios if c.tipo == "elogio" else reclamacoes if c.tipo == "reclamacao" else None
        if alvo is not None:
            alvo.update(set(c.temas))

    def top(cont: Counter) -> str:
        return ", ".join(f"{t} ({n})" for t, n in cont.most_common(3))

    # até 3 exemplos reais: melhor elogio, pior reclamação e mais um, priorizando qualidade
    exemplos: list[str] = []
    por_tipo = {"elogio": [], "reclamacao": [], "neutro": []}
    for c in classes:
        por_tipo[c.tipo].append(c)
    escolhidos = []
    for tipo in ("reclamacao", "elogio", "reclamacao", "elogio", "neutro"):
        candidatos = sorted(por_tipo[tipo], key=lambda c: (-c.qualidade, c.indice))
        for c in candidatos:
            if c.indice not in escolhidos:
                escolhidos.append(c.indice)
                break
        if len(escolhidos) == 3:
            break
    for k in escolhidos:
        a = textos[k][1]
        rotulo = {"elogio": "elogio", "reclamacao": "reclamação", "neutro": "neutro"}[classes_por(classes, k).tipo]
        estrelas = f"{a.nota:g}★ " if a.nota is not None else ""
        exemplos.append(f"[{rotulo}] {estrelas}\"{_trecho(a.texto or '')}\" ({a.url})")

    if not avaliacoes:
        limites.append("nenhuma avaliação pública encontrada")
    elif not textos:
        limites.append("só há notas agregadas (JSON-LD), sem textos de clientes: temas e exemplos indisponíveis")
    if not any(a.data for a in avaliacoes if not a.agregado):
        limites.append("avaliações sem data: tendência não calculada")
    if reputacao is not None and not reputacao.consultado:
        limites.append("Reclame Aqui não consultado ou bloqueado: comparação site x RA indisponível")

    fontes_consultadas = sorted({a.fonte for a in avaliacoes})
    if reputacao is not None and reputacao.consultado and "reclame_aqui" not in fontes_consultadas:
        fontes_consultadas.append(f"reclame_aqui (selo: {reputacao.ra_selo or 'sem selo'})")

    return {
        "id": id,
        "dominio": dominio,
        "fontes_consultadas": ", ".join(fontes_consultadas),
        "n_avaliacoes": det["n_avaliacoes"],
        "nota_ponderada": det["nota_ponderada"] if det["nota_ponderada"] is not None else "",
        "confianca": det["confianca"],
        "tendencia": (f"{det['tendencia']} ({det['variacao_tendencia']:+.2f})" if det["tendencia"]
                      else "sem datas suficientes"),
        "temas_elogio": top(elogios),
        "temas_reclamacao": top(reclamacoes),
        "exemplos": " | ".join(exemplos),
        "sinais_suspeitos": " | ".join(det["alertas"]),
        "limites": " · ".join(dict.fromkeys(limites)),
        "c11": nota,
        "c11_evidencia": det["evidencia"],
    }


def classes_por(classes: list[ClassificacaoTexto], indice: int) -> ClassificacaoTexto:
    return next(c for c in classes if c.indice == indice)


# ---------------------------------------------------------------------------
# Avaliações individuais publicadas em JSON-LD (Review) nas páginas da loja
# ---------------------------------------------------------------------------

def _texto_autor(x) -> str | None:
    if isinstance(x, dict):
        x = x.get("name")
    if isinstance(x, list):
        x = x[0] if x else None
    return str(x).strip() or None if x else None


def avaliacoes_individuais_jsonld(jsonld: list, url: str) -> list[Avaliacao]:
    """Objetos schema.org Review com nota (reviewRating) publicados na página."""
    from raiox.coleta import _num, _objetos, _tipos

    saida: list[Avaliacao] = []
    for obj in _objetos(jsonld):
        if "Review" not in _tipos(obj):
            continue
        rating = obj.get("reviewRating") or {}
        if not isinstance(rating, dict):
            continue
        nota = _num(rating.get("ratingValue"))
        if nota is None:
            continue
        melhor = _num(rating.get("bestRating")) or 5.0
        if melhor > 0 and melhor != 5:
            nota = nota / melhor * 5
        texto = obj.get("reviewBody") or obj.get("description") or obj.get("name")
        d = _data(str(obj.get("datePublished") or obj.get("dateCreated") or "")[:10])
        av = Avaliacao(fonte="widget_site", url=url, nota=round(nota, 2),
                       texto=str(texto).strip() if texto else None,
                       data=d.isoformat() if d else None, autor=_texto_autor(obj.get("author")))
        if av not in saida:
            saida.append(av)
    return saida


async def coletar_avaliacoes_site(dominio: str, url: str, max_paginas: int = 6
                                  ) -> tuple[list[Avaliacao], list[str]]:
    """Baixa a home e até `max_paginas` páginas de produto ligadas a ela e junta as
    avaliações publicadas em JSON-LD (agregados + Review). Nunca levanta."""
    import httpx

    from raiox.coleta import HEADERS, RE_PRODUTO, analisar_html, avaliacoes_jsonld

    avs: list[Avaliacao] = []
    limites: list[str] = []
    try:
        async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True,
                                     timeout=config.TIMEOUT_HTTP) as c:
            r = await c.get(url)
            if r.status_code != 200:
                return [], [f"site respondeu HTTP {r.status_code}"]
            home = analisar_html(r.text, str(r.url))
            host = httpx.URL(str(r.url)).host
            produtos = []
            for u, _ in home.links:
                if httpx.URL(u).host == host and RE_PRODUTO.search(httpx.URL(u).path) and u not in produtos:
                    produtos.append(u)
            paginas = [home]
            if not produtos:
                limites.append("nenhuma página de produto ligada à home")

            async def baixar(u: str):
                try:
                    p = await c.get(u)
                    return analisar_html(p.text, str(p.url)) if p.status_code == 200 else None
                except Exception:  # noqa: BLE001
                    return None

            paginas += [p for p in await asyncio.gather(*(baixar(u) for u in produtos[:max_paginas])) if p]
    except Exception as e:  # noqa: BLE001
        return avs, [f"coleta de avaliações no site falhou: {type(e).__name__}: {str(e)[:80]}"]
    for p in paginas:
        for a in avaliacoes_jsonld(p.jsonld, p.url) + avaliacoes_individuais_jsonld(p.jsonld, p.url):
            if a not in avs:
                avs.append(a)
    if not any(not a.agregado for a in avs):
        limites.append(f"{len(paginas)} página(s) lidas sem avaliações individuais em JSON-LD "
                       "(widgets carregados por JavaScript não são lidos)")
    limites.append("Google e Consumidor.gov.br não consultados (sem fonte pública automatizável nesta versão)")
    return avs, limites


# ---------------------------------------------------------------------------
# Linha de comando: retrato real de 2 ou 3 leads
# ---------------------------------------------------------------------------

async def _retrato_dominio(id: int, entrada: str, max_paginas: int) -> dict:
    from raiox import coleta
    from raiox.normalizar import normalizar_lote

    r = normalizar_lote([(id, entrada)])[0]
    if r.status is not None or not r.dominio:
        return {"id": id, "dominio": entrada, "limites": f"URL não coletável: {r.status} {r.status_motivo}"}
    sinais, _, status, motivo = await coleta.coletar(r.dominio, r.url_limpa)
    extra, limites = await coletar_avaliacoes_site(r.dominio, r.url_limpa, max_paginas)
    avs = list(sinais.avaliacoes)
    for a in extra:
        if a not in avs:
            avs.append(a)
    limites = ([f"coleta: {status} {motivo}".strip()] if status != "OK" else []) + limites
    limites += [m for m in sinais.motivos if "Reclame Aqui" in m]
    linha = await retrato(id, r.dominio, avs, reputacao=sinais.reputacao, limites_coleta=limites)
    linha["avaliacoes"] = [a.model_dump(exclude_none=True) for a in avs]
    return linha


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m raiox.percepcao")
    ap.add_argument("urls", nargs="+", help="domínio ou URL de loja (2 ou 3)")
    ap.add_argument("--paginas", type=int, default=6, help="páginas de produto lidas por loja")
    ap.add_argument("--planilha", action="store_true", help="grava também a aba percepcao")
    ap.add_argument("--saida", default=str(config.DIR_SAIDA / "percepcao.json"))
    args = ap.parse_args(argv)

    async def todos():
        return await asyncio.gather(*(_retrato_dominio(i, u, args.paginas)
                                      for i, u in enumerate(args.urls, 1)))

    linhas = asyncio.run(todos())
    config.DIR_SAIDA.mkdir(parents=True, exist_ok=True)
    with open(args.saida, "w", encoding="utf-8") as f:
        json.dump({"gerado_em": datetime.now().isoformat(timespec="seconds"), "retratos": linhas},
                  f, ensure_ascii=False, indent=2)
    for l in linhas:
        print(f"{l.get('dominio')}: C11={l.get('c11')} nota={l.get('nota_ponderada')} "
              f"n={l.get('n_avaliacoes')} tendência={l.get('tendencia')}")
        if l.get("sinais_suspeitos"):
            print(f"  {l['sinais_suspeitos']}")
        print(f"  limites: {l.get('limites')}")
    print(f"salvo em {args.saida}")
    if args.planilha:
        try:
            from raiox import planilha
            planilha.gravar_aba("percepcao", COLUNAS_PERCEPCAO,
                                [[l.get(c, "") for c in COLUNAS_PERCEPCAO] for l in linhas])
            print("aba percepcao gravada")
        except Exception as e:  # noqa: BLE001
            print(f"aba percepcao não gravada: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
