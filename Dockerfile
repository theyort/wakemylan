# WakeMyLAN — image Docker (amd64, arm64)
# À lancer en réseau hôte avec la capacité NET_RAW : voir docker-compose.yml.
# L'application tourne sous un utilisateur dédié (uid/gid 1000), jamais en root : la seule capacité
# dont elle a besoin (NET_RAW, ARP brut) est attachée à l'interpréteur Python (setcap).
FROM python:3.13-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    WAKEMYLAN_DATA_DIR=/data \
    WAKEMYLAN_PORT=8088

# iproute2 : commande « ip » (interfaces, routes) ; tzdata : fuseau horaire (TZ) ; curl : base des fabricants
# libcap2-bin : setcap, pour donner NET_RAW à Python. À ne pas désinstaller ensuite : iproute2 en dépend,
# la commande « ip » partirait avec (setcap est de toute façon sans effet dans un conteneur sans SETFCAP)
RUN apt-get update \
 && apt-get install -y --no-install-recommends iproute2 curl ca-certificates tzdata libcap2-bin \
 && setcap cap_net_raw+ep "$(readlink -f /usr/local/bin/python3)" \
 && rm -rf /var/lib/apt/lists/* \
 && find / -xdev -type f -perm /6000 -exec chmod a-s {} + \
 && groupadd --gid 1000 wakemylan \
 && useradd --uid 1000 --gid 1000 --no-create-home --home-dir /data --shell /usr/sbin/nologin wakemylan \
 && mkdir -p /data && chown 1000:1000 /data \
 && ip -V && curl --version

WORKDIR /app
COPY requirements.txt constraints.txt ./
RUN pip install -r requirements.txt -c constraints.txt

# base OUI de l'IEEE (fabricants) livrée dans l'image ; une copie plus récente dans /data est prioritaire
RUN mkdir -p share && (curl -fsSL --retry 3 -o share/oui.csv https://standards-oui.ieee.org/oui/oui.csv \
    || echo "Base OUI indisponible : elle sera téléchargée dans /data par l'installation classique")

COPY app ./app
COPY CHANGELOG.md LICENSE THIRD-PARTY-NOTICES.md ./

USER 1000:1000
VOLUME ["/data"]
EXPOSE 8088
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request as u; h=os.environ.get('WAKEMYLAN_HOST') or '0.0.0.0'; h={'0.0.0.0':'127.0.0.1','::':'127.0.0.1'}.get(h,h); u.urlopen('http://%s:%s/api/auth/state' % ('[%s]' % h if ':' in h else h, os.environ.get('WAKEMYLAN_PORT') or '8088'), timeout=4)" || exit 1

CMD ["python", "-m", "app.main"]
