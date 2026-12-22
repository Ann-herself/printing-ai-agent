# Printing AI Agent

A conversation-driven sales and customer-service assistant for printing businesses, developed by **Ann Miqdad · TechBots**. It connects WhatsApp Business to an AI-powered sales workflow, with human oversight and persistent business data.

This repository is a sanitized source snapshot of a deployed printing-shop implementation. It contains **no production customer conversations, business catalog, private media, database backups or real credentials**. Configure your own business data and accounts before running it.

## Capabilities

| Component | What it does |
| --- | --- |
| WhatsApp integration | Receives Cloud API webhooks and sends customer and administrator messages. |
| Sales assistant | Maintains conversation context, collects print specifications, consults approved prices and knowledge, and escalates eligible questions. |
| Management assistant | Accepts natural-language admin instructions for rules, prices, knowledge, replies, existing order status changes and reminders. |
| Admin inbox | Browse conversations, read messages and media, reply manually, take over from AI, resume automation, and manage pending questions. |
| Document and image handling | Extracts text from supported PDFs, office documents and spreadsheets; analyzes images using the configured AI provider. |
| Voice transcription | Supports OpenAI transcription and a local faster-whisper fallback with Arabic/English language handling. |
| Storage | PostgreSQL for conversations, customers, approvals, media references, orders, jobs and reminders. |

The agent is tailored to Arabic-speaking printing businesses (Jordanian Arabic customer conversations and JOD pricing). Sample price suggestions are illustrative and unapproved, not a real shop's price list.

## Architecture

```text
WhatsApp Business Platform
           |
     HTTPS webhook
           |
        FastAPI
           |
   Durable webhook jobs
      /        |        \
 AI service   Media      Admin agent / Inbox
      |        |        /
 Anthropic / OpenAI / local Whisper
           |
       PostgreSQL + private media storage
```

**Stack:** Python 3.12, FastAPI, PostgreSQL 17, Anthropic/OpenAI, faster-whisper, FFmpeg, Tesseract, Docker Compose, Caddy.

## Deployment

### Requirements

- Docker with Docker Compose v2 on a server you control.
- A registered WhatsApp Business Cloud API number and Meta app credentials.
- An Anthropic or OpenAI API key with access to your selected model.
- A domain pointing to your host for the Caddy deployment, and HTTPS connectivity.
- A minimum starting recommendation of 2 vCPUs and 4 GB RAM if using local Whisper. Real capacity depends on traffic and model size.

### 1. Configure your environment

```bash
cp .env.example .env
chmod 600 .env
```

Edit the private `.env` on your host. Never include it in Git.

| Configuration | Purpose |
| --- | --- |
| `DOMAIN` | Production hostname (without the HTTPS prefix). |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Database credentials; choose a strong unique password. |
| `WHATSAPP_VERIFY_TOKEN` | Your webhook verification token. |
| `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `META_APP_SECRET` | Authorized Meta integration parameters. |
| `META_GRAPH_VERSION` | Supported Graph API version for your Meta app. |
| `AI_PROVIDER` | `anthropic` or `openai`. |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | Anthropic credentials and your available model ID. |
| `OPENAI_API_KEY`, `OPENAI_CHAT_MODEL`, `OPENAI_TRANSCRIBE_MODEL` | OpenAI credentials and available model IDs. |
| `ADMIN_1_NUMBER`, `ADMIN_2_NUMBER` | Two distinct trusted administrator phone numbers, international digits only. |
| `ADMIN_1_NAME`, `ADMIN_2_NAME` | Administrator display names and natural-language routing labels. |
| `ADMIN_DASHBOARD_USERNAME`, `ADMIN_DASHBOARD_PASSWORD` | Private admin inbox credentials (password at least 16 characters). |

The provider model and Graph API defaults reflect the extracted implementation; replace them with IDs supported by your own accounts. Existing installations can still set the legacy administrator number environment variables, but should configure names explicitly. Do not point a fresh deployment at a production database until you have reviewed the configuration and backed it up.

### 2. Build and start

```bash
docker compose -f docker-compose.production.yml up -d --build
docker compose -f docker-compose.production.yml exec app python preflight.py
docker compose -f docker-compose.production.yml exec app python postgres_smoke.py
```

The production Compose file exposes Caddy on ports 80 and 443; PostgreSQL is internal. The Docker build downloads the local Whisper small model. For local development, the standard Compose file binds the app and database to localhost.

Keep a single app worker with the current embedded webhook and reminder worker design. Evaluate queue coordination before horizontally scaling.

### 3. Configure the WhatsApp webhook

In the Meta app's WhatsApp webhook settings, set the callback URL to:

```text
https://YOUR_DOMAIN/webhook
```

Use the verification token from your private configuration and subscribe to WhatsApp message events. Keep `REQUIRE_META_SIGNATURE=true` in production.

After configuration, test a consented customer conversation and confirm the incoming event, response, admin takeover and subsequent AI resume. For a number that must also work in the native WhatsApp Business app, see [phone setup notes](WHATSAPP_PHONE_SETUP.md) and verify eligibility before changing its registration.

### 4. Open the inbox

```text
https://YOUR_DOMAIN/admin
```

Sign in with the private dashboard credentials. Restrict admin access (for example with an additional identity-aware access control layer) and keep the webhook reachable by Meta. The API exposes a database health check at `/health`.

## Business data and backups

A new deployment starts with an empty customer database. Auto-import of private data is disabled by default. The project includes import utilities for a compatible, operator-supplied catalog workbook and legacy JSON export, but **no real migration files**.

A compatible master workbook has a `Products_Master` sheet (including `Product` and optional `Active`, `Status`, specifications and other catalog columns) and optionally an `AI_Field_Guide` sheet. Review the importer before supplying data. To import a privately held workbook, copy it to the running container and run the import command:

```bash
docker compose -f docker-compose.production.yml cp ./private_catalog.xlsx app:/tmp/master_catalog.xlsx
docker compose -f docker-compose.production.yml exec app python import_master_data.py --file /tmp/master_catalog.xlsx
docker compose -f docker-compose.production.yml exec app rm /tmp/master_catalog.xlsx
```

Approved prices are managed separately by administrators. The system must not present unapproved suggestions as binding quotations.

Create a private database backup and separately back up media files under `runtime/media/`:

```bash
docker compose -f docker-compose.production.yml exec app \
  python backup_database.py --output /data/backups/printing_agent.dump
```

Store encrypted or access-restricted backups outside this repository.

## Voice notes and AI providers

Use `VOICE_TRANSCRIPTION_PROVIDER=auto` and `LOCAL_WHISPER_ENABLED=true` to try OpenAI transcription first when configured, then use local Whisper after API failure. For local-only transcription set `VOICE_TRANSCRIPTION_PROVIDER=local`. Local transcription has Arabic/English detection and confidence metadata; the current conversation handler does not yet enforce a confirmation dialogue for every medium-confidence transcript.

Run a voice smoke test with an operator-provided test clip. Copy it into the container first:

```bash
docker compose -f docker-compose.production.yml cp ./test-voice.ogg app:/tmp/test-voice.ogg
docker compose -f docker-compose.production.yml exec app python voice_smoke.py /tmp/test-voice.ogg
docker compose -f docker-compose.production.yml exec app rm /tmp/test-voice.ogg
```

To switch chat providers, set `AI_PROVIDER` and the corresponding key/model, then recreate the app container.

## Tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q tests
```

The offline tests use synthetic inputs and do not require production customer records. Before a production rollout, also run the database, voice and real Meta delivery smoke checks described above.

## Privacy and responsible deployment

- This is source code, not a connected live service; deployment and Meta onboarding are separate.
- Keep secrets, customer identifiers, conversations, catalogs, media and database exports out of Git and the Docker build context.
- AI API requests can contain conversation or document content. Establish appropriate consent, retention, access controls and provider data-processing settings for your business.
- Use consented outreach and Meta-approved message templates when required. Never send unsolicited bulk campaigns.
- Use authenticated HTTPS for admin access. Rotate credentials exposed during development or handoff.
- Instagram Messenger integration, automatic spreadsheet sync, and scheduled business reporting are potential extensions, not verified features of this snapshot.

## Project status and license

This is a public-source version of an existing project, not a production deployment. No open-source license is granted by this repository; public visibility does not itself authorize copying or redistribution. Review usage rights with the project author and applicable third-party dependency licenses.
