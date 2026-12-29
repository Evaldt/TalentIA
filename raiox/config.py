"""Configuração do Raio-X 360.

Chaves e IDs vêm do .env (nunca do código). Pesos, fatores de risco e
categorias vêm da planilha em tempo de execução; os valores daqui são a cópia
de segurança, usada quando a aba não pode ser lida.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

# --- .env --------------------------------------------------------------------
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL") or "claude-sonnet-5-5"
GOOGLE_APPLICATION_CREDENTIALS = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "")
SHEET_ID = os.getenv("SHEET_ID") or "1LJeqJ9QennaufM9rTRW072ox1tQhHb8aipcvu4U_OZU"

# --- Abas da planilha ---------------------------------------------------------
ABAS = {"urls": "urls", "lead": "lead", "criterios_pesos": "criterios_pesos",
        "squads": "squads", "regras_appmax": "regras_appmax",
        "fit_portfolio": "fit_portfolio", "percepcao": "percepcao", "limites": "limites"}

# --- Contrato de colunas da aba lead (zona do código, 38 colunas) ------------
ZONA_CODIGO = [
    "id", "url_bruta", "url_limpa", "dominio", "tipo_url", "status", "status_motivo",
    "duplicado_de", "segmento", "fisico_ou_digital", "plataforma", "cnpj",
    "C1 Catálogo", "C2 Ticket", "C3 Audiência", "C4 Integrações", "C5 Maturidade",
    "C6 Plataforma", "C7 Expansão", "C8 Digital/recorrência", "C9 Complexidade",
    "C10 Reputação", "C11 Percepção", "cobertura", "nivel_risco_auto", "alertas_risco",
    "score_potencial", "score_enterprise", "score_growth", "score_digital",
    "squads_elegiveis", "squad_sugerido", "squad_secundario", "confianca_roteamento",
    "justificativa_squad", "evidencias", "pontos_atencao", "produtos_fit",
]

STATUS_NA_FILA = {"OK", "OK_PARCIAL", "REDE_SOCIAL"}

# --- Coleta -------------------------------------------------------------------
TIMEOUT_HTTP = 10
TIMEOUT_URL = 25
# Limite próprio da extração com o Claude (de 3 a 8 s medidos), somado ao da coleta:
# um site lento não tira a extração do lead.
TIMEOUT_EXTRACAO = 40
CONCORRENCIA = 10
MAX_CHARS_TEXTO = 25000
MAX_URLS_SITEMAP = 5000

FATORES_RISCO_PADRAO = {"OK": 1.0, "ATENCAO": 0.8, "ZONA_CINZENTA": 0.6,
                        "RESTRITO": 0.5, "PROIBIDO": 0.0}

# --- Arquivos locais ----------------------------------------------------------
# Planilha "Lead" lida e gravada localmente (fonte da verdade).
_planilha = Path(os.getenv("RAIOX_PLANILHA") or "planilhas/Lead.xlsx")
PLANILHA = _planilha if _planilha.is_absolute() else RAIZ / _planilha
DIR_DADOS = RAIZ / "dados"
DIR_SAIDA = RAIZ / "saida"
URLS_CSV = DIR_DADOS / "urls.csv"
TRANCO_CSV = DIR_DADOS / "tranco.csv"     # opcional: "rank,dominio" (top 1M)
PROCON_CSV = DIR_DADOS / "procon.csv"     # opcional: um domínio por linha

# =============================================================================
# Extras herdados do protótipo local (cópia de segurança para T2/T3/T4).
# =============================================================================
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

# --- Cópia de segurança dos valores da planilha -----------------------------
PESOS_PADRAO = {  # critério -> (potencial, enterprise, growth, digital)
    "C1": (3, 4, 2, 0), "C2": (4, 2, 2, 1), "C3": (3, 3, 4, 3),
    "C4": (2, 5, 2, 1), "C5": (2, 4, 1, 1), "C6": (2, 4, 3, 1),
    "C7": (3, 1, 5, 2), "C8": (1, 0, 0, 5), "C9": (1, 5, 2, 1),
    "C10": (3, 1, 1, 1), "C11": (2, 1, 3, 3),
}
PERFIS = ("potencial", "enterprise", "growth", "digital")
ORDEM_RISCO = ["OK", "ATENCAO", "ZONA_CINZENTA", "RESTRITO", "PROIBIDO"]

# --- Cortes de roteamento (aba squads) --------------------------------------
CORTE_DIGITAL_C8 = 4
CORTE_ENTERPRISE = 3.5
CORTE_ENTERPRISE_FRONTEIRA = 3.8
CORTE_GROWTH = 2.5
CORTE_GROWTH_FRONTEIRA = 2.8
COBERTURA_MINIMA = 0.6

# --- Plataformas: assinaturas no HTML/cabeçalhos ----------------------------
PLATAFORMAS = {
    "VTEX": ["vtex.com", "vteximg", "vtexassets", "vtex-io", "x-vtex"],
    "Shopify": ["cdn.shopify.com", "shopify.theme", "myshopify.com", "x-shopify"],
    "Nuvemshop": ["nuvemshop", "tiendanube", "d26lpennugtm8s.cloudfront.net"],
    "Tray": ["tray.com.br", "traycorp", "tcdn.com.br"],
    "Loja Integrada": ["lojaintegrada", "awsli.com.br"],
    "WooCommerce": ["woocommerce", "wp-content/plugins/woocommerce"],
    "Magento": ["mage/cookies", "magento", "static/version", "mage-cache"],
    "Wix": ["wixstatic.com", "x-wix", "wix.com"],
    "Salesforce Commerce": ["demandware", "dwanonymous", "salesforce commerce"],
    "Hotmart": ["hotmart"],
}
NOTA_PLATAFORMA = {  # C6 (a própria com C1 >= 4 vira 5 na regra)
    "Wix": 2, "Nuvemshop": 3, "Tray": 3, "Loja Integrada": 3, "WooCommerce": 3,
    "Hotmart": 3, "Shopify": 4, "VTEX": 5, "Magento": 5, "Salesforce Commerce": 5,
}
PLATAFORMA_DESCONHECIDA = "própria ou não identificada"

# --- Termos usados pelo extrator offline ------------------------------------
TERMOS_SEGMENTO = {
    "informatica_games": ["placa de vídeo", "gamer", "notebook", "processador", "hardware", "jogos", "games", "console"],
    "eletro_eletronicos": ["eletrodomésticos", "eletroportáteis", "geladeira", "smartphone", "smart tv", "eletrônicos", "celulares"],
    "moda": ["moda", "vestidos", "roupas", "blusas", "calças", "jeans", "camisetas", "lingerie", "moda feminina"],
    "calcados": ["calçados", "tênis", "sandálias", "sapatos", "botas"],
    "beleza": ["maquiagem", "perfumaria", "perfume", "skincare", "cabelos", "beleza", "cosméticos"],
    "suplementos": ["suplementos", "whey", "creatina", "proteína", "vitaminas"],
    "pet": ["pet", "cachorro", "gato", "ração", "petshop"],
    "moveis_casa": ["móveis", "decoração", "sofá", "colchão", "cama, mesa e banho", "iluminação", "lustres"],
    "alimentos_bebidas": ["vinhos", "chocolate", "café", "alimentos", "bebidas", "gourmet", "pipoca"],
    "joias_acessorios": ["joias", "anéis", "brincos", "colares", "pulseiras", "relógios", "óculos", "ouro 18k", "prata 925"],
    "brinquedos": ["brinquedos", "bonecas", "lego", "infantil"],
    "livros_educacao": ["cursos", "livros", "formação", "aulas", "alunos"],
    "viagem_servicos": ["passagens", "hotéis", "pacotes de viagem", "voos", "hospedagem"],
    "saude_farmacia": ["medicamentos", "farmácia", "drogaria", "genéricos", "dermocosméticos"],
    "esporte": ["esporte", "futebol", "corrida", "academia", "skate", "fitness"],
    "papelaria_escritorio": ["papelaria", "escritório", "material escolar", "cadernos"],
}
TERMOS_DIGITAL = ["curso online", "cursos online", "e-book", "ebook", "área de membros",
                  "acesso imediato", "certificado de conclusão", "chave de ativação",
                  "download digital", "jogos digitais", "plano anual", "assine já"]
TERMOS_ASSINATURA = ["assinatura", "assine", "clube", "plano mensal", "planos", "recorrência", "box mensal"]
TERMOS_SERVICO = ["passagens aéreas", "pacotes de viagem", "hospedagem", "ingressos"]
TERMOS_CANAIS = {
    "lojas_fisicas": ["nossas lojas", "encontre uma loja", "lojas físicas", "retire na loja", "retire em loja", "lojas próprias"],
    "app": ["baixe o app", "baixe nosso app", "app store", "google play", "aplicativo"],
    "marketplace_proprio": ["venda no", "seja um seller", "seja um parceiro", "vendido e entregue por", "marketplace"],
    "marketplaces_externos": ["mercado livre", "amazon", "shopee"],
    "b2b_atacado": ["atacado", "revenda", "seja um revendedor", "venda corporativa", "b2b", "para empresas"],
    "whatsapp_social": ["whatsapp", "compre pelo instagram"],
}
TERMOS_EXPANSAO = {
    "lancamento": ["lançamento", "lançamentos", "nova coleção", "acabou de chegar", "novidades"],
    "nova_categoria": ["nova categoria", "agora também"],
    "nova_loja": ["nova loja", "inauguração", "inauguramos"],
    "vagas": ["trabalhe conosco", "vagas abertas", "carreiras"],
    "novo_mercado": ["agora entregamos", "internacional"],
    "franquia_afiliados": ["seja um franqueado", "franquia", "programa de afiliados", "afiliados"],
}
TERMOS_ENCOLHIMENTO = {"liquidacao_encerramento": ["liquidação total", "encerramento das atividades", "queima total"]}
TERMOS_COMPLICADORES = {
    "personalizacao": ["personalizado", "personalize", "sob medida", "gravação"],
    "frete_especial": ["entrega agendada", "frete especial", "perecível", "produto refrigerado", "montagem"],
    "b2b": ["venda corporativa", "cnpj para compra", "atacado", "pedido mínimo"],
    "multi_cd_retirada": ["retire na loja", "retire em loja", "centro de distribuição", "clique e retire"],
    "sellers_terceiros": ["vendido e entregue por", "seja um seller", "vendido por"],
    "instalacao": ["instalação", "instalamos"],
}
TERMOS_JOIAS_DOC = ["certificado de garantia", "certificado de autenticidade", "nota fiscal", "garantia"]
TERMOS_GOLPE = {
    "so_pix": ["somente pix", "apenas pix", "pagamento exclusivo via pix"],
    "urgencia_falsa": ["últimas unidades", "oferta termina em", "só hoje"],
    "promessa_impossivel": ["resultado garantido", "cura definitiva", "emagreça"],
}
# Termos por categoria sensível; "chave" casa com o texto da aba regras_appmax.
TERMOS_SENSIVEIS = {
    "Medicamentos": ["medicamento", "medicamentos", "genéricos", "tarja", "receita médica", "antibiótico"],
    "Anabolizantes e hormônios": ["anabolizante", "testosterona", "hormônio"],
    "Armas e réplicas": ["réplica de arma", "munição", "simulacro", "fogos de artifício"],
    "Réplicas e falsificações": ["réplica", "primeira linha", "inspired"],
    "Joias e metais preciosos": ["ouro 18k", "joias", "pedras preciosas", "diamante"],
    "Veículos automotores": ["carros", "motos", "veículos seminovos"],
    "Apostas e sorteios": ["rifa", "bet", "sorteio", "apostas"],
    "Serviços financeiros": ["empréstimo", "limpa nome", "quitação de dívidas"],
    "Ingressos": ["ingressos", "ingresso"],
    "Veículos leves": ["patinete elétrico", "moto elétrica", "bicicleta elétrica"],
}
NIVEL_SENSIVEL = {
    "Medicamentos": "PROIBIDO", "Anabolizantes e hormônios": "PROIBIDO",
    "Armas e réplicas": "PROIBIDO", "Réplicas e falsificações": "PROIBIDO",
    "Joias e metais preciosos": "JOIAS", "Veículos automotores": "ZONA_CINZENTA",
    "Apostas e sorteios": "PROIBIDO", "Serviços financeiros": "PROIBIDO",
    "Ingressos": "RESTRITO", "Veículos leves": "RESTRITO",
}

# --- Desafio 01: produtos Appmax --------------------------------------------
PRODUTOS = [
    "Recuperação de carrinho", "Recuperação de negados no cartão", "Recuperação de Pix",
    "Store Credits", "Assinaturas", "Recuperação de chargeback", "Checkout e link de pagamento",
    "Antecipação, split e Compra Protegida", "Pagamentos", "Antifraude com IA",
]
