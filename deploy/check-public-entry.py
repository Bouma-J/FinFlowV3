"""Vérifie l'adresse réellement publiée par la filiale."""
import argparse
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import ssl
from urllib.parse import urlsplit
from urllib.request import urlopen


class Interface(HTMLParser):
    def __init__(self):
        super().__init__()
        self.root = self.bundle = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "div" and values.get("id") == "root":
            self.root = True
        if tag == "meta" and values.get("name") == "application-name" and values.get("content") == "FinFlow":
            self.bundle = True


def check(base, cafile=None):
    parsed = urlsplit(base)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("FRONTEND_BASE_URL doit désigner l’adresse publique de FinFlow.")
    context = None
    if parsed.scheme == "https":
        context = ssl.create_default_context()
        if cafile:
            context.load_verify_locations(cafile=cafile)
    for suffix in ("/", "/api/v1/health/"):
        address = base.rstrip("/") + suffix
        with urlopen(address, timeout=8, context=context) as response:
            if response.status != 200 or response.geturl() != address:
                raise ValueError(f"Vérifiez l’adresse publiée et ses redirections ({suffix}).")
            body = response.read(512 * 1024)
            if suffix == "/":
                page = Interface()
                page.feed(body.decode("utf-8"))
                if not (page.root and page.bundle):
                    raise ValueError("L’adresse publiée ne sert pas l’interface FinFlow.")
            elif json.loads(body).get("ready") is not True:
                raise ValueError("L’API publiée ne confirme pas la disponibilité de FinFlow.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("env_file", type=Path)
    args = parser.parse_args()
    config = dict(line.split("=", 1) for line in args.env_file.read_text(encoding="utf-8").splitlines()
                  if "=" in line and not line.lstrip().startswith("#"))
    try:
        cafile = os.environ.get("FINFLOW_PUBLIC_CA_FILE")
        if not cafile and (args.env_file.parent / ".finflow-tls-mode").is_file():
            installed_cert = Path("/etc/finflow/tls/current/fullchain.pem")
            if installed_cert.is_file():
                cafile = str(installed_cert)
        check(config.get("FRONTEND_BASE_URL", "").strip().strip("\"'"), cafile)
    except (OSError, ValueError, AttributeError) as exc:
        parser.exit(1, f"Contrôle de l’adresse publique en échec : {exc}\n")
