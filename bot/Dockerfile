FROM python:3.12-slim

RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /bot
COPY requirements.txt .
# claude-agent-sdk bevat de Claude Code-binary (~300 MB); de SDK start die zelf als subproces
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py agent.py ./

# Geen root, geen docker-socket, geen host-mounts: acties lopen via de dashboard-API.
# Eigen HOME omdat Claude Code sessies in ~/.claude bewaart.
RUN useradd --create-home bot && mkdir /data && chown bot /data
USER bot
CMD ["python", "-u", "bot.py"]
