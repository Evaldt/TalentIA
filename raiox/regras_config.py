"""Réguas, cortes, pesos e pontos usados por raiox/regras.py.

Ajuste aqui para mudar o comportamento sem mexer na lógica. Valores da
planilha (abas criterios_pesos, squads, regras_appmax) têm prioridade em tempo
de execução; estes são o padrão quando a aba não pode ser lida.
"""
from __future__ import annotations

# ---------------------------------------------------------------------------
# Pesos padrão por critério (aba criterios_pesos)
# ---------------------------------------------------------------------------
PERFIS = ("potencial", "enterprise", "growth", "digital")

PESOS_PADRAO: dict[str, dict[str, float]] = {
    #         potencial, enterprise, growth, digital
    "C1": dict(zip(PERFIS, (3, 4, 2, 0))),
    "C2": dict(zip(PERFIS, (4, 2, 2, 1))),
    "C3": dict(zip(PERFIS, (3, 3, 4, 3))),
    "C4": dict(zip(PERFIS, (2, 5, 2, 1))),
    "C5": dict(zip(PERFIS, (2, 4, 1, 1))),
    "C6": dict(zip(PERFIS, (2, 4, 3, 1))),
    "C7": dict(zip(PERFIS, (3, 1, 5, 2))),
    "C8": dict(zip(PERFIS, (1, 0, 0, 5))),
    "C9": dict(zip(PERFIS, (1, 5, 2, 1))),
    "C10": dict(zip(PERFIS, (3, 1, 1, 1))),
    "C11": dict(zip(PERFIS, (2, 1, 3, 3))),
}

# ---------------------------------------------------------------------------
# Réguas das notas. Lista de (operador, limite, nota), testada em ordem: a
# primeira condição "x <op> limite" verdadeira dá a nota; nenhuma -> ACIMA.
# ---------------------------------------------------------------------------
REGUA_C1 = [("<", 10, 0), ("<", 30, 1), ("<", 50, 2), ("<=", 300, 3), ("<=", 1000, 4)]
REGUA_C1_ACIMA = 5

REGUA_C2 = [("<", 50, 0), ("<", 100, 1), ("<", 150, 2), ("<=", 400, 3), ("<=", 1000, 4)]
REGUA_C2_ACIMA = 5

# C3: posição no Tranco (menor é melhor) e seguidores (maior é melhor)
REGUA_C3_TRANCO = [("<=", 10_000, 5), ("<=", 100_000, 4), ("<=", 500_000, 3), ("<=", 1_000_000, 2)]
REGUA_C3_SEGUIDORES = [(">", 500_000, 5), (">=", 100_000, 4), (">=", 10_000, 3), (">=", 1_000, 2)]
NOTA_C3_FORA_COM_REDES = 1
NOTA_C3_FORA_SEM_REDES = 0

# C4
C4_OMNICANAL = {"marketplace_proprio", "app", "lojas_fisicas"}

# C5: idade em anos
REGUA_C5 = [("<", 0.5, 0), ("<", 1, 1), ("<", 2, 2), ("<", 5, 3), ("<=", 10, 4)]
C5_ACIMA_DEMAIS = 5
C5_ACIMA_PEQUENA = 4

# C6: nota por plataforma (comparação sem caixa e sem acento)
NOTA_PLATAFORMA = {
    "wix": 2,
    "nuvemshop": 3, "tray": 3, "loja integrada": 3, "woocommerce": 3,
    "hotmart": 3, "kiwify": 3, "eduzz": 3,
    "shopify": 4,
    "vtex": 5, "magento": 5, "salesforce commerce": 5,
}
PLATAFORMA_DESCONHECIDA = "própria ou não identificada"
NOTA_C6_PROPRIA_GRANDE = 5          # própria/não identificada com carrinho e C1 >= 4
C6_C1_MINIMO_PROPRIA = 4

# C10
NOTA_SELO_RA = {
    "ra1000": 5, "otimo": 5, "bom": 4, "regular": 3, "ruim": 1, "nao recomendada": 0,
}
REGUA_CGOV = [(">=", 85, 4), (">=", 70, 3), (">=", 50, 2)]
NOTA_CGOV_BAIXO = 1
NOTA_C10_SEM_RECLAMACOES = 3
C10_DIVERGENCIA = 2

# ---------------------------------------------------------------------------
# Roteamento (aba squads)
# ---------------------------------------------------------------------------
CORTE_DIGITAL_C8 = 4
ANCORA_ENTERPRISE_CRITERIOS = ("C4", "C9", "C1")
ANCORA_ENTERPRISE_NOTA = 4
ANCORA_ENTERPRISE_MINIMO = 2
CORTE_ENTERPRISE = 3.5
CORTE_ENTERPRISE_FRONTEIRA = 3.8
CORTE_GROWTH = 2.5
CORTE_GROWTH_FRONTEIRA = 2.8
ANCORA_GROWTH_C7 = 3
ANCORA_GROWTH_C3_C6 = 3
COBERTURA_MINIMA = 0.6

SQUAD_PROIBIDO = "Sem squad (proibido)"
SQUAD_LONG_TAIL = "Long tail"
PRIORIDADE_SQUADS = ("Digital", "Enterprise", "Growth")
STATUS_ROTEAVEIS = {"OK", "OK_PARCIAL", "REDE_SOCIAL"}

# ---------------------------------------------------------------------------
# Risco (aba regras_appmax)
# ---------------------------------------------------------------------------
ORDEM_RISCO = ["OK", "ATENCAO", "ZONA_CINZENTA", "RESTRITO", "PROIBIDO"]
TICKET_RESTRITO = 10_000
DOMINIO_RECENTE_ANOS = 1

CATEGORIAS_PADRAO: list[dict] = [
    {"categoria": c, "nivel": "PROIBIDO"} for c in (
        "Drogas, anabolizantes, hormônios, medicamentos, substâncias controladas, venenos e agrotóxicos",
        "Armas, munições, explosivos, fogos de artifício e réplicas de armas",
        "Réplicas e falsificações, violação de marca, patente ou direito autoral, software pirata",
        "Conteúdo sexual explícito, serviços sexuais e acompanhantes",
        "Promoção de ódio, violência, discriminação ou terrorismo",
        "Joias, metais e pedras preciosas, antiguidades e arte sem documentação de origem e fiscal",
        "Órgãos, tecidos e partes do corpo humano ou de animais; transgênicos",
        "Venda de dados pessoais e operações para fraudar direitos de terceiros",
        "Veículos automotores",
        "Marketing multinível, pirâmides, apostas, loterias e sorteios não regulamentados",
        "Cyberlockers, serviços financeiros, quitação de dívidas e empréstimos",
        "Produtos com promessas impossíveis",
        "Uso indevido do nome da Appmax ou de parceria inexistente",
    )
] + [
    {"categoria": c, "nivel": "RESTRITO"} for c in (
        "Produtos de ticket médio elevado (ex.: máquinas de grande porte)",
        "Ingressos para shows, teatro, festivais e eventos",
        "Veículos como motos, carros e patinetes",
    )
]
PREFIXO_JOIAS = "joias"
CATEGORIA_VEICULOS_AUTOMOTORES = "veiculos automotores"

# ---------------------------------------------------------------------------
# Pontos de atenção
# ---------------------------------------------------------------------------
MAX_PONTOS_ATENCAO = 3
TICKET_PARCELAS_LONGAS = 300
PARCELAS_LONGAS = 10

# ---------------------------------------------------------------------------
# Fit de produtos Appmax (desafio 01)
# ---------------------------------------------------------------------------
FIT_MAXIMO = 100
FISICO = {"fisico", "misto", "assinatura"}

# nome do produto (igual a config.PRODUTOS, na ordem de desempate) -> nome curto
PRODUTOS_FIT = {
    "Recuperação de carrinho": "Carrinho",
    "Recuperação de negados no cartão": "Negados no cartão",
    "Recuperação de Pix": "Pix",
    "Store Credits": "Store Credits",
    "Assinaturas": "Assinaturas",
    "Recuperação de chargeback": "Chargeback",
    "Checkout e link de pagamento": "Checkout e link",
    "Antecipação, split e Compra Protegida": "Antecipação e split",
    "Pagamentos": "Pagamentos",
    "Antifraude com IA": "Antifraude",
}
TOP_PRODUTOS_FIT = 3

SEG_ELETRO = "eletro_eletronicos"
SEG_GAMES = "informatica_games"
SEG_MOVEIS = "moveis_casa"
SEG_JOIAS = "joias_acessorios"
SEG_ALIMENTOS = "alimentos_bebidas"
SEG_LIVROS = "livros_educacao"

PONTOS_FIT = {
    "carrinho_fisico": 30, "carrinho_ticket": 25, "carrinho_catalogo": 20, "carrinho_whatsapp": 15,
    "carrinho_ticket_min": 150, "carrinho_catalogo_min": 300,
    "negados_parcelas": 35, "negados_ticket": 35, "negados_segmento": 20,
    "negados_parcelas_min": 6, "negados_ticket_min": 300,
    "pix_desconto": 50, "pix_segmento": 20, "pix_ticket": 20, "pix_ticket_max": 200,
    "credits_segmento": 40, "credits_sem_cashback": 30, "credits_ticket": 20, "credits_ticket_max": 250,
    "assin_recorrencia": 60, "assin_digital": 25, "assin_segmento": 15,
    "cb_fisico": 20, "cb_ticket": 40, "cb_segmento": 30, "cb_ticket_min": 500,
    "checkout_whatsapp": 50, "checkout_c1": 25, "checkout_c6": 25,
    "checkout_c1_max": 2, "checkout_c6_max": 3,
    "split_sellers": 45, "split_parcelas": 30, "split_c1": 15,
    "split_parcelas_min": 10, "split_c1_min": 2, "split_c1_max": 4,
    "pag_piso": 50, "pag_plataforma": 20,
    "af_piso": 50, "af_segmento": 30, "af_dominio": 20, "af_dominio_max_anos": 2,
}
SEGMENTOS_NEGADOS = {SEG_ELETRO, SEG_MOVEIS, SEG_JOIAS}
SEGMENTOS_PIX = {"moda", "beleza", SEG_ALIMENTOS, SEG_GAMES}
SEGMENTOS_CREDITS = {"beleza", "suplementos", "pet", SEG_ALIMENTOS, "moda"}
SEGMENTOS_ASSINATURA = {"suplementos", "pet", SEG_ALIMENTOS, SEG_LIVROS}
SEGMENTOS_CHARGEBACK = {SEG_ELETRO, SEG_JOIAS, SEG_GAMES}
SEGMENTOS_ANTIFRAUDE = {SEG_ELETRO, SEG_GAMES, SEG_JOIAS}
