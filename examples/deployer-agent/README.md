# Example: a deployer agent (bootstrap)

A ready, generic brain for the **deployer** pattern (mode 3 in
[`../../docs/OFFICE.ru.md`](../../docs/OFFICE.ru.md)): the first agent you deploy on
a fresh box, which then deploys every other agent **from chat** instead of the
terminal.

```
examples/deployer-agent/
├── CLAUDE.md                              # operating mandate: full server access + how to deploy
├── SOUL.md                               # generic persona (replace with your own voice)
└── .claude/skills/deploy-agent/SKILL.md  # the /deploy-agent protocol
```

## Use it

```bash
# 1) deploy this brain as the FIRST agent, with full server access
sudo deploy/deploy.sh \
  --name deployer \
  --token '<BOT_TOKEN>' \
  --users '[<your_telegram_id>]' \
  --brain-repo examples/deployer-agent \
  --topics 1:Deployer \
  --prefix deployer- \
  --create-user \
  --cc-token '<OAUTH_TOKEN>'

# 2) move it to a privileged unit so sudo works inside the bot
sudo sed '/NoNewPrivileges=true/d' /etc/systemd/system/tg-agent@.service \
  > /etc/systemd/system/tg-agent-power@.service
sudo systemctl daemon-reload
sudo systemctl disable --now tg-agent@deployer
sudo systemctl enable  --now tg-agent-power@deployer
systemctl show tg-agent-power@deployer -p NoNewPrivileges   # → NoNewPrivileges=no
```

Now DM the bot: *"deploy a copywriter, here's the token …"* — it walks the
`/deploy-agent` protocol (plan → your "yes" → dry-run → deploy → verify).

## Security

A deployer with full sudo means **whoever can message the bot can do anything on
the server**. Keep `--users` to your own IDs only, revoke a leaked bot token
immediately, and run this only on a personal box you fully own. Details in
[`../../docs/OFFICE.ru.md`](../../docs/OFFICE.ru.md) §3.
