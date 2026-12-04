# WakeMyLAN — image Docker (amd64, arm64)
# À lancer en réseau hôte avec la capacité NET_RAW : voir docker-compose.yml.
FROM python:3.13-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    WAKEMYLAN_DATA_DIR=/data \
    WAKEMYLAN_PORT=8088

# iproute2 : commande « ip » (interfaces, routes) ; tzdata : fuseau horaire (TZ) ; curl : base des fabricants
RUN apt-get update \
 && apt-get install -y --no-install-recommends iproute2 curl ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt constraints.txt ./
RUN pip install -r requirements.txt -c constraints.txt

# base OUI de l'IEEE (fabricants) livrée dans l'image ; une copie plus récente dans /data est prioritaire
RUN mkdir -p share && (curl -fsSL --retry 3 -o share/oui.csv https://standards-oui.ieee.org/oui/oui.csv \
    || echo "Base OUI indisponible : elle sera téléchargée dans /data par l'installation classique")

COPY app ./app
COPY CHANGELOG.md LICENSE THIRD-PARTY-NOTICES.md ./

VOLUME ["/data"]
EXPOSE 8088
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/auth/state' % os.environ.get('WAKEMYLAN_PORT', '8088'), timeout=4)" || exit 1

CMD ["python", "-m", "app.main"]
