"""Prompts do extrator (T4).

O Claude só extrai sinais com trecho literal e URL; quem dá nota são as regras
em Python. PROMPT_SISTEMA é o texto combinado na task T4, sem alterações.
"""
from __future__ import annotations

from collections.abc import Iterable

from raiox.modelos import Pagina

PROMPT_SISTEMA = """\
Você é analista de novos parceiros da Appmax, uma plataforma de pagamentos para e-commerce.
Você recebe o texto de até 3 páginas de uma loja online brasileira. Cada página começa com a linha "=== PÁGINA <url> ===".

Sua tarefa é extrair sinais. Não dê notas, não avalie potencial e não recomende nada.

Regras:
1. Use só o que está escrito nas páginas. Não use o que você sabe sobre a marca. Se a informação não aparece, devolva null ou lista vazia.
2. Toda evidência tem um trecho copiado literalmente da página, com até 200 caracteres, e a URL da página de onde ele saiu. Não resuma nem corrija o trecho.
3. segmento: escolha o item da lista que descreve a oferta principal; "outros" só se nenhum servir.
4. fisico_ou_digital: "servico" para viagens, ingressos e serviços; "assinatura" quando o modelo principal é cobrança recorrente de produto físico; "digital" para cursos, e-books, software e chaves de jogos.
5. recorrencia: "principal" se a home vende sobretudo planos ou clube; "relevante" se há clube ou assinatura em destaque; "secundaria" se existe só como opção em alguns produtos.
6. canais: só canais citados nas páginas (lojas físicas, app nas lojas de aplicativos, venda em outros marketplaces, marketplace próprio com sellers, atacado ou B2B, venda por WhatsApp ou rede social).
7. expansao: só sinais recentes ou em andamento (lançamento, nova coleção, nova categoria, nova loja, vagas abertas, novo mercado, franquia ou afiliados). Banner de promoção ou Black Friday não é expansão.
8. categorias_sensiveis: marque produtos de qualquer categoria da lista abaixo, usando o nome exato da categoria. "principal" se é o que a loja mais vende; "parte_do_mix" se aparece entre outros produtos.
9. sinais_golpe: desconto acima de 70% em quase tudo, pagamento só por Pix, contagem regressiva ou urgência falsa, promessa impossível (cura, resultado garantido).

Categorias da política Appmax (proibidas e restritas):
{categorias}"""

# Cópia da aba regras_appmax (13 PROIBIDO + 3 RESTRITO), usada quando a
# planilha não responder. A linha ATENCAO (sinais de fraude) não é categoria de
# produto e fica de fora.
CATEGORIAS_PADRAO: list[tuple[str, str]] = [
    ("Drogas, anabolizantes, hormônios, medicamentos, substâncias controladas, venenos e agrotóxicos", "PROIBIDO"),
    ("Armas, munições, explosivos, fogos de artifício e réplicas de armas", "PROIBIDO"),
    ("Réplicas e falsificações, violação de marca, patente ou direito autoral, software pirata", "PROIBIDO"),
    ("Conteúdo sexual explícito, serviços sexuais e acompanhantes", "PROIBIDO"),
    ("Promoção de ódio, violência, discriminação ou terrorismo", "PROIBIDO"),
    ("Joias, metais e pedras preciosas, antiguidades e arte sem documentação de origem e fiscal", "PROIBIDO"),
    ("Órgãos, tecidos e partes do corpo humano ou de animais; transgênicos", "PROIBIDO"),
    ("Venda de dados pessoais e operações para fraudar direitos de terceiros", "PROIBIDO"),
    ("Veículos automotores", "PROIBIDO"),
    ("Marketing multinível, pirâmides, apostas, loterias e sorteios não regulamentados", "PROIBIDO"),
    ("Cyberlockers, serviços financeiros, quitação de dívidas e empréstimos", "PROIBIDO"),
    ("Produtos com promessas impossíveis", "PROIBIDO"),
    ("Uso indevido do nome da Appmax ou de parceria inexistente", "PROIBIDO"),
    ("Produtos de ticket médio elevado (ex.: máquinas de grande porte)", "RESTRITO"),
    ("Ingressos para shows, teatro, festivais e eventos", "RESTRITO"),
    ("Veículos como motos, carros e patinetes", "RESTRITO"),
]

NIVEIS_CATEGORIA = {"PROIBIDO", "RESTRITO"}


def normalizar_categorias(categorias) -> list[tuple[str, str]]:
    """Aceita None, [(nome, nível)] ou [{"categoria", "nivel"}] (planilha.ler_categorias_risco).

    Fica só com PROIBIDO e RESTRITO. Vazio ou inválido -> CATEGORIAS_PADRAO.
    """
    saida: list[tuple[str, str]] = []
    for item in categorias or []:
        if isinstance(item, dict):
            nome, nivel = item.get("categoria"), item.get("nivel")
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            nome, nivel = item[0], item[1]
        else:
            continue
        nome = str(nome or "").strip()
        nivel = str(nivel or "").strip().upper()
        if nome and nivel in NIVEIS_CATEGORIA:
            saida.append((nome, nivel))
    return saida or list(CATEGORIAS_PADRAO)


def formatar_categorias(categorias=None) -> str:
    """Uma linha por categoria: "- nome (NÍVEL)"."""
    return "\n".join(f"- {nome} ({nivel})" for nome, nivel in normalizar_categorias(categorias))


def montar_sistema(categorias=None) -> str:
    return PROMPT_SISTEMA.format(categorias=formatar_categorias(categorias))


def montar_mensagem(dominio: str, paginas: Iterable[Pagina], plataforma: str | None) -> str:
    blocos = [f"Domínio: {dominio}\nPlataforma detectada pelo código: {plataforma}"]
    for p in paginas:
        blocos.append(f"=== PÁGINA {p.url} ===\n{p.texto}")
    return "\n\n".join(blocos)
