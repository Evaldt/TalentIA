"""Interface gráfica do Raio-X 360.

    ./interface.sh                   # prepara o ambiente se faltar, sobe e abre o navegador
    python -m raiox.web              # http://127.0.0.1:8360
    python -m raiox.web --abrir      # e abre no navegador (se já estiver rodando, só abre)
    python -m raiox.web --porta 9000 --host 0.0.0.0

Servidor só com a biblioteca padrão: a página em raiox/web/static e uma API JSON.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from raiox import config
from raiox.web import motor

ESTATICOS = Path(__file__).resolve().parent / "static"
gerenciador = motor.Gerenciador()


def _destino(corpo: dict) -> str:
    return "csv" if corpo.get("destino") == "csv" else "planilha"


class Manipulador(BaseHTTPRequestHandler):
    server_version = "RaioX/1.0"

    def log_message(self, formato, *args):  # silencioso, exceto erros
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            sys.stderr.write("[web] " + formato % args + "\n")

    # -- respostas --------------------------------------------------------
    def _json(self, dados, status: int = 200) -> None:
        corpo = json.dumps(dados, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def _arquivo(self, caminho: Path) -> None:
        try:
            caminho = caminho.resolve()
            caminho.relative_to(ESTATICOS)
            dados = caminho.read_bytes()
        except (OSError, ValueError):
            self._json({"erro": "não encontrado"}, 404)
            return
        tipo = mimetypes.guess_type(caminho.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", f"{tipo}; charset=utf-8" if tipo.startswith("text") or tipo.endswith("javascript") else tipo)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)

    def _corpo(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            dados = json.loads(self.rfile.read(n).decode("utf-8"))
            return dados if isinstance(dados, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}

    # -- rotas ------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        caminho = urlsplit(self.path).path.rstrip("/") or "/"
        partes = caminho.strip("/").split("/")
        try:
            if caminho == "/":
                return self._arquivo(ESTATICOS / "index.html")
            if partes[0] == "static":
                return self._arquivo(ESTATICOS.joinpath(*partes[1:]))
            if caminho == "/api/estado":
                modulos = motor.carregar_modulos()
                return self._json({
                    **motor.estado_tasks(),
                    "modulos": {k: {"task": v["task"], "ok": v["ok"], "erro": v["erro"]} for k, v in modulos.items()},
                    "etapas": [{"chave": k, "nome": n, "task": t} for k, n, t in motor.ETAPAS],
                    "planilha": str(config.PLANILHA.relative_to(config.RAIZ)) if config.PLANILHA.is_relative_to(config.RAIZ) else str(config.PLANILHA),
                    "claude_configurado": bool(config.ANTHROPIC_API_KEY),
                    "modelo": config.CLAUDE_MODEL,
                    "limites": {"coleta": config.TIMEOUT_URL, "extracao": config.TIMEOUT_EXTRACAO},
                    "max_urls": motor.MAX_URLS_POR_ENVIO,
                    "status_na_fila": sorted(config.STATUS_NA_FILA),
                })
            if caminho == "/api/leads":
                return self._json(motor.ler_leads())
            if len(partes) == 3 and partes[:2] == ["api", "leads"] and partes[2].isdigit():
                d = motor.detalhe_lead(int(partes[2]))
                return self._json(d) if d else self._json({"erro": "lead não encontrado"}, 404)
            if caminho == "/api/trabalhos":
                return self._json(gerenciador.listar())
            if len(partes) == 3 and partes[:2] == ["api", "trabalhos"]:
                t = gerenciador.obter(partes[2])
                return self._json(t) if t else self._json({"erro": "trabalho não encontrado"}, 404)
            if len(partes) == 5 and partes[:2] == ["api", "trabalhos"] and partes[3] == "leads" \
                    and partes[4].isdigit():
                c = gerenciador.cartao(partes[2], int(partes[4]))
                return self._json(c) if c else self._json({"erro": "lead não encontrado nesta execução"}, 404)
            self._json({"erro": "rota não encontrada"}, 404)
        except Exception as e:  # noqa: BLE001
            self._json({"erro": f"{type(e).__name__}: {e}"}, 500)

    def do_POST(self) -> None:  # noqa: N802
        caminho = urlsplit(self.path).path.rstrip("/")
        corpo = self._corpo()
        forcar = bool(corpo.get("forcar"))
        try:
            if caminho == "/api/processar":
                # {"urls": [...]} ou {"urls": "texto colado"} ou {"url": "..."}
                urls = motor.separar_urls(corpo.get("urls") if corpo.get("urls") is not None
                                          else corpo.get("url"))
                if not urls:
                    return self._json({"erro": "Informe ao menos uma URL"}, 400)
                longas = [u for u in urls if len(u) > 2000]
                if longas:
                    return self._json({"erro": f"URL longa demais: {longas[0][:80]}…"}, 400)
                try:
                    trabalho = gerenciador.processar_urls(urls, _destino(corpo), forcar)
                except ValueError as e:
                    return self._json({"erro": str(e)}, 400)
                return self._json({"trabalho": trabalho, "n": len(urls)}, HTTPStatus.ACCEPTED)
            if caminho == "/api/reprocessar":
                try:
                    id_ = int(corpo.get("id"))
                except (TypeError, ValueError):
                    return self._json({"erro": "id inválido"}, 400)
                return self._json({"trabalho": gerenciador.reprocessar(id_, _destino(corpo), forcar)},
                                  HTTPStatus.ACCEPTED)
            if caminho == "/api/lote":
                return self._json({"trabalho": gerenciador.lote(_destino(corpo), forcar)}, HTTPStatus.ACCEPTED)
            self._json({"erro": "rota não encontrada"}, 404)
        except Exception as e:  # noqa: BLE001
            self._json({"erro": f"{type(e).__name__}: {e}"}, 500)


def _raiox_respondendo(endereco: str) -> bool:
    """Já há uma interface do Raio-X neste endereço? (porta ocupada por ela mesma)"""
    import urllib.request
    try:
        with urllib.request.urlopen(f"{endereco}/api/estado", timeout=2) as r:
            return r.status == 200 and "claude_configurado" in json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return False


def _abrir_navegador(endereco: str) -> None:
    import threading
    import webbrowser
    threading.Timer(0.8, lambda: webbrowser.open(endereco)).start()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m raiox.web", description="Interface gráfica do Raio-X 360")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--porta", type=int, default=8360)
    ap.add_argument("--abrir", action="store_true", help="abre a interface no navegador")
    a = ap.parse_args(argv)
    endereco = f"http://{'127.0.0.1' if a.host in ('0.0.0.0', '') else a.host}:{a.porta}"
    try:
        servidor = ThreadingHTTPServer((a.host, a.porta), Manipulador)
    except OSError:
        if _raiox_respondendo(endereco):
            print(f"Raio-X 360 · a interface já está rodando em {endereco}", flush=True)
            if a.abrir:
                _abrir_navegador(endereco)
            return 0
        print(f"A porta {a.porta} está ocupada por outro programa. Use outra: "
              f"python -m raiox.web --porta {a.porta + 1}", file=sys.stderr)
        return 1
    servidor.daemon_threads = True
    if not config.ANTHROPIC_API_KEY:
        print("Aviso: ANTHROPIC_API_KEY vazia no .env; a extração com o Claude fica desligada.", file=sys.stderr)
    print(f"Raio-X 360 · interface em {endereco}  (Ctrl+C para sair)", flush=True)
    if a.abrir:
        _abrir_navegador(endereco)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        servidor.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
