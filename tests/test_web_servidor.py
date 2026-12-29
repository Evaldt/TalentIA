"""Subir a interface quando a porta já está ocupada: pela própria interface (só
avisa e sai com 0) ou por outro programa (mensagem clara e sai com 1)."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from raiox.web import __main__ as web


def _servir(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_ja_rodando_so_avisa(capsys):
    srv = _servir(web.Manipulador)
    try:
        assert web.main(["--porta", str(srv.server_address[1])]) == 0
        assert "já está rodando" in capsys.readouterr().out
    finally:
        srv.shutdown()
        srv.server_close()


def test_porta_de_outro_programa_explica(capsys):
    class Outro(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(404)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = _servir(Outro)
    try:
        porta = srv.server_address[1]
        assert web.main(["--porta", str(porta)]) == 1
        assert f"--porta {porta + 1}" in capsys.readouterr().err
    finally:
        srv.shutdown()
        srv.server_close()
