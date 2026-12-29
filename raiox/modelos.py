"""Contrato de dados do Raio-X 360. Todas as tasks usam estes modelos."""
from typing import Literal

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Saída do Claude (extração). Só modelos aninhados, sem dict livre, sem oneOf.
# ---------------------------------------------------------------------------

Segmento = Literal[
    "moda", "calcados", "beleza", "suplementos", "pet", "eletro_eletronicos",
    "informatica_games", "moveis_casa", "alimentos_bebidas", "joias_acessorios",
    "brinquedos", "livros_educacao", "viagem_servicos", "saude_farmacia",
    "esporte", "papelaria_escritorio", "outros"]


class Evidencia(BaseModel):
    trecho: str = Field(description="Trecho literal copiado da página, até 200 caracteres")
    url: str = Field(description="URL da página de onde saiu o trecho")


class Canal(BaseModel):
    tipo: Literal["marketplace_proprio", "marketplaces_externos", "app",
                  "lojas_fisicas", "b2b_atacado", "whatsapp_social"]
    prova: Evidencia


class Expansao(BaseModel):
    tipo: Literal["lancamento", "nova_categoria", "nova_loja", "vagas",
                  "novo_mercado", "franquia_afiliados"]
    prova: Evidencia


class Encolhimento(BaseModel):
    tipo: Literal["liquidacao_encerramento", "site_parado"]
    prova: Evidencia


class Complicador(BaseModel):
    tipo: Literal["personalizacao", "frete_especial", "b2b", "multi_cd_retirada",
                  "sellers_terceiros", "instalacao"]
    prova: Evidencia


class CategoriaSensivel(BaseModel):
    categoria: str = Field(description="Nome exato de uma categoria da lista da política")
    papel: Literal["principal", "parte_do_mix"]
    prova: Evidencia


class Golpe(BaseModel):
    tipo: Literal["desconto_irreal", "so_pix", "urgencia_falsa", "promessa_impossivel"]
    prova: Evidencia


class SinaisLLM(BaseModel):
    segmento: Segmento
    segmento_prova: Evidencia
    oferta_principal: str = Field(description="O que a loja mais vende, em até 10 palavras")
    fisico_ou_digital: Literal["fisico", "digital", "misto", "assinatura", "servico"]
    recorrencia: Literal["nenhuma", "secundaria", "relevante", "principal"]
    recorrencia_prova: Evidencia | None
    n_produtos_escrito: int | None = Field(description="Só se a página escrever o total")
    canais: list[Canal]
    meios_pagamento: list[str]
    parcelamento_max: int | None
    pix_desconto_pct: float | None
    cashback_fidelidade: Evidencia | None
    sellers_terceiros: Evidencia | None
    expansao: list[Expansao]
    encolhimento: list[Encolhimento]
    tem_variacoes: bool
    complicadores: list[Complicador]
    categorias_sensiveis: list[CategoriaSensivel]
    documentacao_joias: Evidencia | None
    mostra_cnpj: bool
    mostra_endereco: bool
    mostra_politica_troca: bool
    mostra_contato: bool
    sinais_golpe: list[Golpe]
    seguidores_escritos: int | None


# ---------------------------------------------------------------------------
# O que o código coleta (sem LLM)
# ---------------------------------------------------------------------------

class Pagina(BaseModel):
    url: str
    texto: str


class Avaliacao(BaseModel):
    """Uma avaliação individual (quando a fonte mostra) ou um agregado (JSON-LD)."""
    fonte: Literal["consumidor_gov", "reclame_aqui", "google", "widget_site", "jsonld"]
    url: str
    nota: float | None = None            # 1 a 5
    texto: str | None = None
    data: str | None = None              # AAAA-MM-DD
    autor: str | None = None
    compra_verificada: bool | None = None
    n_avaliacoes_autor: int | None = None
    agregado: bool = False               # True quando é média de várias (JSON-LD)
    n_agregado: int | None = None        # quantas avaliações o agregado representa


class DadosCNPJ(BaseModel):
    cnpj: str
    situacao: str | None = None          # ex.: ATIVA, BAIXADA, INAPTA
    data_abertura: str | None = None     # AAAA-MM-DD
    porte: str | None = None             # ex.: MICRO EMPRESA, EMPRESA DE PEQUENO PORTE, DEMAIS
    capital_social: float | None = None
    cnae: str | None = None
    cnae_descricao: str | None = None


class Reputacao(BaseModel):
    consultado: bool = False             # True se ao menos uma fonte respondeu
    ra_selo: str | None = None           # RA1000, Ótimo, Bom, Regular, Ruim, Não recomendada, Sem índice
    ra_sem_reclamacoes: bool = False
    ra_url: str | None = None
    cgov_indice_solucao: float | None = None   # 0 a 100
    cgov_url: str | None = None


class SinaisCodigo(BaseModel):
    dominio: str
    dominio_final: str | None = None     # depois de redirect
    site_coletado: bool = False
    paginas_coletadas: list[str] = []
    plataforma: str | None = None        # nome detectado ou "própria ou não identificada"
    tem_carrinho: bool | None = None
    cnpj_encontrado_no_site: bool = False
    cnpj: DadosCNPJ | None = None
    precos: list[float] = []
    ticket_mediano: float | None = None
    n_urls_produto: int | None = None
    redes_sociais: list[str] = []
    apps: list[str] = []
    avaliacoes: list[Avaliacao] = []
    tranco_rank: int | None = None
    idade_dominio_anos: float | None = None
    idade_site_anos: float | None = None
    procon_lista: bool = False
    reputacao: Reputacao = Field(default_factory=Reputacao)
    motivos: list[str] = []              # o que falhou na coleta e por quê


# ---------------------------------------------------------------------------
# Resultado de um lead (uma linha da aba lead)
# ---------------------------------------------------------------------------

CRITERIOS = ["C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C9", "C10", "C11"]

NOMES_COLUNA_CRITERIO = {
    "C1": "C1 Catálogo", "C2": "C2 Ticket", "C3": "C3 Audiência",
    "C4": "C4 Integrações", "C5": "C5 Maturidade", "C6": "C6 Plataforma",
    "C7": "C7 Expansão", "C8": "C8 Digital/recorrência", "C9": "C9 Complexidade",
    "C10": "C10 Reputação", "C11": "C11 Percepção",
}


class Nota(BaseModel):
    valor: int | None = None             # 0 a 5; None = sem dado (nunca vira 0)
    evidencia: str = ""                  # "C1: 1.234 URLs de produto (sitemap.xml)"


class Resultado(BaseModel):
    id: int
    url_bruta: str
    url_limpa: str | None = None
    dominio: str | None = None
    tipo_url: str | None = None
    status: str | None = None
    status_motivo: str = ""
    duplicado_de: int | None = None
    segmento: str | None = None
    fisico_ou_digital: str | None = None
    plataforma: str | None = None
    cnpj: str | None = None
    notas: dict[str, Nota] = {}
    cobertura: float | None = None       # 0 a 1
    nivel_risco_auto: str | None = None
    alertas_risco: list[str] = []
    score_potencial: float | None = None
    score_enterprise: float | None = None
    score_growth: float | None = None
    score_digital: float | None = None
    squads_elegiveis: list[str] = []
    squad_sugerido: str | None = None
    squad_secundario: str | None = None
    confianca_roteamento: str | None = None
    justificativa_squad: str = ""
    evidencias: list[str] = []
    pontos_atencao: list[str] = []
    fit: dict[str, int] = {}             # produto -> score 0 a 100
    fit_motivos: dict[str, str] = {}     # produto -> sinais que pesaram
    produtos_fit: str = ""

    def para_linha(self) -> dict:
        """Converte para {nome da coluna na aba lead: valor}. Vazio = ""."""
        def v(x):
            return "" if x is None else x
        linha = {
            "id": self.id,
            "url_bruta": self.url_bruta,
            "url_limpa": v(self.url_limpa),
            "dominio": v(self.dominio),
            "tipo_url": v(self.tipo_url),
            "status": v(self.status),
            "status_motivo": self.status_motivo,
            "duplicado_de": v(self.duplicado_de),
            "segmento": v(self.segmento),
            "fisico_ou_digital": v(self.fisico_ou_digital),
            "plataforma": v(self.plataforma),
            "cnpj": v(self.cnpj),
        }
        for c in CRITERIOS:
            nota = self.notas.get(c)
            linha[NOMES_COLUNA_CRITERIO[c]] = "" if nota is None or nota.valor is None else nota.valor
        linha.update({
            "cobertura": v(self.cobertura),
            "nivel_risco_auto": v(self.nivel_risco_auto),
            "alertas_risco": " | ".join(self.alertas_risco),
            "score_potencial": v(self.score_potencial),
            "score_enterprise": v(self.score_enterprise),
            "score_growth": v(self.score_growth),
            "score_digital": v(self.score_digital),
            "squads_elegiveis": ", ".join(self.squads_elegiveis),
            "squad_sugerido": v(self.squad_sugerido),
            "squad_secundario": v(self.squad_secundario),
            "confianca_roteamento": v(self.confianca_roteamento),
            "justificativa_squad": self.justificativa_squad,
            "evidencias": " · ".join(self.evidencias),
            "pontos_atencao": " · ".join(self.pontos_atencao),
            "produtos_fit": self.produtos_fit,
        })
        return linha
