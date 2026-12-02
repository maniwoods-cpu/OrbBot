#!/bin/bash
# One-time setup for the ORB bot on an Oracle Cloud Ubuntu server.
# Run with:  bash <(curl -sL https://raw.githubusercontent.com/maniwoods-cpu/OrbBot/main/setup.sh)
set -e

echo "==> Installing Python and git..."
sudo apt-get update -y
sudo apt-get install -y python3-venv python3-pip git

echo "==> Getting the bot code..."
cd "$HOME"
if [ -d OrbBot/.git ]; then
  git -C OrbBot pull
else
  git clone https://github.com/maniwoods-cpu/OrbBot.git
fi
cd OrbBot

echo "==> Installing libraries..."
python3 -m venv venv
./venv/bin/pip install --upgrade pip -q
./venv/bin/pip install -r requirements.txt -q

ENV_FILE="$HOME/orb.env"
if [ ! -s "$ENV_FILE" ]; then
  echo
  echo "==> Enter your keys (typing is hidden for the secret ones)."
  read -r  -p "Telegram bot token: "  -s TG_TOKEN </dev/tty; echo
  read -r  -p "Telegram chat ID: "       TG_CHAT  </dev/tty
  read -r  -p "Alpaca PAPER API key ID: " AP_KEY  </dev/tty
  read -r  -p "Alpaca PAPER secret key: " -s AP_SECRET </dev/tty; echo
  umask 077
  cat > "$ENV_FILE" <<EOF
TELEGRAM_TOKEN=$TG_TOKEN
TELEGRAM_CHAT_ID=$TG_CHAT
ALPACA_API_KEY=$AP_KEY
ALPACA_SECRET_KEY=$AP_SECRET
EOF
  chmod 600 "$ENV_FILE"
  echo "Keys saved to $ENV_FILE (only you can read it)."
else
  echo "==> Keys already saved in $ENV_FILE (delete it and rerun to change them)."
fi

echo "==> Setting the bot to run 24/7 and restart on its own..."
sudo tee /etc/systemd/system/orbbot.service >/dev/null <<EOF
[Unit]
Description=ORB trading bot
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$HOME/OrbBot
EnvironmentFile=$ENV_FILE
Environment=PYTHONUNBUFFERED=1
ExecStart=$HOME/OrbBot/venv/bin/python orb_bot.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable orbbot >/dev/null
sudo systemctl restart orbbot
sleep 5

echo
if systemctl is-active --quiet orbbot; then
  echo "DONE: bot is running. Check Telegram for 'ORB bot started'."
else
  echo "Bot did not start. Last log lines:"
  sudo journalctl -u orbbot -n 20 --no-pager
fi
echo
echo "Useful commands:"
echo "  Live logs:   sudo journalctl -u orbbot -f"
echo "  Restart:     sudo systemctl restart orbbot"
echo "  Update code: cd ~/OrbBot && git pull && sudo systemctl restart orbbot"
