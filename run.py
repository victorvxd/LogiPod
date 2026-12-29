"""Ponto de entrada.

Desenvolvimento:   python run.py          (ou: flask --app run run)
Produção:          use um servidor WSGI (ex.: waitress-serve --call run:create_app) atrás de HTTPS.
"""
import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(
        host=os.environ.get("DELIVERY_HOST", "127.0.0.1"),
        port=int(os.environ.get("DELIVERY_PORT", "5000")),
        debug=os.environ.get("DELIVERY_DEBUG") == "1",
    )
