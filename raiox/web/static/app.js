"use strict";
/* Raio-X 360 · interface. Todo texto vindo de dados passa por esc(). */

const CRITERIOS = {
  C1: "C1 Catálogo", C2: "C2 Ticket", C3: "C3 Audiência", C4: "C4 Integrações",
  C5: "C5 Maturidade", C6: "C6 Plataforma", C7: "C7 Expansão", C8: "C8 Digital/recorrência",
  C9: "C9 Complexidade", C10: "C10 Reputação", C11: "C11 Percepção",
};
const ORDEM_STATUS = ["OK", "OK_PARCIAL", "REDE_SOCIAL", "BLOQUEADO", "FORA_DO_AR", "DUPLICADO", "INVALIDA", ""];
const ROTULO_STATUS = {
  OK: "OK", OK_PARCIAL: "OK parcial", REDE_SOCIAL: "Rede social", BLOQUEADO: "Bloqueado",
  FORA_DO_AR: "Fora do ar", DUPLICADO: "Duplicado", INVALIDA: "Inválida", "": "Aguardando",
};
const ICONE_STATUS = { OK: "✓", OK_PARCIAL: "!", REDE_SOCIAL: "@", BLOQUEADO: "⨯", FORA_DO_AR: "⨯", DUPLICADO: "=", INVALIDA: "–", "": "…" };
const ICONE_ETAPA = { ok: "✓", aviso: "!", erro: "⨯", rodando: "•", pendente: "–", pulado: "–", aguardando: "" };
const ROT_ETAPA = { aguardando: "na fila", coletando: "coletando", extraindo: "extraindo com o Claude", pontuando: "pontuando", "concluído": "finalizando", pronto: "pronto" };
const ROT_TIPO = { url: "URL nova", urls: "URLs novas", lead: "reprocessar", lote: "lote" };
/* mesma regra do servidor (motor.separar_urls): uma por linha (ou vírgula / ponto e vírgula);
   linha com espaços só é quebrada se todos os pedaços parecerem endereços */
const pareceEndereco = (p) => p.includes(".") || p.includes("/") || p.startsWith("@");
const separarUrls = (texto) => String(texto || "").split(/[\r\n,;]+/).flatMap((linha) => {
  const ps = linha.split(/\s+/).filter(Boolean);
  return ps.length > 1 && ps.every(pareceEndereco) ? ps : ps.length ? [ps.join(" ")] : [];
});

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const vazio = (v) => v === null || v === undefined || v === "";
const num = (v, casas = 2) => (vazio(v) || isNaN(+v) ? "–" : (+v).toLocaleString("pt-BR", { minimumFractionDigits: casas, maximumFractionDigits: casas }));
const pct = (v) => (vazio(v) || isNaN(+v) ? "–" : `${Math.round(+v * 100)}%`);
const urlSegura = (u) => (/^https?:\/\//i.test(String(u || "")) ? String(u) : null);

const estado = { info: null, leads: [], ordem: { col: "id", dir: "asc" }, trabalhoAtual: null, pollTrab: null };

async function api(caminho, opcoes = {}) {
  const r = await fetch(caminho, {
    ...opcoes,
    headers: opcoes.body ? { "Content-Type": "application/json" } : undefined,
  });
  const dados = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(dados.erro || `HTTP ${r.status}`);
  return dados;
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), 3500);
}

function statusPill(s) {
  const k = s || "";
  return `<span class="st st-${esc(k || "vazio")}"><span class="ic" aria-hidden="true">${ICONE_STATUS[k] ?? "?"}</span>${esc(ROTULO_STATUS[k] ?? k)}</span>`;
}

/* ---------- abas ---------- */
function abrirAba(nome) {
  $$("nav [role=tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.aba === nome)));
  $$(".aba").forEach((s) => (s.hidden = s.id !== `aba-${nome}`));
  if (nome === "painel") carregarLeads();
  if (nome === "tasks") carregarEstado();
  if (nome === "trabalhos") carregarTrabalhos();
  history.replaceState(null, "", `#${nome}`);
}
$$("nav [role=tab]").forEach((b) => b.addEventListener("click", () => abrirAba(b.dataset.aba)));

/* ---------- tooltip ---------- */
const tip = $("#tooltip");
document.addEventListener("mousemove", (e) => {
  const alvo = e.target.closest("[data-tip]");
  if (!alvo) { tip.hidden = true; return; }
  tip.innerHTML = alvo.dataset.tip;
  tip.hidden = false;
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = `${Math.min(e.clientX + 14, innerWidth - w - 8)}px`;
  tip.style.top = `${Math.min(e.clientY + 14, innerHeight - h - 8)}px`;
});

/* ---------- gráfico de barras horizontais (uma série) ---------- */
function barras(itens, { max, casas = 0, vazioTxt = "sem dado" } = {}) {
  const m = max ?? Math.max(1, ...itens.map((i) => (vazio(i.val) ? 0 : +i.val)));
  return `<div class="barras" role="table">${itens.map((i) => {
    const semDado = vazio(i.val);
    const largura = semDado ? 0 : Math.max(0, (+i.val / m) * 100);
    const dica = `<b>${esc(i.rot)}</b>${semDado ? esc(vazioTxt) : esc(num(i.val, casas))}${i.tip ? `<br>${esc(i.tip)}` : ""}`;
    return `<div class="linha alvo" role="row" data-tip="${esc(dica)}" tabindex="0" aria-label="${esc(i.rot)}: ${semDado ? esc(vazioTxt) : esc(num(i.val, casas))}">
      <span class="rot" role="cell">${esc(i.rot)}</span>
      <span class="trilho" role="cell">${semDado ? `<span class="nota-vazia">${esc(vazioTxt)}</span>` : `<div class="barra" style="width:${largura}%"></div>`}</span>
      <span class="val" role="cell">${semDado ? "–" : esc(num(i.val, casas))}</span></div>`;
  }).join("")}</div>`;
}

function contar(linhas, campo, ordem) {
  const c = new Map();
  linhas.forEach((l) => { const k = l[campo] ?? ""; c.set(k, (c.get(k) || 0) + 1); });
  let chaves = [...c.keys()];
  chaves = ordem ? ordem.filter((k) => c.has(k)).concat(chaves.filter((k) => !ordem.includes(k))) : chaves.sort((a, b) => c.get(b) - c.get(a));
  return chaves.map((k) => ({ chave: k, n: c.get(k) }));
}

/* ---------- estado geral (tasks, módulos) ---------- */
async function carregarEstado() {
  try {
    estado.info = await api("/api/estado");
  } catch (e) { toast(`Erro ao ler o estado: ${e.message}`); return; }
  const info = estado.info;
  $("#projeto").textContent = info.projeto ? `· ${info.projeto.replace(/^Raio-X 360\s*·?\s*/, "")}` : "";

  const avisos = [];
  for (const [nome, m] of Object.entries(info.modulos)) {
    if (nome === "prompts" || nome === "pipeline") continue;
    avisos.push(`<span class="aviso" data-tip="${esc(m.ok ? "módulo carregado" : m.erro)}">${m.ok ? "●" : "○"} ${esc(m.task)} ${esc(nome)} ${m.ok ? "ativo" : "pendente"}</span>`);
  }
  avisos.push(info.claude_configurado
    ? `<span class="aviso ativo">● Claude ativo · ${esc(info.modelo || "")}</span>`
    : `<span class="aviso falta">ANTHROPIC_API_KEY não configurada: sem extração, C4, C7, C8 e C9 ficam vazios</span>`);
  if (info.limites) avisos.push(`<span class="aviso" data-tip="Por URL. A extração tem limite próprio: site lento não tira a extração do lead.">limite ${esc(info.limites.coleta)} s coleta + ${esc(info.limites.extracao)} s extração</span>`);
  atualizarContagem();
  $("#avisos-modulos").innerHTML = avisos.join("");

  // pipeline
  const okEtapa = { normalizando: true, coletando: true, gravando: true, extraindo: info.modulos.extrator.ok, percepcao: info.modulos.percepcao.ok, pontuando: info.modulos.regras.ok };
  const desc = {
    normalizando: "Limpa a URL e detecta duplicados e inválidas",
    coletando: "Site, sitemap, plataforma, CNPJ, BrasilAPI, RDAP, Tranco, Reclame Aqui (com cache)",
    extraindo: "Claude extrai sinais com trecho literal e URL",
    percepcao: "Avaliações dos usuários viram C11 e alertas",
    pontuando: "Notas C1–C11, scores, risco, fit e squad",
    gravando: `Aba lead em ${info.planilha} (ou saida/raiox.csv)`,
  };
  $("#pipeline").innerHTML = info.etapas.map((e, i) => `${i ? '<span class="pipe-seta" aria-hidden="true">→</span>' : ""}
    <div class="pipe-no" data-ok="${okEtapa[e.chave]}">
      <div class="t">${esc(e.task)} · ${okEtapa[e.chave] ? "ativo" : "pendente"}</div>
      <div class="n">${esc(e.nome)}</div>
      <div class="meta">${esc(desc[e.chave] || "")}</div></div>`).join("");

  // progresso
  const ts = info.tasks;
  const nConc = ts.filter((t) => t.situacao === "concluida").length;
  const nParc = ts.filter((t) => t.situacao === "parcial").length;
  const agora = new Date();
  const hhmm = `${String(agora.getHours()).padStart(2, "0")}:${String(agora.getMinutes()).padStart(2, "0")}`;
  $("#progresso-tasks").innerHTML = `
    <h3>Progresso das tasks: ${nConc} concluídas, ${nParc} parciais, ${ts.length - nConc - nParc} pendentes</h3>
    <div class="barra-tasks" role="img" aria-label="${nConc} de ${ts.length} tasks concluídas">
      ${ts.map((t) => `<span class="${esc(t.situacao)}" style="flex:1" data-tip="<b>${esc(t.id)} · ${esc(t.titulo)}</b>${esc(rotSit(t.situacao))}"></span>`).join("")}
    </div>
    <div class="legenda-mini">■ concluída (todos os arquivos existem) · ▨ parcial · □ pendente</div>
    <div class="marcos">${Object.entries(info.marcos || {}).map(([h, txt]) => `<div class="marco ${h <= hhmm ? "passou" : ""}"><b>${esc(h)}</b>${esc(txt)}</div>`).join("")}</div>`;

  $("#lista-tasks").innerHTML = ts.map((t) => `
    <article class="task">
      <div class="task-cab">
        <div><span class="task-id">${esc(t.id)}</span> ${esc(t.titulo)}</div>
        <span class="sit sit-${esc(t.situacao)}"><span class="ic" aria-hidden="true">${t.situacao === "concluida" ? "✓" : t.situacao === "parcial" ? "!" : "–"}</span>${esc(rotSit(t.situacao))}</span>
      </div>
      <div class="meta">${esc(t.responsavel || "")} · prazo ${esc(t.prazo || "–")} · depende de ${t.depende_de.length ? esc(t.depende_de.join(", ")) : "nada"}</div>
      <ul class="arquivos">${t.arquivos.map((a) => `<li class="${a.existe ? "ok" : ""}">${esc(a.caminho)}</li>`).join("")}</ul>
      <div><b class="meta">Aceite</b><ul class="lista-simples meta">${t.aceite.map((a) => `<li>${esc(a)}</li>`).join("")}</ul></div>
      <div><button class="link" data-prompt="${esc(t.id)}">Ver prompt da task</button></div>
    </article>`).join("");
}
const rotSit = (s) => ({ concluida: "Concluída", parcial: "Parcial", pendente: "Pendente" }[s] || s);

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-prompt]");
  if (b) {
    const t = estado.info.tasks.find((x) => x.id === b.dataset.prompt);
    $("#dlg-prompt-titulo").textContent = `${t.id} · ${t.titulo}`;
    $("#dlg-prompt-corpo").textContent = t.prompt;
    $("#dlg-prompt").showModal();
  }
  const f = e.target.closest("[data-fechar]");
  if (f) f.closest("dialog").close();
});
$$("dialog").forEach((d) => d.addEventListener("click", (e) => { if (e.target === d) d.close(); }));

/* ---------- analisar URL ---------- */
function atualizarContagem() {
  const n = separarUrls($("#urls").value).length;
  const max = estado.info?.max_urls || 50;
  $("#n-urls").textContent = n === 0 ? "Nenhuma URL" : `${n} URL${n > 1 ? "s" : ""}${n > max ? ` · máximo de ${max} por envio` : ""}`;
  $("#btn-analisar").textContent = n > 1 ? `Analisar ${n} URLs` : "Analisar";
}
$("#urls").addEventListener("input", atualizarContagem);
$("#urls").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); $("#form-url").requestSubmit(); }
});

$("#form-url").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const urls = separarUrls(fd.get("urls"));
  if (!urls.length) { toast("Cole ao menos uma URL"); return; }
  const max = estado.info?.max_urls || 50;
  if (urls.length > max) { toast(`No máximo ${max} URLs por envio (há ${urls.length})`); return; }
  const corpo = { urls, destino: fd.get("destino"), forcar: fd.get("forcar") === "on" };
  $("#btn-analisar").disabled = true;
  try {
    const { trabalho } = await api("/api/processar", { method: "POST", body: JSON.stringify(corpo) });
    acompanhar(trabalho);
  } catch (err) {
    toast(err.message);
    $("#btn-analisar").disabled = false;
  }
});

function desenharStepper(t) {
  $("#stepper").innerHTML = t.etapas.map((e) => `
    <li class="passo" data-estado="${esc(e.estado)}">
      <div class="p-topo"><span class="ic" aria-hidden="true">${ICONE_ETAPA[e.estado] ?? ""}</span>${esc(e.nome)}</div>
      <div class="p-task">${esc(e.task)} · ${esc(e.estado)}</div>
      <div class="p-det">${esc(e.detalhe)}</div>
    </li>`).join("");
}

function tituloExecucao(t) {
  $("#exec-titulo").textContent = t.estado === "concluido" ? `Concluído · ${t.descricao}` : t.estado === "erro" ? `Erro · ${t.descricao}` : `Processando · ${t.descricao}`;
  $("#exec-tempo").textContent = `${t.segundos.toLocaleString("pt-BR")} s`;
}

/* várias URLs: progresso e uma linha por URL (clique abre o raio-x) */
function desenharMulti(t) {
  const prontos = t.itens.filter((i) => i.etapa === "pronto");
  const porStatus = contar(prontos, "status", ORDEM_STATUS);
  $("#multi").innerHTML = `
    <div class="multi-resumo">
      <b>${t.prontos} de ${t.total} prontas</b>
      <div class="medidor" role="progressbar" aria-label="URLs prontas" aria-valuemin="0" aria-valuemax="${t.total}" aria-valuenow="${t.prontos}"><span style="width:${t.total ? (t.prontos / t.total) * 100 : 0}%"></span></div>
      <span class="sub">${porStatus.map((c) => `${c.n} ${esc(ROTULO_STATUS[c.chave] ?? c.chave)}`).join(" · ")}</span>
    </div>
    ${t.destino ? `<p class="meta">Gravado em ${esc(t.destino)}</p>` : ""}
    <div class="tabela-wrap"><table class="tabela" id="tabela-multi">
      <thead><tr><th>id</th><th>URL enviada</th><th>domínio</th><th>status</th><th>squad</th><th>potencial</th><th>risco</th><th>tempo</th><th>motivo</th></tr></thead>
      <tbody>${t.itens.map((i) => {
        const pronto = i.etapa === "pronto";
        const motivo = i.status === "DUPLICADO" && i.duplicado_de ? `duplicado do id ${i.duplicado_de}` : i.motivo || "";
        return `<tr data-trab="${esc(t.id)}" data-lead="${esc(i.id)}" class="${pronto ? "" : "aguardando"}" ${pronto ? 'tabindex="0"' : ""}>
          <td class="num">${esc(i.id)}</td>
          <td>${esc(i.entrada)}</td>
          <td>${esc(i.dominio || "–")}</td>
          <td>${pronto ? statusPill(i.status) : `<span class="etapa-txt">${esc(ROT_ETAPA[i.etapa] || i.etapa)}…</span>`}</td>
          <td>${esc(i.squad || "–")}</td>
          <td class="num">${num(i.potencial)}</td>
          <td>${esc(i.risco || "–")}</td>
          <td class="num">${i.segundos == null ? "–" : `${num(i.segundos, 1)} s`}</td>
          <td class="motivo-cel" title="${esc(motivo)}">${esc(motivo)}</td>
        </tr>`;
      }).join("")}</tbody></table></div>
    <p class="legenda-mini">Clique numa linha pronta para ver o raio-x completo.</p>`;
}

async function abrirCartaoTrabalho(tid, id) {
  let d;
  try { d = await api(`/api/trabalhos/${encodeURIComponent(tid)}/leads/${encodeURIComponent(id)}`); } catch (e) { toast(e.message); return; }
  $("#dlg-titulo").textContent = `Lead ${id}`;
  $("#dlg-corpo").innerHTML = `
    <div class="acoes" style="margin-bottom:12px">
      <button class="primario" data-reprocessar="${esc(id)}">Reprocessar este lead</button>
      <button data-reprocessar="${esc(id)}" data-forcar="1">Reprocessar sem cache</button>
    </div>${cartaoResultado(d)}`;
  if (!$("#dlg-lead").open) $("#dlg-lead").showModal();
}
document.addEventListener("click", (e) => {
  const tr = e.target.closest("#tabela-multi tr[data-lead]:not(.aguardando)");
  if (tr) abrirCartaoTrabalho(tr.dataset.trab, tr.dataset.lead);
  const b = e.target.closest("[data-abrir-lead]");
  if (b) abrirLead(b.dataset.abrirLead);
});
document.addEventListener("keydown", (e) => {
  const tr = e.target.closest?.("#tabela-multi tr[data-lead]:not(.aguardando)");
  if (tr && e.key === "Enter") abrirCartaoTrabalho(tr.dataset.trab, tr.dataset.lead);
});

async function acompanhar(id) {
  estado.trabalhoAtual = id;
  $("#execucao").hidden = false;
  $("#resultado").innerHTML = "";
  $("#multi").innerHTML = "";
  let vistoRodando = false;
  while (estado.trabalhoAtual === id) {
    let t;
    try { t = await api(`/api/trabalhos/${id}`); } catch (e) { toast(e.message); break; }
    const multi = t.tipo === "urls";
    $("#stepper").hidden = multi;
    if (multi) desenharMulti(t); else { $("#multi").innerHTML = ""; desenharStepper(t); }
    tituloExecucao(t);
    if (t.estado === "concluido" || t.estado === "erro") {
      $("#btn-analisar").disabled = false;
      if (t.estado === "erro") $("#resultado").innerHTML = `<div class="cartao"><b>Erro:</b> ${esc(t.erro)}</div>`;
      else {
        if (!multi && t.resultado) $("#resultado").innerHTML = cartaoResultado({ ...t.resultado, destino: t.destino });
        if (vistoRodando && t.tipo !== "lead") { $("#urls").value = ""; atualizarContagem(); }
      }
      atualizarBadge();
      break;
    }
    vistoRodando = true;
    await new Promise((r) => setTimeout(r, multi ? 1200 : 700));
  }
}

/* ---------- cartão de um lead ---------- */
function notasDe(linha, notas) {
  const evid = String(linha.evidencias || "").split(" · ");
  return Object.entries(CRITERIOS).map(([c, col]) => {
    const n = notas?.[c];
    const val = n ? n.valor : linha[col];
    const ev = n?.evidencia || evid.find((x) => x.startsWith(`${c}:`) || x.startsWith(`${c} `)) || "";
    return { rot: col, val: vazio(val) ? null : +val, tip: ev };
  });
}

function fato(r, v) {
  return `<div class="fato"><div class="r">${esc(r)}</div><div class="v">${vazio(v) ? "–" : esc(v)}</div></div>`;
}

function lista(itens, vazioTxt = "Nenhum") {
  const xs = (itens || []).filter((x) => !vazio(x));
  return xs.length ? `<ul class="lista-simples">${xs.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="vazio-txt">${esc(vazioTxt)}</p>`;
}

function blocoColeta(s) {
  if (!s) return `<p class="vazio-txt">Sem coleta em cache para este domínio.</p>`;
  const cnpj = s.cnpj ? `${s.cnpj.cnpj}${s.cnpj.situacao ? ` (${s.cnpj.situacao})` : ""}${s.cnpj.porte ? ` · ${s.cnpj.porte}` : ""}` : null;
  const rep = s.reputacao || {};
  const reput = rep.ra_selo ? `Reclame Aqui: ${rep.ra_selo}` : rep.cgov_indice_solucao != null ? `consumidor.gov: ${rep.cgov_indice_solucao}%` : null;
  return `<div class="fatos">
      ${fato("Site coletado", s.site_coletado ? `sim · ${s.paginas_coletadas.length} página(s)` : "não")}
      ${fato("Domínio final", s.dominio_final)}
      ${fato("Plataforma", s.plataforma)}
      ${fato("Carrinho", s.tem_carrinho == null ? null : s.tem_carrinho ? "sim" : "não")}
      ${fato("CNPJ", cnpj)}
      ${fato("Abertura CNPJ", s.cnpj?.data_abertura)}
      ${fato("Produtos (sitemap)", s.n_urls_produto == null ? null : s.n_urls_produto.toLocaleString("pt-BR"))}
      ${fato("Ticket mediano", s.ticket_mediano == null ? null : `R$ ${num(s.ticket_mediano)}`)}
      ${fato("Ranking Tranco", s.tranco_rank == null ? null : s.tranco_rank.toLocaleString("pt-BR"))}
      ${fato("Idade do domínio", s.idade_dominio_anos == null ? null : `${num(s.idade_dominio_anos, 1)} anos`)}
      ${fato("Idade do site", s.idade_site_anos == null ? null : `${num(s.idade_site_anos, 1)} anos`)}
      ${fato("Reputação", reput)}
      ${fato("Avaliações", s.avaliacoes?.length || null)}
      ${fato("Lista Procon", s.procon_lista ? "sim" : "não")}
      ${fato("Redes", (s.redes_sociais || []).join(", "))}
      ${fato("Apps", (s.apps || []).join(", "))}
    </div>
    ${s.motivos?.length ? `<details><summary class="meta">O que a coleta não conseguiu (${s.motivos.length})</summary>${lista(s.motivos)}</details>` : ""}`;
}

/* por que um lead não tem notas (vazio nunca vira 0) */
function semNotas(l) {
  return {
    DUPLICADO: `Duplicado: as notas estão no lead ${l.duplicado_de ?? "original"}.`,
    INVALIDA: "URL inválida: não há site para avaliar.",
    FORA_DO_AR: "Site fora do ar: sem dados para avaliar.",
    BLOQUEADO: "O site bloqueou o robô e as fontes externas deram menos de 3 critérios com nota.",
  }[l.status] || "Sem notas: nenhum critério teve dado suficiente. Vazio nunca vira 0.";
}

function cartaoResultado(d) {
  const l = d.linha || {};
  const notas = notasDe(l, d.notas);
  const temNotas = notas.some((n) => n.val !== null);
  const url = urlSegura(l.url_limpa);
  const fit = d.fit && Object.keys(d.fit).length
    ? Object.entries(d.fit).sort((a, b) => b[1] - a[1]).map(([p, v]) => ({ rot: p, val: v }))
    : null;
  const pontos = String(l.pontos_atencao || "").split(" · ");
  const alertas = String(l.alertas_risco || "").split(" | ");
  const evid = String(l.evidencias || "").split(" · ");
  return `<article class="cartao">
    <div class="res-cab">
      <div>
        <h2>${esc(l.dominio || l.url_bruta)} <small>id ${esc(l.id)}</small></h2>
        <div class="meta">${url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(url)}</a>` : esc(l.url_bruta)}${d.cache ? " · coleta do cache" : ""}${d.segundos != null ? ` · ${num(d.segundos, 1)} s` : ""}${d.destino ? ` · gravado em ${esc(d.destino)}` : ""}</div>
      </div>
      <div>${statusPill(l.status)}</div>
    </div>
    ${l.status_motivo ? `<p class="motivo">${esc(l.status_motivo)}</p>` : ""}
    ${l.status === "DUPLICADO" && !vazio(l.duplicado_de) ? `<p><button data-abrir-lead="${esc(l.duplicado_de)}">Abrir o lead ${esc(l.duplicado_de)} (original)</button></p>` : ""}
    <div class="fatos">
      ${fato("Tipo de URL", l.tipo_url)}
      ${fato("Duplicado de", l.duplicado_de)}
      ${fato("Segmento", l.segmento)}
      ${fato("Físico ou digital", l.fisico_ou_digital)}
      ${fato("Plataforma", l.plataforma)}
      ${fato("CNPJ", l.cnpj)}
      ${fato("Risco", l.nivel_risco_auto)}
      ${fato("Squad sugerido", l.squad_sugerido)}
      ${fato("Squad secundário", l.squad_secundario)}
      ${fato("Confiança", l.confianca_roteamento)}
      ${d.score_fila != null ? fato("Score da fila", num(d.score_fila)) : ""}
      ${d.diagnostico?.status_coleta ? fato("Extração (Claude)", d.diagnostico.extraiu ? `ok${(d.descartes || []).length ? ` · ${d.descartes.length} trecho(s) descartado(s)` : ""}` : (d.diagnostico.motivo_llm || null)) : ""}
    </div>
    <div class="grade-res">
      <div>
        <h3>Critérios C1–C11 (0 a 5)</h3>
        ${temNotas ? barras(notas, { max: 5 }) : `<p class="vazio-txt">${esc(semNotas(l))}</p>`}
        <p class="legenda-mini">Passe o mouse numa barra para ver a evidência. Cobertura: ${pct(l.cobertura)}</p>
      </div>
      <div>
        <h3>Scores por perfil (0 a 5)</h3>
        ${barras([
          { rot: "Potencial", val: l.score_potencial }, { rot: "Enterprise", val: l.score_enterprise },
          { rot: "Growth", val: l.score_growth }, { rot: "Digital", val: l.score_digital },
        ], { max: 5, casas: 2 })}
        ${l.justificativa_squad ? `<p class="legenda-mini">${esc(l.justificativa_squad)}</p>` : ""}
        ${l.squads_elegiveis ? `<p class="legenda-mini">Elegíveis: ${esc(l.squads_elegiveis)}</p>` : ""}
      </div>
    </div>
    <div class="grade-res" style="margin-top:16px">
      <div><h3>Alertas de risco</h3>${lista(alertas, "Nenhum alerta")}</div>
      <div><h3>Pontos de atenção</h3>${lista(pontos, "Nenhum ponto de atenção")}</div>
    </div>
    <div style="margin-top:16px">
      <h3>Fit com o portfólio Appmax</h3>
      ${fit ? barras(fit, { max: 100 }) : l.produtos_fit ? `<p>${esc(l.produtos_fit)}</p>` : `<p class="vazio-txt">Só para leads na fila (OK, OK parcial e rede social).</p>`}
    </div>
    <details style="margin-top:16px" ${d.sinais ? "open" : ""}><summary><b>Sinais coletados (T2)</b></summary>${blocoColeta(d.sinais)}</details>
    ${evid.filter(Boolean).length ? `<details style="margin-top:8px"><summary><b>Evidências (${evid.filter(Boolean).length})</b></summary>${lista(evid)}</details>` : ""}
  </article>`;
}

/* ---------- painel ---------- */
async function carregarLeads() {
  let d;
  try { d = await api("/api/leads"); } catch (e) { toast(e.message); return; }
  estado.leads = d.linhas;
  $("#origem-leads").textContent = `Fonte: ${d.origem} · ${d.linhas.length} linhas`;
  const ls = d.linhas;
  const naFila = ls.filter((l) => (estado.info?.status_na_fila || ["OK", "OK_PARCIAL", "REDE_SOCIAL"]).includes(l.status));
  const processados = ls.filter((l) => !vazio(l.status) && !["DUPLICADO", "INVALIDA"].includes(l.status));
  const aguardando = ls.filter((l) => vazio(l.status));
  const comScore = naFila.filter((l) => !vazio(l.score_potencial));
  const media = comScore.length ? comScore.reduce((s, l) => s + +l.score_potencial, 0) / comScore.length : null;
  const coberturas = naFila.filter((l) => !vazio(l.cobertura));
  const cobMedia = coberturas.length ? coberturas.reduce((s, l) => s + +l.cobertura, 0) / coberturas.length : null;
  const kpi = (r, v, dsc, frac) => `<div class="kpi"><div class="r">${esc(r)}</div><div class="v">${esc(v)}</div><div class="d">${esc(dsc)}</div>${frac != null ? `<div class="medidor" role="img" aria-label="${Math.round(frac * 100)}%"><span style="width:${Math.min(100, frac * 100)}%"></span></div>` : ""}</div>`;
  $("#kpis").innerHTML = [
    kpi("Leads", ls.length, "linhas na aba lead"),
    kpi("Processados", processados.length, `${aguardando.length} aguardando coleta`, ls.length ? processados.length / ls.length : 0),
    kpi("Na fila", naFila.length, "OK, OK parcial, rede social", ls.length ? naFila.length / ls.length : 0),
    kpi("Potencial médio", media == null ? "–" : num(media), "na fila, de 0 a 5", media == null ? null : media / 5),
    kpi("Cobertura média", cobMedia == null ? "–" : pct(cobMedia), "critérios com nota / 11", cobMedia),
  ].join("");

  $("#g-status").innerHTML = barras(contar(ls, "status", ORDEM_STATUS).map((c) => ({ rot: ROTULO_STATUS[c.chave] ?? c.chave, val: c.n })));
  const squads = contar(naFila, "squad_sugerido");
  $("#g-squad").innerHTML = naFila.length ? barras(squads.map((c) => ({ rot: c.chave || "sem squad", val: c.n }))) : `<p class="vazio-txt">Nenhum lead na fila ainda.</p>`;
  const plat = contar(ls.filter((l) => !vazio(l.plataforma)), "plataforma");
  $("#g-plataforma").innerHTML = plat.length ? barras(plat.slice(0, 8).map((c) => ({ rot: c.chave, val: c.n }))) + (plat.length > 8 ? `<p class="legenda-mini">+ ${plat.length - 8} outras</p>` : "") : `<p class="vazio-txt">Nenhuma plataforma detectada ainda.</p>`;

  preencherSelect("#filtro-status", [...new Set(ls.map((l) => l.status || ""))], (s) => ROTULO_STATUS[s] ?? s);
  preencherSelect("#filtro-squad", [...new Set(ls.map((l) => l.squad_sugerido).filter(Boolean))], (s) => s);
  desenharTabela();
}

function preencherSelect(sel, valores, rot) {
  const el = $(sel);
  const atual = el.value;
  const primeiro = el.options[0].outerHTML;
  el.innerHTML = primeiro + valores.sort().map((v) => `<option value="${esc(v || "__vazio")}">${esc(rot(v))}</option>`).join("");
  el.value = atual;
}

function desenharTabela() {
  const q = $("#busca").value.trim().toLowerCase();
  const fs = $("#filtro-status").value, fq = $("#filtro-squad").value;
  let ls = estado.leads.filter((l) =>
    (!q || [l.dominio, l.url_bruta, l.status_motivo, l.plataforma, l.segmento].some((x) => String(x || "").toLowerCase().includes(q))) &&
    (!fs || (fs === "__vazio" ? vazio(l.status) : l.status === fs)) &&
    (!fq || l.squad_sugerido === fq));
  const { col, dir } = estado.ordem;
  ls = ls.slice().sort((a, b) => {
    const x = a[col], y = b[col];
    if (vazio(x) && vazio(y)) return 0;
    if (vazio(x)) return 1;
    if (vazio(y)) return -1;
    const r = !isNaN(+x) && !isNaN(+y) ? +x - +y : String(x).localeCompare(String(y), "pt-BR");
    return dir === "asc" ? r : -r;
  });
  $$("#tabela-leads th").forEach((th) => (th.dataset.dir = th.dataset.ord === col ? dir : ""));
  $("#contagem").textContent = `${ls.length} de ${estado.leads.length}`;
  $("#tabela-leads tbody").innerHTML = ls.map((l) => `
    <tr data-id="${esc(l.id)}" tabindex="0">
      <td class="num">${esc(l.id)}</td>
      <td>${esc(l.dominio || l.url_bruta)}</td>
      <td>${statusPill(l.status)}</td>
      <td>${esc(l.plataforma || "–")}</td>
      <td class="num">${num(l.score_potencial)}</td>
      <td class="num">${pct(l.cobertura)}</td>
      <td>${esc(l.nivel_risco_auto || "–")}</td>
      <td>${esc(l.squad_sugerido || "–")}</td>
      <td class="motivo-cel" title="${esc(l.status_motivo)}">${esc(l.status_motivo || "")}</td>
    </tr>`).join("");
}
$("#busca").addEventListener("input", desenharTabela);
$("#filtro-status").addEventListener("change", desenharTabela);
$("#filtro-squad").addEventListener("change", desenharTabela);
$$("#tabela-leads th[data-ord]").forEach((th) => th.addEventListener("click", () => {
  const c = th.dataset.ord;
  estado.ordem = { col: c, dir: estado.ordem.col === c && estado.ordem.dir === "asc" ? "desc" : "asc" };
  desenharTabela();
}));
$("#btn-atualizar").addEventListener("click", carregarLeads);

async function abrirLead(id) {
  let d;
  try { d = await api(`/api/leads/${encodeURIComponent(id)}`); } catch (e) { toast(e.message); return; }
  $("#dlg-titulo").textContent = `Lead ${id}`;
  $("#dlg-corpo").innerHTML = `
    <div class="acoes" style="margin-bottom:12px">
      <button class="primario" data-reprocessar="${esc(id)}">Reprocessar este lead</button>
      <button data-reprocessar="${esc(id)}" data-forcar="1">Reprocessar sem cache</button>
    </div>${cartaoResultado({ linha: d.linha, sinais: d.sinais })}`;
  $("#dlg-lead").showModal();
}
$("#tabela-leads tbody").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-id]"); if (tr) abrirLead(tr.dataset.id); });
$("#tabela-leads tbody").addEventListener("keydown", (e) => { const tr = e.target.closest("tr[data-id]"); if (tr && e.key === "Enter") abrirLead(tr.dataset.id); });

document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-reprocessar]");
  if (!b) return;
  const destino = document.querySelector("input[name=destino]:checked")?.value || "planilha";
  try {
    const { trabalho } = await api("/api/reprocessar", { method: "POST", body: JSON.stringify({ id: +b.dataset.reprocessar, forcar: !!b.dataset.forcar, destino }) });
    $("#dlg-lead").close();
    abrirAba("analisar");
    acompanhar(trabalho);
  } catch (err) { toast(err.message); }
});

$("#btn-lote").addEventListener("click", async () => {
  const destino = document.querySelector("input[name=destino]:checked")?.value || "planilha";
  if (!confirm(`Processar todas as URLs da aba urls e gravar em ${destino === "csv" ? "saida/raiox.csv" : "planilha (aba lead)"}? Pode levar alguns minutos.`)) return;
  try {
    const { trabalho } = await api("/api/lote", { method: "POST", body: JSON.stringify({ destino }) });
    estado.loteAtual = trabalho;
    abrirAba("trabalhos");
  } catch (err) { toast(err.message); }
});

/* ---------- execuções ---------- */
async function carregarTrabalhos() {
  let ts;
  try { ts = await api("/api/trabalhos"); } catch { return; }
  const rot = { na_fila: "na fila", rodando: "rodando", concluido: "concluído", erro: "erro" };
  const ic = { na_fila: "", rodando: "•", concluido: "✓", erro: "⨯" };
  const cls = { concluido: "ok", erro: "erro", rodando: "", na_fila: "" };
  $("#lista-trabalhos").innerHTML = ts.length ? ts.map((t) => `
    <div class="trab">
      <span class="tipo">${esc(ROT_TIPO[t.tipo] || t.tipo)}</span>
      <span>${esc(t.descricao)}${t.destino ? `<br><span class="meta">${esc(t.destino)}</span>` : ""}${t.erro ? `<br><span class="meta">${esc(t.erro)}</span>` : ""}</span>
      <span class="sit"><span class="ic ${cls[t.estado]}" aria-hidden="true">${ic[t.estado]}</span>${esc(rot[t.estado])}</span>
      <span class="meta">${t.total > 1 ? `${esc(t.prontos)}/${esc(t.total)} · ` : ""}${esc(t.segundos)} s</span>
      <button data-ver-trab="${esc(t.id)}" data-tipo="${esc(t.tipo)}">Ver</button>
    </div>`).join("") : `<p class="vazio-txt">Nenhuma execução ainda.</p>`;
  if (estado.loteAtual) await desenharLote(estado.loteAtual);
  atualizarBadge(ts);
  const rodando = ts.some((t) => t.estado === "rodando" || t.estado === "na_fila");
  clearTimeout(estado.pollTrab);
  if (rodando && !$("#aba-trabalhos").hidden) estado.pollTrab = setTimeout(carregarTrabalhos, 1500);
}

async function desenharLote(id) {
  let t;
  try { t = await api(`/api/trabalhos/${id}`); } catch { return; }
  const prontos = t.itens.filter((i) => i.etapa === "pronto").length;
  const porStatus = contar(t.itens.filter((i) => i.etapa === "pronto"), "status", ORDEM_STATUS);
  $("#lote-detalhe").innerHTML = `<div class="cartao">
    <h2>Lote · ${prontos} de ${t.itens.length} prontos · ${esc(t.segundos)} s</h2>
    <div class="medidor" style="height:10px;margin:10px 0 16px" role="img" aria-label="${prontos} de ${t.itens.length}"><span style="width:${t.itens.length ? (prontos / t.itens.length) * 100 : 0}%"></span></div>
    <ol class="stepper" style="margin-bottom:16px">${t.etapas.map((e) => `<li class="passo" data-estado="${esc(e.estado)}"><div class="p-topo"><span class="ic" aria-hidden="true">${ICONE_ETAPA[e.estado] ?? ""}</span>${esc(e.nome)}</div><div class="p-task">${esc(e.task)} · ${esc(e.estado)}</div><div class="p-det">${esc(e.detalhe)}</div></li>`).join("")}</ol>
    ${porStatus.length ? `<h3>Status dos prontos</h3>${barras(porStatus.map((c) => ({ rot: ROTULO_STATUS[c.chave] ?? c.chave, val: c.n })))}` : ""}
    <h3 style="margin-top:16px">Por URL</h3>
    <div class="lote-grade">${t.itens.map((i) => `<div class="lote-item"><span class="d" title="${esc(i.dominio)}">${esc(i.id)} · ${esc(i.dominio)}</span><span class="e">${i.etapa === "pronto" ? statusPill(i.status) : esc(i.etapa)}</span></div>`).join("")}</div>
    ${t.erro ? `<p class="motivo">${esc(t.erro)}</p>` : ""}</div>`;
}

document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-ver-trab]");
  if (!b) return;
  if (b.dataset.tipo === "lote") { estado.loteAtual = b.dataset.verTrab; desenharLote(b.dataset.verTrab); return; }
  abrirAba("analisar");
  acompanhar(b.dataset.verTrab);
});

async function atualizarBadge(ts) {
  if (!ts) { try { ts = await api("/api/trabalhos"); } catch { return; } }
  const n = ts.filter((t) => t.estado === "rodando" || t.estado === "na_fila").length;
  const b = $("#badge-trab");
  b.hidden = !n;
  b.textContent = n;
}

/* ---------- início ---------- */
carregarEstado();
const inicial = (location.hash || "").slice(1);
abrirAba(["analisar", "painel", "tasks", "trabalhos"].includes(inicial) ? inicial : "analisar");
setInterval(atualizarBadge, 4000);
