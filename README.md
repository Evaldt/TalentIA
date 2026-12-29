# Raio-X 360

Projeto do Hackathon Appmax (TalentAI). A ferramenta recebe a URL de uma loja brasileira e devolve o raio-x do lead:

1. **Limpa a URL** e marca o que é inválido, duplicado ou rede social.
2. **Coleta o site e fontes públicas**: páginas, sitemap, plataforma, CNPJ (BrasilAPI), idade do domínio (RDAP), Wayback Machine, Reclame Aqui, lista do Procon-SP e ranking Tranco.
3. **Extrai sinais com o Claude**, sempre com um trecho literal da página e a URL de onde ele saiu.
4. **Dá notas de 0 a 5 em 11 critérios (C1 a C11)** usando regras em Python. Também calcula scores, nível de risco, pontos de atenção e os produtos Appmax com fit.
5. **Aloca o lead em um squad de CS**: Digital, Enterprise, Growth ou Long tail. A alocação vem com a justificativa e o grau de confiança.

O resultado é gravado na planilha `planilhas/Lead.xlsx`. Se a planilha não estiver disponível, vai para `saida/raiox.csv`.

## Princípios

- **Sem dado, a nota fica vazia, nunca 0.** Uma nota vazia nunca conta como âncora na alocação.
- **O Claude não dá nota.** Ele só extrai sinais com evidência. Uma trava confere cada trecho contra o texto coletado e descarta o que não aparece na página.
- **Toda nota e todo alerta citam a fonte.**
- **Nenhuma URL derruba o lote.** Qualquer erro vira texto em `status_motivo`.
- **Nenhuma chave fica no código.** Tudo vem do `.env`.

## Critérios

| Critério | O que mede |
|---|---|
| C1 Catálogo | Tamanho do catálogo (URLs de produto no sitemap ou total escrito no site) |
| C2 Ticket | Ticket mediano dos preços do site |
| C3 Audiência | Alcance: posição no Tranco e seguidores nas redes |
| C4 Integrações | Canais de venda além do site (app, marketplaces, lojas físicas, B2B, WhatsApp) |
| C5 Maturidade | Idade do domínio, do site e da empresa |
| C6 Plataforma | Plataforma de e-commerce identificada |
| C7 Expansão | Lançamentos, novas lojas, vagas, novos mercados |
| C8 Digital/recorrência | Produto digital, assinatura ou recorrência |
| C9 Complexidade | Complexidade do catálogo e da operação (variações e complicadores) |
| C10 Reputação | Reclame Aqui, Consumidor.gov.br e lista do Procon-SP |
| C11 Percepção | Avaliações de clientes (com 20 avaliações ou mais) |

Cada squad usa os mesmos critérios com pesos diferentes (aba `criterios_pesos`). Os cortes e as réguas ficam em [raiox/regras_config.py](raiox/regras_config.py).

## Requisitos

- Python 3.11 ou mais novo
- Chave da API da Anthropic (opcional). Sem ela, a extração com o Claude não roda e a percepção usa só estrelas e palavras-chave.

## Instalação e uso

### Interface web (o jeito mais simples)

```bash
./interface.sh
```

Na primeira vez o script cria o `.venv`, instala as dependências e cria o `.env` a partir do `.env.example`. Depois ele sobe a interface em http://127.0.0.1:8360 e abre o navegador. Para usar outra porta: `./interface.sh --porta 9000`.

### Instalação manual

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -r requirements-opcional.txt   # opcional: Playwright para sites que bloqueiam (403/429)
playwright install chromium                # só se instalou o opcional
cp .env.example .env                       # e preencha ANTHROPIC_API_KEY
```

### Linha de comando

```bash
python -m raiox "https://loja.com.br"   # um lead: cartão no terminal e uma linha na aba lead
python -m raiox --lote                  # aba urls inteira, em paralelo
python -m raiox --recalcular            # reaplica as regras a partir do cache, sem rede e sem Claude
python -m raiox --lote --sem-planilha   # grava só saida/raiox.csv
python -m raiox --csv dados/urls.csv    # lê as URLs de um CSV (id,url_bruta)
python -m raiox --forcar ...            # ignora o cache da coleta e da extração
```

Cada etapa também roda sozinha:

```bash
python -m raiox.normalizar --csv dados/urls.csv     # só a limpeza das URLs
python -m raiox.coleta kabum.com.br                 # só a coleta
python -m raiox.extrator                            # extração nas 3 lojas de exemplo
python -m raiox.percepcao creamy.com.br sallve.com.br   # retrato de percepção
```

## Configuração (`.env`)

| Variável | Para quê |
|---|---|
| `ANTHROPIC_API_KEY` | Liga a extração e a classificação de textos com o Claude |
| `CLAUDE_MODEL` | Modelo usado (padrão `claude-sonnet-5-5`) |
| `RAIOX_PLANILHA` | Caminho de outra planilha (padrão `planilhas/Lead.xlsx`) |

Arquivos opcionais em `dados/`:

- `tranco.csv`: ranking Tranco top 1M (`rank,dominio`), usado no C3.
- `procon.csv`: domínios da lista "Evite esses sites" do Procon-SP, um por linha, usado no C10 e no risco.

## Planilha

`planilhas/Lead.xlsx` é a fonte da verdade. As abas são `urls`, `lead`, `criterios_pesos`, `squads`, `regras_appmax`, `fit_portfolio`, `percepcao` e `limites`.

- O código só escreve nas 38 colunas da zona do código. Ele nunca toca nas colunas de revisão manual nem nas fórmulas.
- As colunas são localizadas pelo nome do cabeçalho e as linhas pelo `id`.
- O openpyxl não calcula fórmulas. Por isso `squad_final`, `risco_final`, `score_fila` e `fila` só ganham valor depois que você abre e salva o arquivo no Excel ou no LibreOffice.
- No Windows, a gravação falha se o arquivo estiver aberto no Excel. Nesse caso o resultado vai para o CSV.

## Estrutura

```
raiox/
  normalizar.py     limpeza das URLs (sem rede)
  coleta.py         coleta do site, com cache em cache.csv
  fontes.py         BrasilAPI, RDAP, Wayback, Tranco, Procon, Reclame Aqui
  extrator.py       extração com o Claude e a trava contra invenção
  prompts.py        prompts da extração
  percepcao.py      nota C11 e retrato de percepção dos clientes
  regras.py         notas, scores, risco, pontos de atenção, fit e alocação
  regras_config.py  réguas, cortes e pesos
  pipeline.py       junta as etapas, um lead ou em lote
  planilha.py       leitura e gravação do Lead.xlsx
  modelos.py        contrato de dados (Pydantic)
  config.py         configuração e valores padrão
  web/              interface web (servidor só com a biblioteca padrão)
tests/              testes com pytest e fixtures de 3 lojas
tasks/tasks.json    divisão das tarefas do hackathon (T0 a T6)
```

## Testes

```bash
pytest
```

São 173 testes. Eles usam as fixtures em `tests/fixtures/` (3 lojas de exemplo) e simulam as chamadas de rede e do Claude.
