"""Cache das coletas em cache.csv (raiz do projeto), uma linha por domínio.

Colunas: dominio, data_coleta, status, motivo, sinais_json, paginas_json.

- Falhas também ficam no cache, para não serem tentadas a cada execução;
  coleta.coletar(..., forcar=True) ignora o cache.
- Gravação atômica (arquivo temporário + os.replace) e protegida por lock,
  porque o lote coleta vários domínios em paralelo.
- Linha ilegível ou arquivo corrompido = sem cache (nunca derruba a coleta).
"""
from __future__ import annotations

import csv
import json
import os
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from raiox import config
from raiox.modelos import Pagina, SinaisCodigo

COLUNAS = ["dominio", "data_coleta", "status", "motivo", "sinais_json", "paginas_json"]
ARQUIVO = config.RAIZ / "cache.csv"

_lock = threading.RLock()
csv.field_size_limit(2**31 - 1)  # textos das páginas passam do limite padrão (128 KB)


def _chave(dominio: str) -> str:
    return dominio.strip().lower()


def _ler_tudo() -> dict[str, dict[str, str]]:
    caminho = Path(ARQUIVO)
    if not caminho.exists():
        return {}
    with open(caminho, encoding="utf-8", newline="") as f:
        return {linha["dominio"]: linha for linha in csv.DictReader(f) if linha.get("dominio")}


def ler(dominio: str) -> tuple[SinaisCodigo, list[Pagina], str, str] | None:
    """-> (sinais, paginas, status, motivo) do domínio, ou None se não houver."""
    with _lock:
        try:
            linha = _ler_tudo().get(_chave(dominio))
        except (OSError, csv.Error, UnicodeDecodeError):
            return None
    if not linha:
        return None
    try:
        sinais = SinaisCodigo.model_validate_json(linha["sinais_json"])
        paginas = [Pagina.model_validate(p) for p in json.loads(linha["paginas_json"] or "[]")]
    except (ValueError, TypeError):
        return None
    return sinais, paginas, linha["status"], linha["motivo"]


def gravar(dominio: str, sinais: SinaisCodigo, paginas: list[Pagina], status: str, motivo: str) -> None:
    """Grava (ou sobrescreve) a linha do domínio. Levanta OSError se não conseguir."""
    linha = {
        "dominio": _chave(dominio),
        "data_coleta": datetime.now().isoformat(timespec="seconds"),
        "status": status,
        "motivo": motivo,
        "sinais_json": sinais.model_dump_json(),
        "paginas_json": json.dumps([p.model_dump() for p in paginas], ensure_ascii=False),
    }
    with _lock:
        try:
            tudo = _ler_tudo()
        except (OSError, csv.Error, UnicodeDecodeError):
            tudo = {}  # arquivo corrompido: recomeça
        tudo[linha["dominio"]] = linha
        _escrever(tudo)


def _escrever(tudo: dict[str, dict[str, str]]) -> None:
    destino = Path(ARQUIVO)
    fd, tmp = tempfile.mkstemp(prefix=".cache-", suffix=".csv", dir=destino.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            escritor = csv.DictWriter(f, fieldnames=COLUNAS)
            escritor.writeheader()
            for dominio in sorted(tudo):
                escritor.writerow({c: tudo[dominio].get(c, "") for c in COLUNAS})
        for tentativa in range(5):  # no Windows o arquivo pode estar aberto por um instante
            try:
                os.replace(tmp, destino)
                return
            except PermissionError:
                if tentativa == 4:
                    raise
                time.sleep(0.2)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
