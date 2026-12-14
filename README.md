# Assistente de E-mails (Email Assistant)

> 🇧🇷 Full guide in Portuguese: [README.pt-BR.md](README.pt-BR.md)

A secretary on Telegram: every morning it reads your email, cross-checks it with what you did the day before and sends a short Kanban board telling you what to reply to, what to get done and what is still pending.

> **Status:** running in production on my home server. Phases 1 to 7 are done; Phase 9 (LinkedIn job alerts) is in progress and the rest is on the [roadmap](#roadmap).

## Why

Inboxes mix requests, notices and ads. The assistant picks out what matters and turns each relevant email into a task with a type (Reply or Do) and a priority. The board has memory across days: finished tasks leave, stalled ones get an overdue flag, and you move everything with commands right in Telegram.

Sample report (the bot writes in Portuguese):

```
☀️ Bom dia! Quarta, 28/10
3 para responder · 2 para realizar · 1 atrasada

✅ FEITO ONTEM
• Respondeu João sobre o contrato

📋 A FAZER
🔴 #12 Responder: Maria – aprovar orçamento (hoje)
🟡 #14 Realizar: Emitir nota fiscal do cliente X
⚠️ #9 Ligar para o contador (há 4 dias)

💡 Foco do dia: aprovar o orçamento da Maria antes das 12h.
```

Principles:

- **Minimal cost:** by default the analysis runs on a small model on the server itself (Ollama), for free. Claude Haiku 5.5 through the API can be switched on with one line of config, at a few cents per month.
- **Quick read:** the report takes less than a minute to read on a phone.
- **Read-only:** the system never sends or deletes email.

## How it works

1. At 08:00, Monday to Saturday, it collects the emails received since the last report, skipping spam and promotions.
2. It loads the saved board and whatever you marked as done, either in Telegram or by replying to the email.
3. It sends summarized emails to the configured AI, which returns new tasks and priorities. Reply drafts are generated on request.
4. It updates the board in SQLite and sends the report through the Telegram bot.
5. During the day the bot accepts commands such as `/feito 12` (done), `/nova Call the accountant` (new task) and `/rascunho 12` (draft a reply).

A weekly summary also arrives on Saturdays at 17:00.

## Highlights

- **Pluggable AI providers:** `ollama` (local), `claude` (API) or `regras` (rule-based fallback with no AI), with batching, retries and a fallback provider.
- **Deduplication:** emails from the same thread, or from the same sender with the same subject, update the existing task instead of creating a new one.
- **Reply detection:** replying to a "Reply" task's thread moves it to Done automatically (read from the Sent folder, also read-only).
- **Google Calendar** via the secret iCal address, and **LinkedIn job alerts** scored by the AI against your profile.
- **Self-healing service:** catches up on missed schedules after a reboot, writes a heartbeat for the container healthcheck and reports failures on Telegram instead of going silent.
- **Benchmarks:** `--benchmark-ia` measures time, memory and accuracy on fictional emails and on a labeled set of real job alerts.

## Quick start

Requirements: a 24/7 Linux server with Docker and Docker Compose, a Telegram bot, and a Gmail account with an app password. A Claude API key is optional.

```bash
git clone https://github.com/LucasLimaSec/Assistente-de-E-mails.git
cd Assistente-de-E-mails
cp .env.example .env && nano .env
mkdir -p data logs
docker compose build
docker compose up -d ollama
docker compose exec ollama ollama pull qwen3.5:4b
docker compose run --rm assistente-email          # runs `python main.py --check`
docker compose up -d                              # bot + schedules
```

Every CLI option, the configuration reference and the board rules are in [README.pt-BR.md](README.pt-BR.md). Code identifiers and commands are in Portuguese.

## Privacy and security

- Email access is read-only.
- By default the AI runs on the server itself and no email leaves it.
- Only a trimmed body of each email (up to ~1,500 characters) is sent to the AI, without attachments, signatures, quoted history or long numbers such as tax IDs, account and phone numbers.
- Domains listed in `llm.local_only_domains` are only analyzed by a local AI.
- The bot answers only the configured `TELEGRAM_CHAT_ID`.
- Addresses, passwords and tokens live only in `.env`, outside the repository.

## Roadmap

- [x] **Phase 1 – Foundation:** structure, config, SQLite, container and `--check`
- [x] **Phase 2 – Email:** collection and filters
- [x] **Phase 3 – AI:** `ollama`, `regras` and `claude` providers, on-server benchmark and token tracking
- [x] **Phase 4 – Kanban:** moving, deduplicating and overdue flags
- [x] **Phase 5 – Telegram (sending):** daily report
- [x] **Phase 6 – Telegram (commands):** `/feito`, `/nova`, `/quadro`, `/rascunho`, notes, calendar and weekly summary
- [x] **Phase 7 – Scheduling:** automatic runs, logs and failure alerts
- [ ] **Phase 8 – Extras:** AI on the desktop PC and audio summary
- [ ] **Phase 9 – LinkedIn jobs:** job alerts in the report, with scores, `/vagas`, `/aplicar` and `/descartar` (in progress)

## License

Distributed under the MIT License. See [`LICENSE`](LICENSE).
